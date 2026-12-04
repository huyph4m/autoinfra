"""The adapter contract: one base class every adapter of every family derives from.

Callers (the compiler's plan steps, the workflow engine, the run controller) only ever
use :meth:`Adapter.execute` (or the thin helpers that build a request for it). It never
raises for an operational problem: every call returns a frozen
:class:`~cyberrange.adapters.model.ExecutionReceipt`. ``execute`` enforces, in order:

1. **Context** - the :class:`WorkloadContext` must be valid now, for this site, and allow
   this adapter's family and name; the credential references the manifest requires must
   be present. Otherwise: ``rejected`` (``context_expired``, ``context_not_yet_valid``,
   ``context_site_mismatch``, ``context_scope_denied``, ``credential_ref_missing``).
2. **Vocabulary** - the operation must be a normalized operation the manifest lists, with
   only accepted parameters, every required parameter, and a target when it needs one
   (``unknown_operation``, ``unsupported_operation``, ``invalid_parameters``).
3. **Idempotency** - a succeeded receipt for the same ``(adapter, reservation,
   idempotency key)`` is returned unchanged and nothing runs; the same key with a
   different payload is ``idempotency_conflict``. Failed and timed-out calls are not
   remembered: a retry with the same key runs again and must find and complete its own
   partial work (handlers tag provider resources with the key).
4. **Ownership** - a ``resource_id`` must name a resource of the context's reservation
   (``resource_not_found``, ``outside_context``). Handlers resolve targets only within the
   reservation, so no call can reach another reservation's resources.
5. **Handler** - ``do_<operation with dots as underscores>(call)`` runs and records what
   it created, released and changed on the :class:`Call`. Exceptions become receipts:
   :class:`AdapterRejectedError` -> ``rejected``, :class:`AdapterTimeoutError` ->
   ``timed_out``, any other error -> ``failed``. Resources recorded before the failure are
   listed in ``resources_created`` (a truthful partial create).
6. **Screening** - error messages, operator actions, error details and success outputs
   pass the domain secret/command guard. Credential-looking text is replaced, offending
   details are dropped (only their count is kept), and outputs that fail the guard turn
   the call into ``failed``/``adapter_internal_error``. If receipt data cannot be
   validated at all, ``execute`` still returns a ``failed``/``adapter_internal_error``
   receipt listing every resource the call created, released or changed: it never raises
   after a side effect.
7. **Audit** - every call that is not a succeeded read emits an ``adapter.call`` audit
   event with the context's tenant and correlation ID.

Responsibilities that stay with callers and adapters:

* ``timeout_seconds`` is carried to the handler (``call.request.timeout_seconds``) and is
  not part of the payload hash. The base class does not enforce it: an adapter maps it to
  its provider wait (e.g. vSphere wait-for-task) and raises ``AdapterTimeoutError`` when it
  expires; the workflow engine enforces its own step deadline.
* Handlers must be idempotent *by themselves*: the receipt cache only answers repeats of
  succeeded calls, so a retry after ``failed``/``timed_out`` or a worker that lost its
  receipt store re-runs the handler with the same key. It must find what that key already
  did at the provider and neither duplicate nor re-apply it (the conformance check
  ``idempotent_replay`` enforces this).
* ``lifecycle.cleanup`` is idempotent like every call, so each teardown or reconcile pass
  needs a fresh idempotency key; reusing a key returns the earlier receipt.

Subclasses implement: the family operations their manifest lists, ``lifecycle.stop``
(safe stop) and ``lifecycle.cleanup`` (remove everything held for the reservation),
:meth:`Adapter.provider_inventory` (provider truth for reconciliation) and
:meth:`Adapter.check_health`. ``discover``, ``validate_placement``, ``observe`` and
``export_artifacts`` have working defaults.

See ``cyberrange.adapters`` (package docstring) for the whole guide.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from pydantic import BaseModel, TypeAdapter, ValidationError

from cyberrange.adapters.connection import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    ProbeReason,
    ProbeResult,
    ProbeTarget,
)
from cyberrange.adapters.errors import (
    AdapterError,
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    ErrorCode,
)
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.model import (
    AdapterRequest,
    ArtifactRef,
    Effect,
    ErrorInfo,
    ExecutionReceipt,
    HealthCheckResult,
    HealthReport,
    HealthStatus,
    LimitsReport,
    LimitValue,
    Observation,
    ProgressReport,
    ProviderResource,
    ReceiptStatus,
    ResourceRef,
    WorkloadContext,
)
from cyberrange.adapters.operations import (
    CLEANUP,
    DISCOVER,
    EXPORT_ARTIFACTS,
    OBSERVE,
    OPERATIONS,
    STOP,
    VALIDATE_PLACEMENT,
    OperationSpec,
    operations_for,
)
from cyberrange.adapters.store import InMemoryReceiptStore, ReceiptStore
from cyberrange.domain import (
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    Name,
    canonical_hash,
    find_forbidden_content,
    looks_like_secret_value,
)
from cyberrange.domain import HealthStatus as ProbeStatus

_MISSING: Any = object()

_STATUS_FOR: dict[type[AdapterError], ReceiptStatus] = {
    AdapterRejectedError: ReceiptStatus.REJECTED,
    AdapterTimeoutError: ReceiptStatus.TIMED_OUT,
}


@dataclass
class Call:
    """One handler invocation: inputs plus what the handler did so far."""

    context: WorkloadContext
    request: AdapterRequest
    spec: OperationSpec
    started_at: datetime
    resource: ProviderResource | None = None
    """The resource named by ``request.resource_id``, already ownership-checked."""
    created: list[ResourceRef] = field(default_factory=list)
    released: list[ResourceRef] = field(default_factory=list)
    affected: list[ResourceRef] = field(default_factory=list)
    outputs: dict[str, Any] = field(default_factory=dict)
    artifacts: list[ArtifactRef] = field(default_factory=list)
    observation: Observation | None = None
    flags: dict[str, Any] = field(default_factory=dict)
    """Scratch space for adapter-specific hooks (e.g. injected faults)."""

    @property
    def reservation_id(self) -> str:
        return self.context.reservation_id

    @property
    def key(self) -> str:
        return self.request.idempotency_key

    @property
    def target(self) -> str:
        """The request's target; only call on operations that require one."""
        if self.request.target is None:
            raise AdapterRejectedError(
                f"{self.spec.name} needs a target", code=ErrorCode.INVALID_PARAMETERS
            )
        return self.request.target

    def param(self, name: str, default: Any = _MISSING) -> Any:
        if name in self.request.parameters:
            return self.request.parameters[name]
        if default is _MISSING:
            raise AdapterRejectedError(
                f"parameter {name!r} is required for {self.spec.name}",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"parameter": name},
            )
        return default

    def typed_param(self, name: str, kind: type | tuple[type, ...], default: Any = _MISSING) -> Any:
        """A parameter checked against a Python type (``bool`` is never an ``int``)."""
        value = self.param(name, default)
        if value is default and default is not _MISSING:
            return value
        bad_bool = isinstance(value, bool) and bool not in (
            kind if isinstance(kind, tuple) else (kind,)
        )
        if bad_bool or not isinstance(value, kind):
            raise AdapterRejectedError(
                f"parameter {name!r} has the wrong type",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"parameter": name},
            )
        return value

    def _ref(self, resource: ProviderResource | ResourceRef) -> ResourceRef:
        if isinstance(resource, ResourceRef):
            ref = resource
        else:
            ref = resource.ref(resource.reservation_id)
        if ref.reservation_id != self.reservation_id:
            raise InvariantViolationError(
                "an adapter recorded a resource of another reservation",
                code="foreign_resource_recorded",
                details={"resource_id": ref.id},
            )
        return ref

    def record_created(self, resource: ProviderResource | ResourceRef) -> None:
        ref = self._ref(resource)
        if ref not in self.created:
            self.created.append(ref)

    def record_released(self, resource: ProviderResource | ResourceRef) -> None:
        ref = self._ref(resource)
        if ref not in self.released:
            self.released.append(ref)

    def record_affected(self, resource: ProviderResource | ResourceRef) -> None:
        ref = self._ref(resource)
        if ref not in self.affected and ref not in self.created:
            self.affected.append(ref)

    @property
    def has_effects(self) -> bool:
        return bool(self.created or self.released or self.affected)


Handler = Callable[[Call], None]


class Adapter:
    """Base of every adapter. See the module docstring for the call pipeline."""

    FAMILY: ClassVar[AdapterFamily]
    REQUIRED_OPERATIONS: ClassVar[tuple[str, ...]] = ()
    """Family operations every adapter of the family must support (beyond lifecycle)."""

    def __init__(
        self,
        *,
        manifest: CapabilityManifest,
        site: str,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        receipts: ReceiptStore | None = None,
    ) -> None:
        if manifest.family is not self.FAMILY:
            raise InvariantViolationError(
                f"{type(self).__name__} is a {self.FAMILY.value} adapter but its manifest "
                f"declares {manifest.family.value}",
                code="manifest_family_mismatch",
            )
        missing = [op for op in self.REQUIRED_OPERATIONS if op not in manifest.operations]
        unhandled = [
            op for op in manifest.operations if not callable(getattr(self, _handler(op), None))
        ]
        if missing or unhandled:
            raise InvariantViolationError(
                "adapter does not implement its family contract",
                code="adapter_contract_incomplete",
                details={"missing_operations": missing, "unhandled_operations": unhandled},
            )
        self.manifest = manifest
        self.site = check_site(site)
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.receipt_store: ReceiptStore = (
            receipts if receipts is not None else (InMemoryReceiptStore())
        )
        self._lock = threading.RLock()

    # -- identity -------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def family(self) -> AdapterFamily:
        return self.manifest.family

    @property
    def provider(self) -> str:
        return self.manifest.provider

    # -- the one entry point --------------------------------------------------------

    def execute(self, context: WorkloadContext, request: AdapterRequest) -> ExecutionReceipt:
        """Run one normalized command under ``context`` and return its receipt."""
        if not isinstance(context, WorkloadContext) or not isinstance(request, AdapterRequest):
            raise InvariantViolationError(
                "execute takes a WorkloadContext and an AdapterRequest", code="bad_adapter_call"
            )
        with self._lock:
            started = self.clock.now()
            spec = OPERATIONS.get(request.operation)
            try:
                self._check_context(context, started)
                spec = self._check_request(request)
            except AdapterError as exc:
                return self._finish_error(context, request, spec, started, None, exc)

            cached = self.receipt_store.get(
                self.name, context.reservation_id, request.idempotency_key
            )
            if cached is not None:
                if cached.request_hash == request.payload_hash():
                    return cached
                conflict = AdapterRejectedError(
                    "idempotency key reused with a different request",
                    code=ErrorCode.IDEMPOTENCY_CONFLICT,
                    details={"receipt_id": cached.id},
                )
                return self._finish_error(context, request, spec, started, None, conflict)

            call = Call(context=context, request=request, spec=spec, started_at=started)
            try:
                if request.resource_id is not None:
                    call.resource = self._owned_resource(context, request.resource_id)
                self._invoke(call, getattr(self, spec.handler_name))
            except AdapterError as exc:
                return self._finish_error(context, request, spec, started, call, exc)
            except DomainValidationError as exc:
                if call.has_effects:
                    # Invalid data built by the adapter after it acted: an adapter fault.
                    wrapped: AdapterError = AdapterFailedError(
                        "the adapter built invalid data after acting at the provider",
                        code=ErrorCode.ADAPTER_INTERNAL_ERROR,
                        details={"validation_code": exc.code},
                        operator_action="inspect the adapter; the resources listed in this "
                        "receipt exist at the provider",
                    )
                else:
                    wrapped = AdapterRejectedError(
                        exc.message, code=ErrorCode.INVALID_PARAMETERS, details=exc.details
                    )
                return self._finish_error(context, request, spec, started, call, wrapped)
            except CyberRangeError as exc:
                wrapped = AdapterFailedError(exc.message, code=exc.code, details=exc.details)
                return self._finish_error(context, request, spec, started, call, wrapped)
            except Exception as exc:  # an adapter bug still yields a structured receipt
                wrapped = AdapterFailedError(
                    f"adapter raised {type(exc).__name__}",
                    code=ErrorCode.ADAPTER_INTERNAL_ERROR,
                    details={"exception": type(exc).__name__},
                    operator_action="inspect the adapter and provider inventory for this "
                    "reservation before retrying",
                )
                return self._finish_error(context, request, spec, started, call, wrapped)

            if _screen_map(call.outputs)[1]:
                withheld = AdapterFailedError(
                    "adapter outputs contained credential- or command-like content and were "
                    "withheld",
                    code=ErrorCode.ADAPTER_INTERNAL_ERROR,
                    operator_action="fix the adapter; the resources listed in this receipt "
                    "exist at the provider",
                )
                call.outputs.clear()
                return self._finish_error(context, request, spec, started, call, withheld)
            receipt = self._safe_receipt(
                context, request, spec, started, ReceiptStatus.SUCCEEDED, None, call
            )
            if receipt.ok:
                self.receipt_store.put(receipt)
            if spec.effect is not Effect.READ or not receipt.ok:
                self._audit(context, receipt)
            return receipt

    def call(
        self,
        context: WorkloadContext,
        operation: str,
        idempotency_key: str,
        *,
        target: str | None = None,
        resource_id: str | None = None,
        timeout_seconds: int | None = None,
        **parameters: Any,
    ) -> ExecutionReceipt:
        """Build an :class:`AdapterRequest` and :meth:`execute` it.

        A request that does not even parse (e.g. a credential value in ``parameters``)
        raises ``DomainValidationError``: it never reaches the adapter.
        """
        request = AdapterRequest.parse(
            {
                "operation": operation,
                "idempotency_key": idempotency_key,
                "target": target,
                "resource_id": resource_id,
                "parameters": parameters,
                "timeout_seconds": timeout_seconds,
            }
        )
        return self.execute(context, request)

    # Lifecycle helpers (plan §5.1): the universal operations.

    def discover(self, context: WorkloadContext, idempotency_key: str) -> ExecutionReceipt:
        return self.call(context, DISCOVER, idempotency_key)

    def validate_placement(
        self,
        context: WorkloadContext,
        idempotency_key: str,
        requirements: Mapping[str, int] | None = None,
    ) -> ExecutionReceipt:
        return self.call(
            context, VALIDATE_PLACEMENT, idempotency_key, requirements=dict(requirements or {})
        )

    def observe(self, context: WorkloadContext, idempotency_key: str) -> ExecutionReceipt:
        return self.call(context, OBSERVE, idempotency_key)

    def stop(
        self, context: WorkloadContext, idempotency_key: str, reason: str | None = None
    ) -> ExecutionReceipt:
        params = {} if reason is None else {"reason": reason}
        return self.call(context, STOP, idempotency_key, **params)

    def export_artifacts(self, context: WorkloadContext, idempotency_key: str) -> ExecutionReceipt:
        return self.call(context, EXPORT_ARTIFACTS, idempotency_key)

    def cleanup(
        self,
        context: WorkloadContext,
        idempotency_key: str,
        resource_ids: Iterable[str] | None = None,
    ) -> ExecutionReceipt:
        params = {} if resource_ids is None else {"resource_ids": sorted(resource_ids)}
        return self.call(context, CLEANUP, idempotency_key, **params)

    # -- what subclasses provide ----------------------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        """Provider truth: every resource this adapter manages at its site (owned by any
        reservation, or by none), sorted by ID; optionally only one reservation's."""
        raise NotImplementedError

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        """Run the manifest's health checks (at least one result)."""
        raise NotImplementedError

    def do_lifecycle_stop(self, call: Call) -> None:
        raise NotImplementedError

    def do_lifecycle_cleanup(self, call: Call) -> None:
        raise NotImplementedError

    # -- overridable defaults -------------------------------------------------------

    def probe(
        self,
        target: ProbeTarget | None = None,
        *,
        timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    ) -> ProbeResult:
        """Side-effect-free health probe: status, latency and a stable reason code.

        The default derives the answer from :meth:`check_health` (no external endpoint). An
        adapter that reaches an external system overrides it, honouring ``target`` (its
        connection) and ``timeout_seconds``; it must not create, change or delete anything,
        emit audit events, or put an endpoint, credential or exception text in the result.
        The platform also bounds the call with its own deadline."""
        started = self.clock.now()
        if target is not None:
            requirement = self.manifest.connection
            if requirement is None or requirement.connection_type != target.connection_type:
                return self._probe_result(
                    ProbeStatus.DOWN, ProbeReason.CONNECTION_TYPE_MISMATCH, started
                )
        try:
            checks = tuple(self.check_health())
        except Exception:  # a failing check is "down"; its message is never surfaced
            return self._probe_result(ProbeStatus.DOWN, ProbeReason.PROBE_ERROR, started)
        worst = max(checks, key=lambda c: c.status.rank).status if checks else None
        if worst is HealthStatus.HEALTHY:
            return self._probe_result(ProbeStatus.HEALTHY, ProbeReason.OK, started)
        if worst is HealthStatus.DEGRADED:
            return self._probe_result(ProbeStatus.DEGRADED, ProbeReason.DEGRADED, started)
        return self._probe_result(ProbeStatus.DOWN, ProbeReason.UNHEALTHY, started)

    def _probe_result(
        self, status: ProbeStatus, reason: ProbeReason, started: datetime
    ) -> ProbeResult:
        now = self.clock.now()
        latency = max(0, int((now - started).total_seconds() * 1000))
        return ProbeResult(status=status, reason=reason.value, latency_ms=latency, observed_at=now)

    def health(self) -> HealthReport:
        return HealthReport.from_checks(
            adapter=self.name, checks=tuple(self.check_health()), observed_at=self.clock.now()
        )

    def progress(self, context: WorkloadContext) -> tuple[ProgressReport, ...]:
        """Per-resource progress for the reservation (default: from inventory state)."""
        reports = []
        for res in self.provider_inventory(context.reservation_id):
            percent = 100 if res.state in {"present", "running", "stopped"} else 50
            reports.append(ProgressReport(target=res.name, state=res.state, percent=percent))
        return tuple(reports)

    def limits(self, context: WorkloadContext) -> LimitsReport:
        """Capacity limits from the manifest with site-wide usage counted by kind."""
        inventory = self.provider_inventory()
        values = tuple(
            LimitValue(
                name=kind,
                limit=limit,
                used=sum(1 for r in inventory if r.kind == kind and r.reservation_id is not None),
            )
            for kind, limit in sorted(self.manifest.tool.capacity.items())
        )
        return LimitsReport(values=values, safety=self.manifest.policy.safety_limits)

    def artifacts(self, context: WorkloadContext) -> tuple[ArtifactRef, ...]:
        """Native artifacts produced for the reservation (default: none)."""
        return ()

    def _invoke(self, call: Call, handler: Handler) -> None:
        """Run a handler. Providers hook in here (e.g. the mock's fault injection)."""
        handler(call)

    # -- universal handlers with defaults -------------------------------------------

    def do_lifecycle_discover(self, call: Call) -> None:
        m = self.manifest
        call.outputs.update(
            {
                "adapter": m.name,
                "version": m.version,
                "family": m.family.value,
                "provider": m.provider,
                "site": self.site,
                "manifest_hash": m.content_hash(),
                "operations": list(m.operations),
                "capabilities": list(m.capabilities),
            }
        )

    def do_lifecycle_validate_placement(self, call: Call) -> None:
        requirements = call.param("requirements", {})
        if not isinstance(requirements, Mapping):
            raise AdapterRejectedError(
                "requirements must be a map of capacity name to count",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        usage = {v.name: v for v in self.limits(call.context).values}
        shortfalls: dict[str, Any] = {}
        for name in sorted(requirements):
            wanted = requirements[name]
            if isinstance(wanted, bool) or not isinstance(wanted, int) or wanted < 0:
                raise AdapterRejectedError(
                    f"requirement {name!r} must be a non-negative integer",
                    code=ErrorCode.INVALID_PARAMETERS,
                )
            limit = usage.get(name)
            if limit is None:
                shortfalls[name] = "not offered by this adapter"
                continue
            free = None if limit.limit is None else limit.limit - (limit.used or 0)
            if free is not None and wanted > free:
                shortfalls[name] = f"needs {wanted}, {free} free"
        if shortfalls:
            raise AdapterRejectedError(
                "placement requirements cannot be met at this site",
                code=ErrorCode.PLACEMENT_REJECTED,
                details={"shortfalls": shortfalls},
            )
        call.outputs["placement"] = "accepted"

    def do_lifecycle_observe(self, call: Call) -> None:
        call.observation = Observation(
            health=self.health(),
            progress=self.progress(call.context),
            limits=self.limits(call.context),
        )

    def do_lifecycle_export_artifacts(self, call: Call) -> None:
        call.artifacts.extend(self.artifacts(call.context))

    # -- internals ------------------------------------------------------------------

    def _check_context(self, context: WorkloadContext, now: datetime) -> None:
        if now < context.issued_at:
            raise AdapterRejectedError(
                "workload context is not valid yet", code=ErrorCode.CONTEXT_NOT_YET_VALID
            )
        if now >= context.expires_at:
            raise AdapterRejectedError(
                "workload context has expired", code=ErrorCode.CONTEXT_EXPIRED
            )
        if context.site != self.site:
            raise AdapterRejectedError(
                "workload context is for another site",
                code=ErrorCode.CONTEXT_SITE_MISMATCH,
                details={"context_site": context.site, "adapter_site": self.site},
            )
        if not context.allows(family=self.family, adapter=self.name):
            raise AdapterRejectedError(
                "workload context does not allow this adapter",
                code=ErrorCode.CONTEXT_SCOPE_DENIED,
                details={"adapter": self.name, "family": self.family.value},
            )
        requirement = self.manifest.connection
        if requirement is not None and requirement.required:
            ref = context.connections.get(requirement.connection_type)
            if ref is None:
                raise AdapterRejectedError(
                    "workload context lacks the connection reference the adapter needs",
                    code=ErrorCode.CONNECTION_REF_MISSING,
                    details={"connection_type": requirement.connection_type},
                )
            if ref.connection_type != requirement.connection_type:
                raise AdapterRejectedError(
                    "the connection reference is of another connection type",
                    code=ErrorCode.CONNECTION_TYPE_MISMATCH,
                    details={"connection_type": requirement.connection_type},
                )
        missing = sorted(set(self.manifest.policy.secret_references) - set(context.credentials))
        if missing:
            raise AdapterRejectedError(
                "workload context lacks required credential references",
                code=ErrorCode.CREDENTIAL_REF_MISSING,
                details={"missing": missing},
            )

    def _check_request(self, request: AdapterRequest) -> OperationSpec:
        spec = OPERATIONS.get(request.operation)
        if spec is None:
            raise AdapterRejectedError(
                f"{request.operation!r} is not a normalized operation",
                code=ErrorCode.UNKNOWN_OPERATION,
            )
        if not self.manifest.supports(spec.name):
            raise AdapterRejectedError(
                f"{self.name} does not support {spec.name}",
                code=ErrorCode.UNSUPPORTED_OPERATION,
            )
        accepted = self.manifest.accepted_parameters(spec.name)
        unknown = sorted(set(request.parameters) - accepted)
        missing = sorted(spec.required - set(request.parameters))
        if unknown or missing:
            raise AdapterRejectedError(
                "request parameters do not match the operation",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"unknown": unknown, "missing": missing},
            )
        if spec.targeted and request.target is None and request.resource_id is None:
            raise AdapterRejectedError(
                f"{spec.name} needs a target or a resource_id",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        return spec

    def _owned_resource(self, context: WorkloadContext, resource_id: str) -> ProviderResource:
        """The resource ``resource_id`` if it belongs to the context's reservation."""
        found = [r for r in self.provider_inventory() if r.id == resource_id]
        if not found:
            raise AdapterRejectedError(
                "no such provider resource",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"resource_id": resource_id},
            )
        resource = found[0]
        if resource.reservation_id != context.reservation_id:
            raise AdapterRejectedError(
                "resource does not belong to the context's reservation",
                code=ErrorCode.OUTSIDE_CONTEXT,
                details={"resource_id": resource_id},
            )
        return resource

    def _finish_error(
        self,
        context: WorkloadContext,
        request: AdapterRequest,
        spec: OperationSpec | None,
        started: datetime,
        call: Call | None,
        exc: AdapterError,
    ) -> ExecutionReceipt:
        status = next(
            (st for kind, st in _STATUS_FOR.items() if isinstance(exc, kind)),
            ReceiptStatus.FAILED,
        )
        if status is ReceiptStatus.REJECTED and call is not None and call.has_effects:
            status = ReceiptStatus.FAILED  # something happened: never report it as refused
        message, message_redacted = _screen_text(exc.message)
        action, action_redacted = _screen_text(exc.operator_action)
        details, redacted = _screen_map(exc.details)
        if redacted:
            details = {"redacted_entries": len(redacted)}
        if message_redacted or action_redacted:
            details["message_redacted"] = True
        try:
            error = ErrorInfo.parse(
                {
                    "code": exc.code,
                    "message": message or exc.code,
                    "retryable": exc.retryable,
                    "details": details,
                    "operator_action": action,
                }
            )
        except CyberRangeError as bad:
            error = _internal_error(bad)
        receipt = self._safe_receipt(context, request, spec, started, status, error, call)
        self._audit(context, receipt)
        return receipt

    def _safe_receipt(
        self,
        context: WorkloadContext,
        request: AdapterRequest,
        spec: OperationSpec | None,
        started: datetime,
        status: ReceiptStatus,
        error: ErrorInfo | None,
        call: Call | None,
    ) -> ExecutionReceipt:
        """Build the receipt; if the adapter's data cannot be put in one, still return a
        ``failed`` receipt that lists every resource the call touched (never raise after
        side effects)."""
        try:
            return self._receipt(context, request, spec, started, status, error, call)
        except CyberRangeError as bad:
            fallback_status = (
                ReceiptStatus.REJECTED
                if status is ReceiptStatus.REJECTED and (call is None or not call.has_effects)
                else ReceiptStatus.FAILED
            )
            if call is not None:
                call.outputs.clear()
                call.artifacts.clear()
                call.observation = None
            return self._receipt(
                context, request, spec, started, fallback_status, _internal_error(bad), call
            )

    def _receipt(
        self,
        context: WorkloadContext,
        request: AdapterRequest,
        spec: OperationSpec | None,
        started: datetime,
        status: ReceiptStatus,
        error: ErrorInfo | None,
        call: Call | None,
    ) -> ExecutionReceipt:
        data: dict[str, Any] = {
            "id": self.ids.new_id(IdPrefix.RECEIPT),
            "adapter": self.name,
            "adapter_version": self.version,
            "family": self.family,
            "provider": self.provider,
            "site": self.site,
            "operation": request.operation,
            "phase": spec.phase if spec is not None else None,
            "reservation_id": context.reservation_id,
            "tenant": context.tenant,
            "correlation_id": context.correlation_id,
            "idempotency_key": request.idempotency_key,
            "request_hash": request.payload_hash(),
            "target": request.target,
            "status": status,
            "error": error,
            "started_at": started,
            "finished_at": self.clock.now(),
        }
        if call is not None and status is not ReceiptStatus.REJECTED:
            data.update(
                {
                    "resources_created": tuple(call.created),
                    "resources_released": tuple(call.released),
                    "resources_affected": tuple(call.affected),
                    "outputs": _json_safe(call.outputs),
                    # Re-validated from plain data: an adapter-built model (even one made
                    # with ``model_construct``) never reaches a receipt unchecked.
                    "artifacts": tuple(_as_data(a) for a in call.artifacts),
                    "observation": _as_data(call.observation),
                }
            )
        return ExecutionReceipt.parse(data)

    def _audit(self, context: WorkloadContext, receipt: ExecutionReceipt) -> None:
        outcome = {
            ReceiptStatus.SUCCEEDED: AuditOutcome.SUCCESS,
            ReceiptStatus.REJECTED: AuditOutcome.DENIED,
        }.get(receipt.status, AuditOutcome.FAILURE)
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor=context.actor,
                action="adapter.call",
                subject_type="adapter_receipt",
                subject_id=receipt.id,
                tenant=context.tenant,
                correlation_id=context.correlation_id,
                outcome=outcome,
                details={
                    "adapter": receipt.adapter,
                    "adapter_version": receipt.adapter_version,
                    "operation": receipt.operation,
                    "reservation_id": receipt.reservation_id,
                    "idempotency_key": receipt.idempotency_key,
                    "status": receipt.status.value,
                    "error_code": receipt.error_code,
                    "resources_created": [r.id for r in receipt.resources_created],
                    "resources_released": [r.id for r in receipt.resources_released],
                },
            )
        )


_REDACTED_TEXT = "error text withheld: it contained credential-like content"


def _screen_text(text: str | None) -> tuple[str | None, bool]:
    """Bounded text with credential-looking content replaced (never echoed)."""
    if text is None:
        return None, False
    if looks_like_secret_value(text):
        return _REDACTED_TEXT, True
    return text[:4000], False


def _screen_map(data: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """JSON-safe copy of ``data`` and the paths the secret/command guard objects to."""
    safe = _json_safe(data)
    return safe, [path for _, path in find_forbidden_content(safe)]


def _as_data(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value


def _internal_error(bad: CyberRangeError) -> ErrorInfo:
    return ErrorInfo(
        code=ErrorCode.ADAPTER_INTERNAL_ERROR,
        message="the adapter produced receipt data that failed validation; it was withheld",
        retryable=False,
        details={"validation_code": bad.code},
        operator_action="inspect the adapter and the provider inventory for this "
        "reservation before retrying",
    )


_SITE = TypeAdapter(Name)


def check_site(site: str) -> str:
    """A site name must be a non-empty domain ``Name``; anything else fails closed."""
    try:
        return _SITE.validate_python(site, strict=True)
    except ValidationError:
        raise DomainValidationError(
            "a site must be a non-empty name", code="invalid_site"
        ) from None


def _handler(operation: str) -> str:
    return "do_" + operation.replace(".", "_")


def _json_safe(value: Any) -> Any:
    """Plain JSON-like data for receipt outputs/details (enums by value, sets sorted)."""
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in sorted(value.items(), key=lambda i: str(i[0]))}
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(_json_safe(v) for v in value)
    if isinstance(value, str | bool | int | float) or value is None:
        return value.value if hasattr(value, "value") and isinstance(value, str) else value
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


# -- family interfaces --------------------------------------------------------------


class ComputeAdapter(Adapter):
    """Compute family (plan §4.4): create/clone, configure, snapshot/revert, power,
    delete VM and container workloads. Maps onto vSphere as clone-from-template,
    reconfigure, power on/off, snapshot/revert/remove and destroy."""

    FAMILY = AdapterFamily.COMPUTE
    REQUIRED_OPERATIONS = (
        "compute.workload.configure",
        "compute.workload.power_on",
        "compute.workload.power_off",
        "compute.workload.delete",
    )

    def clone_vm(
        self, context: WorkloadContext, key: str, target: str, *, template: str, **params: Any
    ) -> ExecutionReceipt:
        return self.call(
            context, "compute.vm.clone", key, target=target, template=template, **params
        )

    def create_vm(
        self, context: WorkloadContext, key: str, target: str, *, image: str, **params: Any
    ) -> ExecutionReceipt:
        return self.call(context, "compute.vm.create", key, target=target, image=image, **params)

    def create_container(
        self, context: WorkloadContext, key: str, target: str, *, image: str, **params: Any
    ) -> ExecutionReceipt:
        return self.call(
            context, "compute.container.create", key, target=target, image=image, **params
        )

    def configure(
        self, context: WorkloadContext, key: str, target: str, **params: Any
    ) -> ExecutionReceipt:
        return self.call(context, "compute.workload.configure", key, target=target, **params)

    def snapshot(
        self, context: WorkloadContext, key: str, target: str, *, snapshot: str
    ) -> ExecutionReceipt:
        return self.call(
            context, "compute.workload.snapshot", key, target=target, snapshot=snapshot
        )

    def revert(
        self, context: WorkloadContext, key: str, target: str, *, snapshot: str
    ) -> ExecutionReceipt:
        return self.call(context, "compute.workload.revert", key, target=target, snapshot=snapshot)

    def power_on(self, context: WorkloadContext, key: str, target: str) -> ExecutionReceipt:
        return self.call(context, "compute.workload.power_on", key, target=target)

    def power_off(self, context: WorkloadContext, key: str, target: str) -> ExecutionReceipt:
        return self.call(context, "compute.workload.power_off", key, target=target)

    def suspend(self, context: WorkloadContext, key: str, target: str) -> ExecutionReceipt:
        """Suspend a running workload, keeping its resources and addresses (an optional
        operation: an adapter whose manifest does not list it refuses with
        ``unsupported_operation``)."""
        return self.call(context, "compute.workload.suspend", key, target=target)

    def resume(self, context: WorkloadContext, key: str, target: str) -> ExecutionReceipt:
        """Resume a suspended workload (optional, like :meth:`suspend`)."""
        return self.call(context, "compute.workload.resume", key, target=target)

    def delete(self, context: WorkloadContext, key: str, target: str) -> ExecutionReceipt:
        return self.call(context, "compute.workload.delete", key, target=target)


class NetworkAdapter(Adapter):
    """Network family (plan §4.4): segments, port binding, routes, ACLs, NAT and approved
    mirror/TAP configurations. Maps onto vSphere as one distributed port group per
    segment (VLAN-tagged), NIC backing changes, and VDS port-mirroring sessions."""

    FAMILY = AdapterFamily.NETWORK
    REQUIRED_OPERATIONS = (
        "network.segment.create",
        "network.segment.delete",
        "network.port.bind",
        "network.port.unbind",
    )

    def create_segment(
        self, context: WorkloadContext, key: str, target: str, **params: Any
    ) -> ExecutionReceipt:
        return self.call(context, "network.segment.create", key, target=target, **params)

    def bind_port(
        self,
        context: WorkloadContext,
        key: str,
        target: str,
        *,
        workload: str,
        port: str,
        segment: str,
        **params: Any,
    ) -> ExecutionReceipt:
        return self.call(
            context,
            "network.port.bind",
            key,
            target=target,
            workload=workload,
            port=port,
            segment=segment,
            **params,
        )

    def create_mirror(
        self,
        context: WorkloadContext,
        key: str,
        target: str,
        *,
        source_segment: str,
        destination_workload: str,
        destination_port: str,
        **params: Any,
    ) -> ExecutionReceipt:
        return self.call(
            context,
            "network.mirror.create",
            key,
            target=target,
            source_segment=source_segment,
            destination_workload=destination_workload,
            destination_port=destination_port,
            **params,
        )


class PhysicalLabAdapter(Adapter):
    """Physical-lab family (plan §4.4): reserve DUTs, map interfaces, validate cabling,
    PDU control, health."""

    FAMILY = AdapterFamily.PHYSICAL_LAB
    REQUIRED_OPERATIONS = ("physical.device.reserve", "physical.device.release")


class AccessAdapter(Adapter):
    """Access family (plan §4.4, §8): per-range grants, routes, DNS, tunnels, revocation.
    Implemented by ``cyberrange.access`` (T08)."""

    FAMILY = AdapterFamily.ACCESS
    REQUIRED_OPERATIONS = ("access.grant.issue", "access.grant.revoke")


class TrafficAttackAdapter(Adapter):
    """Traffic/attack family (plan §4.4, §5): attach engines, configure approved profiles,
    start/pause/stop within budgets, export results, detach. Implemented by
    ``cyberrange.stimulus`` (T11). ``lifecycle.stop`` is the emergency stop: it halts every
    running stimulus of the reservation and keeps the results so far."""

    FAMILY = AdapterFamily.TRAFFIC_ATTACK
    REQUIRED_OPERATIONS = (
        "stimulus.engine.attach",
        "stimulus.profile.configure",
        "stimulus.run.start",
        "stimulus.run.stop",
        "stimulus.results.export",
        "stimulus.engine.detach",
    )


class TelemetryAdapter(Adapter):
    """Telemetry family (plan §4.4): collectors, syslog/endpoint/flow/pcap sources,
    collection control, artifact export."""

    FAMILY = AdapterFamily.TELEMETRY
    REQUIRED_OPERATIONS = (
        "telemetry.collector.attach",
        "telemetry.collector.detach",
        "telemetry.artifacts.export",
    )


FAMILY_INTERFACES: dict[AdapterFamily, type[Adapter]] = {
    cls.FAMILY: cls
    for cls in (
        ComputeAdapter,
        NetworkAdapter,
        PhysicalLabAdapter,
        AccessAdapter,
        TrafficAttackAdapter,
        TelemetryAdapter,
    )
}


def family_operations(family: AdapterFamily) -> tuple[str, ...]:
    """Every normalized operation an adapter of ``family`` may list (lifecycle included)."""
    return operations_for(family, include_universal=True)


def receipt_digest(receipt: ExecutionReceipt) -> str:
    """Content hash of a receipt (for evidence and plan records)."""
    return canonical_hash(receipt)


__all__ = [
    "FAMILY_INTERFACES",
    "AccessAdapter",
    "Adapter",
    "Call",
    "ComputeAdapter",
    "Handler",
    "HealthStatus",
    "NetworkAdapter",
    "PhysicalLabAdapter",
    "TelemetryAdapter",
    "TrafficAttackAdapter",
    "family_operations",
    "receipt_digest",
]
