"""The IaC runner as a T06 adapter (compute family): ``IacComputeAdapter``.

It realises a node from its approved definition. The plan's creating step (``compute.vm.create``,
``compute.vm.clone`` or ``compute.container.create``) names the node as its target; the
adapter looks up the node's :class:`~cyberrange.compiler.DefinitionBinding` (the pin, engine,
entry point, validated parameters and context the compiler copied into the step) through a
:class:`BindingSource`, and has the :class:`~cyberrange.iac.runner.IacRunner` apply it.
``compute.workload.delete`` and ``lifecycle.cleanup`` destroy from the node's recorded state
only. A node with no binding is refused (fail closed): the adapter never creates a workload
from request parameters alone.

The adapter reaches its external system only through the connection reference in the
workload context: with a :class:`TargetResolver` it resolves it (``ConnectionService.target_for``)
and the credential goes to the engine as an environment, never into a request, receipt or
event. The manifest declares the ``simulated`` connection type (optional); a live adapter
declares ``vcenter`` or ``container_host`` through :func:`iac_manifest`.

Power and reconfiguration of a running machine belong to the provider adapter (D7(c)). This
adapter implements them only against the simulated infrastructure (so the compute contract is
complete there) and refuses them otherwise.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Protocol

from cyberrange.adapters import (
    Call,
    CapabilityManifest,
    ComputeAdapter,
    ConnectionRef,
    ConnectionRequirement,
    ProbeTarget,
    ProviderResource,
    ReceiptStore,
)
from cyberrange.adapters.connection_types import SIMULATED
from cyberrange.adapters.errors import (
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    ErrorCode,
)
from cyberrange.adapters.model import HealthCheckResult, HealthStatus, ResourceRef
from cyberrange.adapters.operations import operations_for
from cyberrange.compiler import DefinitionBinding
from cyberrange.domain import (
    AdapterFamily,
    AuditSink,
    Clock,
    CyberRangeError,
    IdempotencyConflictError,
    IdFactory,
    derive_key,
)
from cyberrange.iac.errors import (
    DefinitionRefusedError,
    EngineUnavailableError,
    IacCapacityError,
    IacConnectionError,
)
from cyberrange.iac.model import IacReceipt, IacStatus, ResourceView, RunRequest, StateKey
from cyberrange.iac.runner import IacRunner
from cyberrange.iac.simulated import SimResource, SimulatedInfrastructure

ADAPTER_NAME = "iac-compute"
ADAPTER_VERSION = "1.0.0"
PROVIDER = "iac"

IAC_ERROR_CODES: tuple[str, ...] = (
    "definition_approval_invalid",
    "definition_binding_mismatch",
    "definition_binding_missing",
    "definition_deprecated",
    "definition_digest_mismatch",
    "definition_files_changed",
    "definition_unapproved",
    "definition_unknown",
    "declared_output_missing",
    "destroy_failed",
    "engine_cancelled",
    "engine_error",
    "engine_failed",
    "engine_internal_error",
    "engine_timeout",
    "engine_unavailable",
    "entry_invalid",
    "entry_missing",
    "iac_capacity",
    "iac_connection_refused",
    "live_engine_disabled",
    "connection_not_enabled",
    "connection_required",
    "connection_type_not_allowed",
    "credential_unresolved",
    "partial_apply",
    "state_invalid",
)

_CREATE_OPS = ("compute.vm.create", "compute.vm.clone", "compute.container.create")
_OPERATIONS = (*operations_for(AdapterFamily.COMPUTE, include_universal=True),)
_SUPPORTED = (
    *_CREATE_OPS,
    "compute.workload.configure",
    "compute.workload.customize_os",
    "compute.workload.power_on",
    "compute.workload.power_off",
    "compute.workload.delete",
    *(op for op in _OPERATIONS if op.startswith("lifecycle.")),
)


def iac_manifest(
    *,
    connection: ConnectionRequirement | None = SIMULATED,
    name: str = ADAPTER_NAME,
    version: str = ADAPTER_VERSION,
    capacity: Mapping[str, int] | None = None,
) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the IaC adapter. ``connection`` is the
    connection type it needs: ``SIMULATED`` (optional) by default, ``VCENTER`` or
    ``CONTAINER_HOST`` for a live adapter."""
    live = connection is not None and connection.connection_type != "simulated"
    data: dict[str, Any] = {
        "name": name,
        "version": version,
        "family": AdapterFamily.COMPUTE,
        "provider": PROVIDER,
        "description": "Realises nodes from approved definitions with an IaC engine.",
        "operations": sorted(_SUPPORTED),
        "capabilities": ["iac", "vm.create", "container"],
        "tool": {
            "tool_type": "iac_engine",
            "modes": ["vm", "container"],
            "capacity": dict(capacity or {"vm": 256, "container": 512}),
            "locality": "site",
            "attachment_method": "provider_api",
        },
        "policy": {
            "safety_class": "standard_training",
            "safety_limits": {"max_duration_seconds": 86400},
            "stop_semantics": "immediate",
            "max_stop_seconds": 30,
            "cleanup_method": "delete_owned",
            "egress": {"mode": "range_only"} if not live else {"mode": "none"},
        },
        "runtime": {
            "health_checks": ["engine"],
            "lifecycle_callbacks": [
                "discover",
                "validate_placement",
                "reserve",
                "configure",
                "start",
                "observe",
                "stop",
                "export_artifacts",
                "release",
                "cleanup",
            ],
            "retry": {
                "max_attempts": 2,
                "backoff_seconds": 5,
                "retryable_error_codes": ["engine_error", "engine_timeout", "partial_apply"],
            },
            "error_codes": list(IAC_ERROR_CODES),
        },
    }
    if connection is not None:
        data["connection"] = connection.to_data()
    return CapabilityManifest.parse(data).sealed()


class BindingSource(Protocol):
    """Where the adapter finds the definition binding of a node (the plan step's
    ``realisation``). ``None``: the node has no binding and is refused."""

    def binding_for(self, reservation_id: str, node: str) -> DefinitionBinding | None: ...

    def nodes(self, reservation_id: str) -> tuple[str, ...]:
        """Every node of the reservation that has a binding, sorted."""
        ...


class StaticBindings:
    """An in-memory :class:`BindingSource`: bindings registered per reservation, or for
    every reservation (``reservation_id=None``)."""

    def __init__(self) -> None:
        self._by_reservation: dict[str | None, dict[str, DefinitionBinding]] = {}

    def register(self, binding: DefinitionBinding, *, reservation_id: str | None = None) -> None:
        self._by_reservation.setdefault(reservation_id, {})[binding.node] = binding

    def binding_for(self, reservation_id: str, node: str) -> DefinitionBinding | None:
        own = self._by_reservation.get(reservation_id, {})
        return own.get(node) or self._by_reservation.get(None, {}).get(node)

    def nodes(self, reservation_id: str) -> tuple[str, ...]:
        names = set(self._by_reservation.get(reservation_id, {}))
        names |= set(self._by_reservation.get(None, {}))
        return tuple(sorted(names))


TargetResolver = Callable[[ConnectionRef, str, bool], ProbeTarget]
"""``(reference, tenant, new_launch) -> ProbeTarget``, e.g. ``ConnectionService.target_for``."""


def _ref(resource: ResourceView | SimResource, reservation_id: str) -> ResourceRef:
    return ResourceRef.parse(
        {
            "id": resource.id,
            "kind": resource.kind,
            "name": resource.name,
            "reservation_id": reservation_id,
        }
    )


class IacComputeAdapter(ComputeAdapter):
    """Compute adapter backed by the IaC runner. See the module docstring."""

    REQUIRED_OPERATIONS = ComputeAdapter.REQUIRED_OPERATIONS

    def __init__(
        self,
        *,
        runner: IacRunner,
        bindings: BindingSource,
        manifest: CapabilityManifest,
        site: str,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        infrastructure: SimulatedInfrastructure | None = None,
        inventory: Callable[[str | None], tuple[ProviderResource, ...]] | None = None,
        targets: TargetResolver | None = None,
        receipts: ReceiptStore | None = None,
        os_customizer: Any | None = None,
    ) -> None:
        if infrastructure is None and inventory is None:
            raise CyberRangeError(
                "an IaC adapter needs the simulated infrastructure or an inventory view",
                code="iac_adapter_unconfigured",
            )
        super().__init__(
            manifest=manifest, site=site, clock=clock, ids=ids, audit=audit, receipts=receipts
        )
        self.runner = runner
        self.bindings = bindings
        self.infrastructure = infrastructure
        self._os_customizer = os_customizer
        self._inventory = inventory
        self._targets = targets

    # -- provider truth -------------------------------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        if self.infrastructure is None:
            assert self._inventory is not None
            return self._inventory(reservation_id)
        rows = []
        for row in self.infrastructure.inventory():
            owner = row.owner
            if reservation_id is not None and (owner is None or owner.instance != reservation_id):
                continue
            rows.append(self._provider_row(row))
        return tuple(rows)

    def _provider_row(self, row: SimResource) -> ProviderResource:
        owner = row.owner
        return ProviderResource.parse(
            {
                "id": row.id,
                "kind": row.kind,
                "name": row.name,
                "provider": PROVIDER,
                "site": self.site,
                "reservation_id": None if owner is None else owner.instance,
                "tenant": None if owner is None else owner.tenant,
                "idempotency_key": row.idempotency_key,
                "state": "present",
                "running": row.running,
                "attributes": dict(row.attributes),
            }
        )

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        healthy = self.infrastructure is None or self.infrastructure.healthy
        return (
            HealthCheckResult(
                name="engine", status=HealthStatus.HEALTHY if healthy else HealthStatus.UNHEALTHY
            ),
        )

    # -- running the engine -----------------------------------------------------------

    def _binding(self, call: Call, node: str) -> DefinitionBinding:
        binding = self.bindings.binding_for(call.reservation_id, node)
        if binding is None:
            raise AdapterRejectedError(
                f"node {node!r} has no definition binding; nothing is created without one",
                code="definition_binding_missing",
                details={"node": node},
            )
        return binding

    def _connection(self, call: Call, *, new_launch: bool) -> ProbeTarget | None:
        requirement = self.manifest.connection
        if requirement is None:
            return None
        ref = call.context.connections.get(requirement.connection_type)
        if ref is None or self._targets is None:
            return None
        return self._targets(ref, call.context.tenant, new_launch)

    def _request(self, call: Call, binding: DefinitionBinding, key: str) -> RunRequest:
        data: dict[str, Any] = {
            "tenant": call.context.tenant,
            "instance": call.reservation_id,
            "actor": call.context.actor,
            "correlation_id": call.context.correlation_id,
            "idempotency_key": key,
            "binding": binding,
            "request_hash": call.request.payload_hash(),
        }
        if call.request.timeout_seconds is not None:
            data["timeout_seconds"] = call.request.timeout_seconds
        return RunRequest.parse(data)

    def _run(
        self, call: Call, binding: DefinitionBinding, *, apply: bool, key: str | None = None
    ) -> IacReceipt:
        try:
            request = self._request(call, binding, key or call.key)
            target = self._connection(call, new_launch=apply)
            return (
                self.runner.apply(request, connection=target)
                if apply
                else self.runner.destroy(request, connection=target)
            )
        except IdempotencyConflictError as exc:
            raise AdapterRejectedError(
                "idempotency key reused with a different request",
                code=ErrorCode.IDEMPOTENCY_CONFLICT,
            ) from exc
        except IacCapacityError as exc:
            raise AdapterFailedError(exc.message, code="iac_capacity", retryable=True) from exc
        except (DefinitionRefusedError, EngineUnavailableError, IacConnectionError) as exc:
            raise AdapterRejectedError(exc.message, code=exc.code, details=exc.details) from exc

    def _record(self, call: Call, receipt: IacReceipt) -> None:
        for view in receipt.existing:
            call.record_created(_ref(view, call.reservation_id))
        for view in receipt.removed:
            call.record_released(_ref(view, call.reservation_id))

    def _raise_for(self, receipt: IacReceipt) -> None:
        error = receipt.error
        if error is None:
            return
        if receipt.status is IacStatus.TIMED_OUT:
            raise AdapterTimeoutError(
                "the IaC run exceeded its time-out and was cancelled and compensated"
                if receipt.compensation == "destroyed"
                else "the IaC run exceeded its time-out; what remains is listed",
                operator_action="retry with the same idempotency key, or clean up",
            )
        raise AdapterFailedError(
            error.message,
            code=error.code,
            retryable=error.retryable,
            operator_action="retry with the same idempotency key, or clean up",
        )

    def _apply(self, call: Call) -> None:
        binding = self._binding(call, call.target)
        receipt = self._run(call, binding, apply=True)
        self._record(call, receipt)
        self._raise_for(receipt)
        call.outputs["node"] = receipt.node
        call.outputs["engine"] = receipt.engine
        call.outputs.update({f"output_{k}": v for k, v in sorted(receipt.outputs.items())})

    def do_compute_vm_create(self, call: Call) -> None:
        self._apply(call)

    def do_compute_vm_clone(self, call: Call) -> None:
        self._apply(call)

    def do_compute_container_create(self, call: Call) -> None:
        self._apply(call)

    def do_compute_workload_delete(self, call: Call) -> None:
        node = call.resource.name if call.resource is not None else call.target
        if self.runner.states.get(StateKey(call.context.tenant, call.reservation_id, node)) is None:
            call.outputs["already_absent"] = True
            return
        binding = self._binding(call, node)
        receipt = self._run(call, binding, apply=False)
        self._record(call, receipt)
        self._raise_for(receipt)

    # -- cleanup and stop -------------------------------------------------------------

    def do_lifecycle_cleanup(self, call: Call) -> None:
        owned = self.provider_inventory(call.reservation_id)
        selected = call.param("resource_ids", None)
        if selected is not None:
            if not isinstance(selected, tuple) or not all(isinstance(i, str) for i in selected):
                raise AdapterRejectedError(
                    "resource_ids must be a list of resource IDs",
                    code=ErrorCode.INVALID_PARAMETERS,
                )
            by_id = {r.id: r for r in owned}
            for rid in sorted(selected):
                if rid not in by_id:
                    present = any(r.id == rid for r in self.provider_inventory())
                    raise AdapterRejectedError(
                        "cleanup may only name resources of this reservation held by this adapter",
                        code=ErrorCode.OUTSIDE_CONTEXT if present else ErrorCode.RESOURCE_NOT_FOUND,
                        details={"resource_id": rid},
                    )
        nodes = self._owned_nodes(call, selected)
        failures: list[AdapterFailedError | AdapterTimeoutError] = []
        for node in nodes:
            binding = self.bindings.binding_for(call.reservation_id, node)
            if binding is None:
                raise AdapterRejectedError(
                    f"node {node!r} holds resources but has no definition binding to destroy it",
                    code="definition_binding_missing",
                    details={"node": node},
                )
            key = derive_key("iac-cleanup", call.key, node)
            try:
                receipt = self._run(call, binding, apply=False, key=key)
                self._record(call, receipt)
                self._raise_for(receipt)
            except (AdapterFailedError, AdapterTimeoutError) as exc:
                failures.append(exc)
        if failures:
            raise failures[0]
        call.outputs["released"] = len(call.released)

    def _owned_nodes(self, call: Call, selected: tuple[str, ...] | None) -> list[str]:
        rows = [
            r
            for r in self.provider_inventory(call.reservation_id)
            if selected is None or r.id in selected
        ]
        names = set()
        for row in rows:
            owner = self.infrastructure.get(row.id) if self.infrastructure else None
            names.add(owner.owner.node if owner is not None and owner.owner else row.name)
        return sorted(names)

    def do_lifecycle_stop(self, call: Call) -> None:
        """Safe stop: everything running for the reservation stops; nothing is removed."""
        if self.infrastructure is not None:
            for res in self.provider_inventory(call.reservation_id):
                if res.running:
                    self.infrastructure.set_running(res.id, False)
                    call.record_affected(res)
        call.outputs["stopped"] = [r.id for r in call.affected]

    # -- operations on running machines (simulated infrastructure only) ----------------

    def _machine(self, call: Call) -> SimResource | None:
        infra = self.infrastructure
        if infra is None:
            raise AdapterRejectedError(
                "operations on running machines belong to the provider adapter",
                code=ErrorCode.UNSUPPORTED_OPERATION,
            )
        if call.resource is not None:
            found = infra.get(call.resource.id)
        else:
            rows = [
                r
                for r in infra.inventory(instance=call.reservation_id, node=call.target)
                if r.kind in ("vm", "container")
            ]
            found = rows[0] if rows else None
        return found

    def _power(self, call: Call, running: bool) -> None:
        infra = self.infrastructure
        machine = self._machine(call)
        if machine is None:
            if running:
                raise AdapterRejectedError(
                    f"no workload named {call.target!r} in this reservation",
                    code=ErrorCode.RESOURCE_NOT_FOUND,
                )
            call.outputs["already_absent"] = True
            return
        assert infra is not None
        updated = infra.set_running(machine.id, running)
        call.record_affected(_ref(updated, call.reservation_id))

    def do_compute_workload_power_on(self, call: Call) -> None:
        self._power(call, True)

    def do_compute_workload_power_off(self, call: Call) -> None:
        self._power(call, False)

    def do_compute_workload_configure(self, call: Call) -> None:
        machine = self._machine(call)
        if machine is None or self.infrastructure is None or machine.owner is None:
            raise AdapterRejectedError(
                f"no workload named {call.target!r} in this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        changes = {
            n: call.param(n)
            for n in ("cpu", "memory_mb", "disk_gb", "settings")
            if call.param(n, None) is not None
        }
        merged = {**machine.attributes, **changes}
        updated = self.infrastructure.update(machine.owner, machine.id, attributes=merged)
        call.record_affected(_ref(updated, call.reservation_id))

    def do_compute_workload_customize_os(self, call: Call) -> None:
        from cyberrange.domain import NodeDefinitionPin

        machine = self._machine(call)
        if machine is None or self.infrastructure is None or machine.owner is None:
            raise AdapterRejectedError(
                f"no workload named {call.target!r} in this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
            )
        mode = call.typed_param("mode", str)
        def_id = call.typed_param("definition_id", str)
        def_ver = call.typed_param("definition_version", str)
        def_digest = call.typed_param("definition_digest", str)
        os_family = str(call.param("os_family", "linux"))
        if self._os_customizer is not None:
            pin = NodeDefinitionPin(id=def_id, version=def_ver, digest=def_digest)
            try:
                report = self._os_customizer.run_for_vm(
                    pin=pin,
                    tenant=call.context.tenant,
                    reservation_id=call.reservation_id,
                    node_id=call.target or machine.name,
                    vm_name=machine.name,
                    actor=call.context.actor,
                )
            except CyberRangeError as exc:
                raise AdapterFailedError(str(exc), code=exc.code) from None
            if report.status != "succeeded":
                raise AdapterFailedError(
                    report.error_message or "in-OS customization failed",
                    code=report.error_code or "os_customization_failed",
                )
            summary = {
                "execution_id": report.execution_id,
                "mode": report.mode.value,
                "os_family": report.os_family.value,
                "status": report.status,
                "steps_executed": len(report.steps),
                "summary": report.summary,
            }
        else:
            summary = {
                "execution_id": f"iac_sim_{call.key[:16]}",
                "mode": mode,
                "os_family": os_family,
                "status": "succeeded",
                "steps_executed": 1,
                "summary": f"Simulated {mode} OS customization applied to {machine.name}.",
            }
        merged = {**machine.attributes, "os_customization": summary}
        updated = self.infrastructure.update(machine.owner, machine.id, attributes=merged)
        call.record_affected(_ref(updated, call.reservation_id))
        call.outputs.update(summary)
