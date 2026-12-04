"""Universal capability manifest (plan §5.2).

One :class:`CapabilityManifest` describes one adapter version. Its four field groups
follow the four bullets of §5.2: :class:`ToolProfile`, :class:`InputSchema`,
:class:`PolicyProfile` and :class:`RuntimeProfile`. On top of those it names the
normalized operations and capability tags the adapter supports and carries the
integrity and approval data the registry verifies:

* ``checksum`` must equal :meth:`CapabilityManifest.content_hash` (everything except
  ``checksum``, ``approval`` and ``signature``);
* ``approval`` must be ``approved`` with at least one :class:`ApprovalRecord`; every
  record's ``subject_hash`` is that same digest (so changing any capability voids the
  approval) and its role is in :data:`MANIFEST_APPROVER_ROLES`, with at least one
  ``security_approver``;
* ``signature``, when present, is a signature over that digest.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.adapters.connection import ConnectionRequirement
from cyberrange.adapters.errors import CONTRACT_ERROR_CODES
from cyberrange.adapters.model import CodeName, LifecyclePhase, OperationName, Parameters
from cyberrange.adapters.operations import OPERATIONS, UNIVERSAL_OPERATIONS
from cyberrange.domain import (
    AdapterFamily,
    AdapterPin,
    ApprovalRecord,
    ApprovalStatus,
    ContentHash,
    DomainModel,
    FrozenMap,
    ManifestSignature,
    Name,
    NodeRole,
    Role,
    RunLimits,
    SafeInt,
    SafetyClass,
    Text,
    canonical_hash,
)

Version = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,99}$")]
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.:/-]{0,79}$")]
"""A lowercase capability or descriptor tag, e.g. ``vm.clone`` or ``stateless``."""

MANIFEST_SCHEMA_VERSION = 1

MANIFEST_APPROVER_ROLES: frozenset[Role] = frozenset(
    {
        Role.SECURITY_APPROVER,
        Role.NETWORK_APPROVER,
        Role.RANGE_OPERATOR,
        Role.TEMPLATE_OWNER,
        Role.TEST_OWNER,
    }
)
"""Roles whose approval records count for an adapter manifest (plan §11 approvers plus the
platform's range operators). Every record must come from one of these roles and at least
one must be a ``security_approver``: an adapter integration is a security decision.
``tenant_admin`` is excluded because adapters are platform-wide, not tenant-scoped, and
trainee/trainer/evaluator/vendor_operator/auditor never approve integrations."""


class Locality(StrEnum):
    """Where the tool runs relative to the range."""

    SITE = "site"
    IN_RANGE = "in_range"
    PHYSICAL = "physical"
    REMOTE = "remote"


class InputKind(StrEnum):
    """Kinds of stimulus or action input an adapter accepts (§5.2 bullet 2)."""

    PCAP = "pcap"
    TRAFFIC_PROFILE = "traffic_profile"
    CRAFTED_STREAM = "crafted_stream"
    ENDPOINT_ACTION = "endpoint_action"
    ATTACK_TECHNIQUE = "attack_technique"
    ADVERSARY_PROFILE = "adversary_profile"


class StopSemantics(StrEnum):
    GRACEFUL = "graceful"
    """Stops at the next safe point and keeps results."""
    IMMEDIATE = "immediate"
    """Stops at once and keeps results."""


class CleanupMethod(StrEnum):
    DELETE_OWNED = "delete_owned"
    """Deletes every resource carrying the reservation's ownership tag."""
    REVERT_SNAPSHOT = "revert_snapshot"
    TOOL_CLEANUP = "tool_cleanup"
    """Runs the tool's own cleanup, then removes what it attached."""


class EgressMode(StrEnum):
    NONE = "none"
    """The adapter never reaches outside the range."""
    RANGE_ONLY = "range_only"
    ALLOWLIST = "allowlist"


class ToolProfile(DomainModel):
    """§5.2 bullet 1: what the tool is and how it attaches."""

    tool_type: Tag
    modes: tuple[Tag, ...] = ()
    interfaces: tuple[Tag, ...] = ()
    protocols: tuple[Tag, ...] = ()
    capacity: FrozenMap[CodeName, SafeInt] = Field(default_factory=dict)
    """Countable capacity per unit, e.g. ``{"vm": 64, "rate_pps": 1000000}``."""
    locality: Locality
    licenses: tuple[Tag, ...] = ()
    os_requirements: tuple[Tag, ...] = ()
    attachment_method: Tag


class ParameterSpec(DomainModel):
    """One declared input parameter."""

    name: CodeName
    type: Annotated[str, StringConstraints(pattern=r"^(string|integer|number|boolean|list|map)$")]
    required: bool = False
    minimum: SafeInt | None = None
    maximum: SafeInt | None = None
    unit: Annotated[str, StringConstraints(max_length=40)] = ""
    description: Text = ""


class InputSchema(DomainModel):
    """§5.2 bullet 2: what the adapter accepts as input."""

    accepts: tuple[InputKind, ...] = ()
    parameters: tuple[ParameterSpec, ...] = ()
    supports_seed: bool = False
    rate_pps: tuple[NonNegativeInt, PositiveInt] | None = None
    """Accepted ``(min, max)`` packet rate, when the adapter takes a rate."""
    duration_seconds: tuple[NonNegativeInt, PositiveInt] | None = None
    """Accepted ``(min, max)`` duration, when the adapter takes a duration."""
    source_roles: tuple[NodeRole, ...] = ()
    destination_roles: tuple[NodeRole, ...] = ()

    @model_validator(mode="after")
    def _ranges(self) -> InputSchema:
        for bounds in (self.rate_pps, self.duration_seconds):
            if bounds is not None and bounds[0] > bounds[1]:
                raise PydanticCustomError("invalid_range", "range minimum exceeds its maximum")
        names = [p.name for p in self.parameters]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_parameter", "parameter names must be unique")
        return self


class EgressRestrictions(DomainModel):
    mode: EgressMode = EgressMode.NONE
    allow: tuple[Annotated[str, StringConstraints(min_length=1, max_length=100)], ...] = ()
    """Exact destination prefixes, only with ``mode: allowlist``."""

    @model_validator(mode="after")
    def _allowlist(self) -> EgressRestrictions:
        if (self.mode is EgressMode.ALLOWLIST) != bool(self.allow):
            raise PydanticCustomError(
                "egress_allowlist", "an allowlist is given exactly when mode is 'allowlist'"
            )
        return self


class PolicyProfile(DomainModel):
    """§5.2 bullet 3: classification, approvals, limits, privileges, secrets, stop/cleanup."""

    safety_class: SafetyClass
    required_approvals: tuple[Role, ...] = ()
    """Approver roles a run using this adapter needs."""
    safety_limits: RunLimits
    privilege_requirements: tuple[Tag, ...] = ()
    secret_references: tuple[Name, ...] = ()
    """Names of the credential references a ``WorkloadContext`` must supply."""
    egress: EgressRestrictions = EgressRestrictions()
    stop_semantics: StopSemantics
    max_stop_seconds: PositiveInt
    cleanup_method: CleanupMethod

    @model_validator(mode="after")
    def _not_prohibited(self) -> PolicyProfile:
        if self.safety_class is SafetyClass.PROHIBITED:
            raise PydanticCustomError(
                "prohibited_adapter", "an adapter cannot be classified as prohibited content"
            )
        return self


class ResultField(DomainModel):
    name: CodeName
    type: Annotated[str, StringConstraints(pattern=r"^(string|integer|number|boolean|list|map)$")]
    unit: Annotated[str, StringConstraints(max_length=40)] = ""


class CompletenessRule(DomainModel):
    """A telemetry completeness rule: what must be present for results to be usable."""

    name: CodeName
    description: Text


class RetryPolicy(DomainModel):
    """Which failures may be retried with the same idempotency key, and how often."""

    max_attempts: PositiveInt = 1
    backoff_seconds: NonNegativeInt = 0
    retryable_error_codes: tuple[CodeName, ...] = ()


class RuntimeProfile(DomainModel):
    """§5.2 bullet 4: health, callbacks, results, artifacts, completeness, retry, errors."""

    health_checks: tuple[CodeName, ...] = Field(min_length=1)
    lifecycle_callbacks: tuple[LifecyclePhase, ...] = ()
    """Phases for which the adapter emits receipts and audit events."""
    result_schema: tuple[ResultField, ...] = ()
    artifact_types: tuple[Tag, ...] = ()
    completeness_rules: tuple[CompletenessRule, ...] = ()
    retry: RetryPolicy = RetryPolicy()
    error_codes: tuple[CodeName, ...] = Field(min_length=1)
    """Every structured error code the adapter can return, beyond the contract's own."""


class ManifestApproval(DomainModel):
    status: ApprovalStatus = ApprovalStatus.PENDING
    records: tuple[ApprovalRecord, ...] = ()


class CapabilityManifest(DomainModel):
    """Everything the platform knows about one adapter version."""

    schema_version: Annotated[int, Field(ge=1, le=MANIFEST_SCHEMA_VERSION)] = 1
    name: Name
    version: Version
    family: AdapterFamily
    provider: Name
    """Provider or tool the adapter drives: ``mock``, ``esxi``, ``trex``, ..."""
    description: Text = ""
    operations: tuple[OperationName, ...] = Field(min_length=1)
    """Normalized operations supported (must include every ``lifecycle.*`` operation)."""
    capabilities: tuple[Tag, ...] = ()
    """Capability tags used for lookup by the compiler and the resolver."""
    extra_parameters: FrozenMap[OperationName, tuple[CodeName, ...]] = Field(default_factory=dict)
    """Parameters this adapter accepts for an operation beyond the vocabulary's."""
    tool: ToolProfile
    inputs: InputSchema = InputSchema()
    policy: PolicyProfile
    runtime: RuntimeProfile
    connection: ConnectionRequirement | None = None
    """The kind of saved connection the adapter reaches its external system through, with the
    non-secret settings its endpoint needs (task T46); ``None``: no external connection."""
    metadata: Parameters = Field(default_factory=dict)
    approval: ManifestApproval = ManifestApproval()
    checksum: ContentHash | None = None
    signature: ManifestSignature | None = None

    @model_validator(mode="after")
    def _operations(self) -> CapabilityManifest:
        ops = self.operations
        if len(set(ops)) != len(ops):
            raise PydanticCustomError("duplicate_operation", "operations must be unique")
        if len(set(self.capabilities)) != len(self.capabilities):
            raise PydanticCustomError("duplicate_capability", "capabilities must be unique")
        for name in ops:
            spec = OPERATIONS.get(name)
            if spec is None:
                raise PydanticCustomError(
                    "unknown_operation",
                    "operation {name} is not in the normalized vocabulary",
                    {"name": name},
                )
            if spec.family is not None and spec.family is not self.family:
                raise PydanticCustomError(
                    "foreign_operation",
                    "operation {name} belongs to another adapter family",
                    {"name": name},
                )
        missing = sorted(set(UNIVERSAL_OPERATIONS) - set(ops))
        if missing:
            raise PydanticCustomError(
                "missing_lifecycle_operation",
                "every adapter must support {names}",
                {"names": ", ".join(missing)},
            )
        if any(name not in ops for name in self.extra_parameters):
            raise PydanticCustomError(
                "extra_parameters_operation",
                "extra_parameters names an operation the adapter does not support",
            )
        return self

    def content_hash(self) -> str:
        """Digest of the capability content: what approvals and signatures bind to."""
        exclude = ["checksum", "approval", "signature"]
        if self.connection is None:  # keeps digests sealed before T46 verifying
            exclude.append("connection")
        return canonical_hash(self, exclude=tuple(exclude))

    def sealed(self) -> CapabilityManifest:
        """A copy whose ``checksum`` is the current content hash."""
        return self.evolve(checksum=self.content_hash())

    def checksum_ok(self) -> bool:
        return self.checksum is not None and self.checksum == self.content_hash()

    def approved_by(self, *records: ApprovalRecord) -> CapabilityManifest:
        """A sealed copy marked approved with ``records``."""
        return self.evolve(
            checksum=self.content_hash(),
            approval=ManifestApproval(status=ApprovalStatus.APPROVED, records=records),
        )

    def approval_problem(self, now: datetime) -> str | None:
        """Why the manifest does not count as approved at ``now`` (``None`` if it does)."""
        if self.approval.status is not ApprovalStatus.APPROVED:
            return f"approval status is {self.approval.status.value}"
        if not self.approval.records:
            return "no approval record"
        digest = self.content_hash()
        for record in self.approval.records:
            if record.approver_role not in MANIFEST_APPROVER_ROLES:
                return f"role {record.approver_role} cannot approve adapter manifests"
            if record.subject_hash != digest:
                return "an approval record is bound to different manifest content"
            if record.decided_at > now:
                return "an approval record is dated in the future"
            if record.expires_at is not None and record.expires_at <= now:
                return "an approval record has expired"
        if not any(r.approver_role is Role.SECURITY_APPROVER for r in self.approval.records):
            return "no security approver has approved the manifest"
        return None

    def supports(self, operation: str) -> bool:
        return operation in self.operations

    def accepted_parameters(self, operation: str) -> frozenset[str]:
        """Parameter names accepted for a supported operation."""
        return OPERATIONS[operation].parameters | frozenset(
            self.extra_parameters.get(operation, ())
        )

    def declares_error(self, code: str) -> bool:
        return code in CONTRACT_ERROR_CODES or code in self.runtime.error_codes

    def pin(self) -> AdapterPin:
        """The ``AdapterPin`` a run manifest records for this adapter version."""
        return AdapterPin(
            name=self.name,
            version=self.version,
            family=self.family,
            manifest_hash=self.content_hash(),
        )
