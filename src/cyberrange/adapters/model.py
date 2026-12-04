"""Frozen records exchanged across the adapter contract (plan §3, §5.1, §5.2).

* :class:`WorkloadContext` - the reservation-bound, short-lived scope every call runs in.
* :class:`AdapterRequest` - one normalized command with its idempotency key.
* :class:`ExecutionReceipt` - the frozen result of one call.
* :class:`ProviderResource` - one row of provider-truth inventory, for reconciliation.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.adapters.connection import ConnectionRef
from cyberrange.adapters.errors import ReceiptError
from cyberrange.domain import (
    AdapterFamily,
    ContentHash,
    CorrelationId,
    DomainModel,
    FrozenMap,
    IdempotencyKey,
    JsonData,
    Name,
    RangeId,
    ReservationId,
    RunId,
    RunLimits,
    SafeInt,
    SecretRef,
    UtcDatetime,
    canonical_hash,
    check_no_secrets,
    looks_like_secret_value,
    prefixed_id,
)
from cyberrange.domain import IdPrefix as _IdPrefix

MAX_CONTEXT_TTL = timedelta(hours=24)
"""A workload context is short-lived: it can never be valid for longer than this."""

OPERATION_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){1,3}$"
OperationName = Annotated[str, StringConstraints(pattern=OPERATION_PATTERN, max_length=80)]
"""A normalized command name, e.g. ``compute.vm.clone`` (see ``operations``)."""

ResourceName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,199}$")]
"""Logical, reservation-scoped name of a resource: usually the topology node or link ID."""

ProviderResourceId = Annotated[str, StringConstraints(min_length=1, max_length=200)]
"""Identifier the provider gave a resource (``rsc_000001``, a vSphere ``vm-123``, ...)."""

ProviderResourceKind = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
"""Provider-neutral resource kind: ``vm``, ``segment``, ``port_binding``, ..."""

CodeName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,79}$")]
"""A snake_case machine-readable code (error codes, states)."""

Parameters = Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)]
"""Free-form, immutable JSON-like parameters. Screened for secrets and commands: use
``secret://`` strings for credentials and never a ``command``/``script`` key."""

ReceiptId = prefixed_id(_IdPrefix.RECEIPT)


def _no_secret_text(value: str) -> str:
    if looks_like_secret_value(value):
        raise PydanticCustomError(
            "secret_value_forbidden", "text looks like it carries a credential"
        )
    return value


ScreenedText = Annotated[str, StringConstraints(max_length=4000), AfterValidator(_no_secret_text)]
"""Free text that the secret guard has screened (credential-looking text is rejected)."""


class LifecyclePhase(StrEnum):
    """The normalized adapter lifecycle of plan §5.1, in order."""

    DISCOVER = "discover"
    VALIDATE_PLACEMENT = "validate_placement"
    RESERVE = "reserve"
    CONFIGURE = "configure"
    START = "start"
    OBSERVE = "observe"
    PAUSE = "pause"
    STOP = "stop"
    EXPORT_ARTIFACTS = "export_artifacts"
    RELEASE = "release"
    CLEANUP = "cleanup"

    @property
    def order(self) -> int:
        return list(type(self)).index(self)


class Effect(StrEnum):
    """What a normalized command does to provider state."""

    READ = "read"
    CREATE = "create"
    MUTATE = "mutate"
    DESTROY = "destroy"


class ReceiptStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    """Attempted and failed; ``resources_created`` lists anything left behind."""
    TIMED_OUT = "timed_out"
    """The provider did not answer in time; the outcome must be read from inventory."""
    REJECTED = "rejected"
    """Refused before any side effect."""


class HealthStatus(StrEnum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"

    @property
    def rank(self) -> int:
        return list(type(self)).index(self)


def _coerce_secret_ref(value: Any) -> Any:
    """Accept ``"secret://..."`` strings where a :class:`SecretRef` is expected."""
    if isinstance(value, str):
        return {"ref": value}
    return value


CredentialRef = Annotated[SecretRef, BeforeValidator(_coerce_secret_ref)]
"""A secret *reference*; a raw value fails validation and is never echoed back."""


class WorkloadContext(DomainModel):
    """The scope of an adapter call: one reservation, one site, a short validity window.

    It is what the platform hands an isolated adapter worker (plan §5.2): the reservation
    it may act for, the adapter families (and optionally the named adapters) it may
    drive, and *references* to short-lived credentials. It never carries a credential
    value, a tenant-wide credential, or a command. An adapter refuses every call whose
    context is expired, not yet valid, for another site, or out of scope, and never
    touches a resource that belongs to another reservation.
    """

    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    """Carried into every receipt and audit event of the calls made under this context."""
    site: Name
    actor: Name
    """Principal (user or service) on whose behalf the calls are made."""
    families: tuple[AdapterFamily, ...] = Field(min_length=1)
    adapters: tuple[Name, ...] = ()
    """If non-empty, only adapters with these names may be driven."""
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    credentials: FrozenMap[Name, CredentialRef] = Field(default_factory=dict)
    """Credential name -> ``secret://`` reference, resolved at the site agent only."""
    connections: FrozenMap[Name, ConnectionRef] = Field(default_factory=dict)
    """Connection type -> reference (ID, type, secret version) of the saved connection the
    adapter reaches its external system through (task T46). Never an endpoint or credential:
    the platform resolves the reference when the adapter needs it."""
    range_id: RangeId | None = None
    run_id: RunId | None = None
    attributes: Parameters = Field(default_factory=dict)
    """Free-form labels (never credentials or commands)."""

    @model_validator(mode="after")
    def _window(self) -> WorkloadContext:
        if self.expires_at <= self.issued_at:
            raise PydanticCustomError("context_window", "expires_at must be after issued_at")
        if self.expires_at - self.issued_at > MAX_CONTEXT_TTL:
            raise PydanticCustomError(
                "context_too_long_lived", "a workload context may be valid for at most 24 hours"
            )
        if len(set(self.families)) != len(self.families):
            raise PydanticCustomError("duplicate_family", "families must be unique")
        if len(set(self.adapters)) != len(self.adapters):
            raise PydanticCustomError("duplicate_adapter", "adapters must be unique")
        return self

    def is_valid_at(self, now: datetime) -> bool:
        return self.issued_at <= now < self.expires_at

    def allows(self, *, family: AdapterFamily, adapter: str) -> bool:
        """True if this context may drive ``adapter`` of ``family``."""
        return family in self.families and (not self.adapters or adapter in self.adapters)


class AdapterRequest(DomainModel):
    """One normalized command.

    ``target`` is the logical, reservation-scoped name of the thing acted on (a topology
    node or link ID), so a compiled plan can name resources before they exist.
    ``resource_id`` optionally addresses an existing provider resource directly; the
    adapter must then prove that resource belongs to the context's reservation.
    """

    operation: OperationName
    idempotency_key: IdempotencyKey
    target: ResourceName | None = None
    resource_id: ProviderResourceId | None = None
    parameters: Parameters = Field(default_factory=dict)
    timeout_seconds: PositiveInt | None = None

    @model_validator(mode="after")
    def _no_secret_identifiers(self) -> AdapterRequest:
        for value in (self.idempotency_key, self.target, self.resource_id):
            if value is not None and looks_like_secret_value(value):
                raise PydanticCustomError(
                    "secret_value_forbidden", "an identifier looks like it carries a credential"
                )
        return self

    def payload_hash(self) -> str:
        """Digest of what the request asks for (not of the key or the timeout): reusing an
        idempotency key with a different payload is a conflict."""
        return canonical_hash(self, exclude=("idempotency_key", "timeout_seconds"))


class ResourceRef(DomainModel):
    """A provider resource named in a receipt."""

    id: ProviderResourceId
    kind: ProviderResourceKind
    name: ResourceName
    reservation_id: ReservationId


class ProviderResource(DomainModel):
    """One row of provider-truth inventory (what actually exists at the provider).

    ``reservation_id`` is the provider-side ownership tag; ``None`` means the resource is
    not owned by any range (site infrastructure, or an orphan). ``idempotency_key`` is the
    key of the adapter call that created it, which is how a retried create finds its own
    half-finished work.
    """

    id: ProviderResourceId
    kind: ProviderResourceKind
    name: ResourceName
    provider: Name
    site: Name
    reservation_id: ReservationId | None = None
    tenant: Name | None = None
    idempotency_key: IdempotencyKey | None = None
    state: CodeName = "present"
    running: bool = False
    parent_id: ProviderResourceId | None = None
    attributes: Parameters = Field(default_factory=dict)

    def ref(self, reservation_id: str | None = None) -> ResourceRef:
        owner = reservation_id if reservation_id is not None else self.reservation_id
        return ResourceRef.parse(
            {"id": self.id, "kind": self.kind, "name": self.name, "reservation_id": owner}
        )


class ArtifactRef(DomainModel):
    """A native artifact produced by an adapter: a reference and digest, never content."""

    name: ResourceName
    kind: CodeName
    content_hash: ContentHash
    size_bytes: NonNegativeInt
    locator: Annotated[
        str, StringConstraints(min_length=1, max_length=500), AfterValidator(_no_secret_text)
    ]
    """Opaque pointer the evidence service can fetch from. Screened: a credentialed URL
    (``scheme://user:pass@host``) or other credential-looking text is rejected."""
    source: ResourceName | None = None


class HealthCheckResult(DomainModel):
    name: CodeName
    status: HealthStatus
    detail: ScreenedText = ""


class HealthReport(DomainModel):
    """Adapter health: the overall status is the worst individual check."""

    adapter: Name
    status: HealthStatus
    checks: tuple[HealthCheckResult, ...] = Field(min_length=1)
    observed_at: UtcDatetime

    @model_validator(mode="after")
    def _worst(self) -> HealthReport:
        worst = max(self.checks, key=lambda c: c.status.rank).status
        if self.status is not worst:
            raise PydanticCustomError(
                "health_status_mismatch", "overall status must equal the worst check status"
            )
        return self

    @classmethod
    def from_checks(
        cls, *, adapter: str, checks: tuple[HealthCheckResult, ...], observed_at: datetime
    ) -> HealthReport:
        worst = max(checks, key=lambda c: c.status.rank).status
        return cls(adapter=adapter, status=worst, checks=checks, observed_at=observed_at)


class ProgressReport(DomainModel):
    target: ResourceName
    state: CodeName
    percent: Annotated[int, Field(ge=0, le=100)]
    detail: ScreenedText = ""


class LimitValue(DomainModel):
    """One limit the adapter enforces, with current usage where it is countable."""

    name: CodeName
    limit: SafeInt | None
    used: SafeInt | None = None
    unit: Annotated[str, StringConstraints(max_length=40)] = ""


class LimitsReport(DomainModel):
    values: tuple[LimitValue, ...] = ()
    safety: RunLimits | None = None
    """The safety budgets from the capability manifest, if the adapter has any."""


class Observation(DomainModel):
    """Health, progress and limits, as emitted by ``lifecycle.observe``."""

    health: HealthReport
    progress: tuple[ProgressReport, ...] = ()
    limits: LimitsReport = LimitsReport()


class ErrorInfo(DomainModel):
    """The structured error of a receipt that did not succeed."""

    code: CodeName
    message: ScreenedText
    retryable: bool = False
    details: Parameters = Field(default_factory=dict)
    operator_action: ScreenedText | None = None
    """What a human must do, when retry and compensation cannot resolve it."""


class ExecutionReceipt(DomainModel):
    """Frozen, scoped result of one adapter call (plan §3 "scoped execution receipts").

    ``resources_created`` lists every provider resource that exists because of this call,
    *including on failure* (a partial create is listed, truthfully). ``resources_released``
    lists every resource this call removed. A receipt is bound to the reservation and
    correlation ID of the context it ran under.
    """

    id: ReceiptId  # type: ignore[valid-type]
    adapter: Name
    adapter_version: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    family: AdapterFamily
    provider: Name
    site: Name
    operation: OperationName
    phase: LifecyclePhase | None
    """``None`` only when the operation is not part of the vocabulary (a rejection)."""
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    idempotency_key: IdempotencyKey
    request_hash: ContentHash
    target: ResourceName | None = None
    status: ReceiptStatus
    error: ErrorInfo | None = None
    resources_created: tuple[ResourceRef, ...] = ()
    resources_released: tuple[ResourceRef, ...] = ()
    resources_affected: tuple[ResourceRef, ...] = ()
    """Existing resources this call changed without creating or removing them."""
    outputs: Parameters = Field(default_factory=dict)
    artifacts: tuple[ArtifactRef, ...] = ()
    observation: Observation | None = None
    started_at: UtcDatetime
    finished_at: UtcDatetime

    @model_validator(mode="after")
    def _consistent(self) -> ExecutionReceipt:
        if (self.status is ReceiptStatus.SUCCEEDED) != (self.error is None):
            raise PydanticCustomError(
                "receipt_error_mismatch",
                "a receipt carries an error exactly when it did not succeed",
            )
        if self.finished_at < self.started_at:
            raise PydanticCustomError("receipt_times", "finished_at precedes started_at")
        if self.status is ReceiptStatus.REJECTED and (
            self.resources_created or self.resources_released or self.resources_affected
        ):
            raise PydanticCustomError(
                "rejected_with_effects", "a rejected call cannot have touched resources"
            )
        for ref in (*self.resources_created, *self.resources_released, *self.resources_affected):
            if ref.reservation_id != self.reservation_id:
                raise PydanticCustomError(
                    "receipt_foreign_resource",
                    "a receipt can only name resources of its own reservation",
                )
        return self

    @property
    def ok(self) -> bool:
        return self.status is ReceiptStatus.SUCCEEDED

    @property
    def is_partial(self) -> bool:
        """True if the call did not succeed but left resources behind."""
        return not self.ok and bool(self.resources_created)

    @property
    def error_code(self) -> str | None:
        return self.error.code if self.error is not None else None

    def raise_for_status(self) -> ExecutionReceipt:
        """Return ``self`` if the call succeeded, otherwise raise :class:`ReceiptError`."""
        if self.error is None:
            return self
        raise ReceiptError(
            f"{self.adapter} {self.operation} {self.status.value}: {self.error.message}",
            code=self.error.code,
            retryable=self.error.retryable,
            operator_action=self.error.operator_action,
            details={
                "receipt_id": self.id,
                "status": self.status.value,
                "resources_created": [r.id for r in self.resources_created],
            },
        )
