"""Shared machinery of the ESXi adapters: ownership guard, idempotent create, teardown.

Both ESXi adapters derive from :class:`EsxiAdapter`. It gives them provider-truth
inventory and health from the :class:`VSphereClient`, the fault hook the fake client
drives (identical modes to the T06 mock), an idempotent create that finds its own
half-finished work by idempotency key, a destroy that proves ownership before every
removal and lists partial results truthfully, and the universal safe-stop and cleanup
handlers. Nothing here ever touches the distributed switch or an object outside the call's
reservation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

from cyberrange.adapters import (
    Adapter,
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    Call,
    CapabilityManifest,
    ErrorCode,
    HealthCheckResult,
    HealthStatus,
    ProviderResource,
    ReceiptStore,
)
from cyberrange.adapters.contract import Handler
from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import AuditSink, Clock, IdFactory
from cyberrange.providers.esxi.client import VSphereClient
from cyberrange.providers.esxi.iac import IacRealiser
from cyberrange.providers.esxi.verify import (
    NetworkPolicy,
    verify_inventory,
)

if TYPE_CHECKING:
    from cyberrange.compiler import DefinitionBinding

_FAULT = "fault"
_FAULT_USED = "fault_used"


class EsxiAdapter(Adapter):
    """Base of the ESXi adapters. ``KINDS`` lists the provider resource kinds this adapter
    owns, in cleanup order (dependents first)."""

    KINDS: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        *,
        client: VSphereClient,
        manifest: CapabilityManifest,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        receipts: ReceiptStore | None = None,
        iac: IacRealiser | None = None,
        network_policy: NetworkPolicy | None = None,
    ) -> None:
        super().__init__(
            manifest=manifest,
            site=client.site,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts,
        )
        self.client = client
        self.iac = iac
        self._network_policy = network_policy

    # -- the IaC path (T57) -----------------------------------------------------------

    def bind_iac(self, iac: IacRealiser, network_policy: NetworkPolicy | None = None) -> None:
        """Hand definition-backed nodes to an IaC engine (composition time, once)."""
        if self.iac is not None:
            raise RuntimeError("an IaC realiser is already bound to this adapter")
        self.iac = iac
        if network_policy is not None:
            self._network_policy = network_policy

    def iac_binding(self, call: Call, node: str) -> DefinitionBinding | None:
        """The definition binding the plan gives ``node``, or ``None`` (not engine-realised;
        also ``None`` when no engine is configured at this site)."""
        return None if self.iac is None else self.iac.binding_for(call, node)

    def policy_for(self, call: Call) -> NetworkPolicy:
        base = self._network_policy or NetworkPolicy(
            vlans=self.client.config.distributed_switch.range_vlans
        )
        return replace(base, tenant=call.context.tenant)

    def verify_reservation(
        self, call: Call, expected_planes: dict[str, str] | None = None
    ) -> list[Any]:
        """Network findings for what exists now for the call's reservation (read back)."""
        return verify_inventory(
            reservation=call.reservation_id,
            inventory=self.client.inventory(),
            policy=self.policy_for(call),
            expected_planes=expected_planes,
        )

    def require_verified(self, call: Call, expected_planes: dict[str, str] | None = None) -> None:
        findings = self.verify_reservation(call, expected_planes)
        if findings:
            raise AdapterFailedError(
                "what the engine created breaks a network rule: "
                + ", ".join(sorted({f.code for f in findings})),
                code="network_verification_failed",
                retryable=False,
                details={"findings": [f.to_detail() for f in findings][:20]},
                operator_action="tear the reservation down; the listed objects were created by "
                "the engine and break a plane or egress rule",
            )

    def readback(
        self, call: Call, node: str, kinds: Iterable[str], *, name: str | None = None
    ) -> ProviderResource:
        """The tagged object the engine created for ``node``, read back from vCenter: it must
        exist, carry this reservation's tag and be annotated for it. Anything else means the
        engine did not do what its receipt says and is a failure (never a silent pass)."""
        wanted = tuple(kinds)
        lookup = name if name is not None else node
        for row in self.client.inventory(call.reservation_id):
            if row.kind in wanted and row.name == lookup:
                self._prove_ownership(row, call)
                return row
        raise AdapterFailedError(
            f"read-back found no tagged {'/'.join(wanted)} named {lookup!r} after the engine run",
            code="readback_failed",
            retryable=False,
            details={"node": node},
            operator_action="the engine reported success but vCenter shows no tagged object for "
            "this reservation; do not trust the receipt, reconcile the reservation",
        )

    # -- contract hooks -------------------------------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        return tuple(r for r in self.client.inventory(reservation_id) if r.kind in self.KINDS)

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        status = HealthStatus.HEALTHY if self._client_healthy() else HealthStatus.UNHEALTHY
        return tuple(
            HealthCheckResult(name=check, status=status)
            for check in self.manifest.runtime.health_checks
        )

    def _client_healthy(self) -> bool:
        healthy = getattr(self.client, "healthy", True)
        return bool(healthy)

    def _invoke(self, call: Call, handler: Handler) -> None:
        """Run a handler, applying any injected provider fault (fake client only), exactly
        as the T06 mock does: fail before acting, time out after acting, leave a partial
        create, or fail partway through a teardown."""
        fault = self._next_fault(call)
        if fault is FaultMode.FAIL:
            raise AdapterFailedError(
                "vCenter task failed", code=ErrorCode.PROVIDER_ERROR, retryable=True
            )
        call.flags[_FAULT] = fault
        handler(call)
        if fault is FaultMode.TIMEOUT:
            raise AdapterTimeoutError(
                "vCenter did not report task completion in time: read provider inventory "
                "for this reservation, then retry with the same idempotency key",
                operator_action="reconcile this reservation's provider inventory, then retry "
                "with the same idempotency key",
            )
        if fault is FaultMode.PARTIAL_CREATE and not call.flags.get(_FAULT_USED):
            raise _partial(None)
        if fault is FaultMode.FAIL_ON_CLEANUP and not call.flags.get(_FAULT_USED):
            raise _cleanup_failed(())

    def _next_fault(self, call: Call) -> FaultMode | None:
        faults = getattr(self.client, "faults", None)
        if faults is None:
            return None
        return faults.next_fault(call.spec.name, call.spec.effect, call.reservation_id)

    # -- lookups --------------------------------------------------------------------

    def _by_key(self, call: Call, key: str, kinds: Iterable[str]) -> ProviderResource | None:
        wanted = set(kinds)
        for resource in self.client.inventory(call.reservation_id):
            if resource.kind in wanted and resource.idempotency_key == key:
                return resource
        return None

    def _by_name(self, call: Call, name: str, kinds: Iterable[str]) -> ProviderResource | None:
        wanted = set(kinds)
        for resource in self.client.inventory(call.reservation_id):
            if resource.kind in wanted and resource.name == name:
                return resource
        return None

    def resolve(
        self, call: Call, kinds: Iterable[str], name: str | None = None
    ) -> ProviderResource:
        """An owned resource by name (default: the request target), or the ownership-checked
        ``resource_id``. Never reaches another reservation's object."""
        wanted = tuple(kinds)
        if name is None and call.resource is not None:
            self._require_kind(call.resource, wanted)
            return call.resource
        lookup = name if name is not None else call.target
        found = self._by_name(call, lookup, wanted)
        if found is None:
            raise AdapterRejectedError(
                f"no {'/'.join(wanted)} named {lookup!r} in this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"name": lookup},
            )
        return found

    def find(self, call: Call, kinds: Iterable[str]) -> ProviderResource | None:
        """Like :meth:`resolve` but ``None`` when a name matches nothing. A ``resource_id``
        of a kind this operation does not act on is rejected, never acted on."""
        wanted = tuple(kinds)
        if call.resource is not None:
            self._require_kind(call.resource, wanted)
            return call.resource
        return self._by_name(call, call.target, wanted)

    @staticmethod
    def _require_kind(resource: ProviderResource, wanted: tuple[str, ...]) -> None:
        if resource.kind not in wanted:
            raise AdapterRejectedError(
                "resource is not of a kind this operation acts on",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"resource_id": resource.id, "kind": resource.kind},
            )

    # -- idempotent create ----------------------------------------------------------

    def create(
        self,
        call: Call,
        *,
        kind: str,
        name: str,
        make: Callable[[], ProviderResource],
        unique_among: Iterable[str] | None = None,
        shared: bool = False,
    ) -> ProviderResource:
        """Idempotently create one tagged object. A retry with the same key finds the
        object (completing it if a fault left it ``partial``) instead of cloning again.

        ``shared`` objects (the reservation's folder and resource pool) are created once
        per reservation: a later call that needs one finds the existing object by name and
        records it, so every call that depends on it reports it for reconciliation.
        """
        request_hash = call.request.payload_hash()
        existing = self._by_key(call, call.key, (kind,))
        if existing is not None:
            if existing.attributes.get("request_hash") != request_hash:
                raise AdapterRejectedError(
                    "idempotency key reused with a different request",
                    code=ErrorCode.IDEMPOTENCY_CONFLICT,
                )
            if existing.state == "partial":
                existing = self.client.set_state(existing.id, "present")
            call.record_created(existing)
            return existing
        by_name = self._by_name(call, name, tuple(unique_among or (kind,)))
        if by_name is not None:
            if shared:
                call.record_created(by_name)
                return by_name
            raise AdapterRejectedError(
                f"{name!r} already exists in this reservation",
                code=ErrorCode.RESOURCE_CONFLICT,
                details={"name": name},
            )
        resource = make()
        call.record_created(resource)
        if call.flags.get(_FAULT) is FaultMode.PARTIAL_CREATE and not call.flags.get(_FAULT_USED):
            call.flags[_FAULT_USED] = True
            resource = self.client.set_state(resource.id, "partial")
            raise _partial(resource.id)
        return resource

    def update(
        self, call: Call, resource: ProviderResource, apply: Callable[[], ProviderResource]
    ) -> ProviderResource:
        """Change an owned object and record it as affected."""
        self._prove_ownership(resource, call)
        updated = apply()
        call.record_affected(updated)
        return updated

    # -- ownership guard ------------------------------------------------------------

    def _prove_ownership(self, resource: ProviderResource, call: Call) -> None:
        """Fail closed unless ``resource`` demonstrably belongs to the call's reservation:
        the right reservation tag, and the kind-specific proof (a VM in the reservation's
        folder carrying its annotation; a port group / mirror session with the
        reservation's name prefix and annotation)."""
        reservation = call.reservation_id
        if resource.reservation_id != reservation:
            raise AdapterRejectedError(
                "object does not belong to this reservation",
                code=ErrorCode.OUTSIDE_CONTEXT,
                details={"resource_id": resource.id},
            )
        annotation = resource.attributes.get("annotation")
        if resource.kind in {"vm", "portgroup", "mirror_session"} and annotation != reservation:
            raise AdapterRejectedError(
                "object is not annotated for this reservation",
                code=ErrorCode.OUTSIDE_CONTEXT,
                details={"resource_id": resource.id},
            )
        if resource.kind in {"portgroup", "mirror_session"} and not resource.name.startswith(
            f"cr-{reservation}-"
        ):
            raise AdapterRejectedError(
                "object does not carry this reservation's name prefix",
                code=ErrorCode.OUTSIDE_CONTEXT,
                details={"resource_id": resource.id, "name": resource.name},
            )

    # -- teardown -------------------------------------------------------------------

    def _dependents(self, resource: ProviderResource) -> list[ProviderResource]:
        """``resource`` and everything that must go before it (children and referrers),
        deepest first, then ``resource`` itself."""
        index = {r.id: r for r in self.client.inventory()}
        order: list[ProviderResource] = []
        seen: set[str] = set()

        def visit(res: ProviderResource) -> None:
            if res.id in seen:
                return
            seen.add(res.id)
            deps = {
                r.id: r
                for r in index.values()
                if r.parent_id == res.id or res.id in r.attributes.get("references", ())
            }
            for dep_id in sorted(deps):
                visit(deps[dep_id])
            order.append(res)

        visit(resource)
        return order

    def footprint(self, rows: Iterable[ProviderResource]) -> list[ProviderResource]:
        """The given objects and everything attached to them (what a destroy of them removes)."""
        found: list[ProviderResource] = []
        for row in rows:
            for item in self._dependents(row):
                if item not in found:
                    found.append(item)
        return found

    def record_gone(self, call: Call, footprint: Iterable[ProviderResource]) -> None:
        """Record as released every object of ``footprint`` that vCenter no longer shows, so the
        receipt (and the reconciliation that reads it) says what the engine removed."""
        present = {r.id for r in self.client.inventory()}
        for item in footprint:
            if item.id not in present:
                call.record_released(item)

    def _foreign_connections(self, resource: ProviderResource, call: Call) -> list[str]:
        """IDs of objects attached to a port group that belong to another reservation: a
        port group with any of these must not be removed (amendment A1)."""
        if resource.kind != "portgroup":
            return []
        return sorted(
            r.id
            for r in self.client.inventory()
            if resource.id in r.attributes.get("references", ())
            and r.reservation_id != call.reservation_id
        )

    def destroy(self, call: Call, resources: Iterable[ProviderResource]) -> None:
        """Remove objects and everything depending on them. Refuses, removing nothing, if
        any is outside the reservation or if a port group still has an attachment from
        another reservation."""
        order: list[ProviderResource] = []
        for res in resources:
            for item in self._dependents(res):
                if item not in order:
                    order.append(item)
        for item in order:
            self._prove_ownership(item, call)
            foreign = self._foreign_connections(item, call)
            if foreign:
                raise AdapterRejectedError(
                    "refusing to remove a port group still attached to another reservation",
                    code=ErrorCode.RESOURCE_IN_USE,
                    details={"resource_id": item.id, "foreign_attachments": foreign},
                )
        inject = call.flags.get(_FAULT) is FaultMode.FAIL_ON_CLEANUP and not call.flags.get(
            _FAULT_USED
        )
        fail_at = min(1, len(order) - 1)
        for position, res in enumerate(order):
            if inject and position == fail_at:
                call.flags[_FAULT_USED] = True
                raise _cleanup_failed(tuple(r.id for r in order[position:]))
            self.client.destroy(res)
            call.record_released(res)

    # -- universal handlers ---------------------------------------------------------

    def do_lifecycle_stop(self, call: Call) -> None:
        """Safe stop: power every running VM of the reservation off; remove nothing."""
        for res in self.provider_inventory(call.reservation_id):
            if res.running:
                self.update(
                    call,
                    res,
                    lambda res=res: self.client.set_power(res.id, running=False, power="off"),
                )
        call.outputs["stopped"] = [r.id for r in call.affected]

    def do_lifecycle_cleanup(self, call: Call) -> None:
        owned = self.provider_inventory(call.reservation_id)
        selected = call.param("resource_ids", None)
        if selected is not None:
            if not isinstance(selected, tuple) or not all(isinstance(i, str) for i in selected):
                raise AdapterRejectedError(
                    "resource_ids must be a list of resource IDs",
                    code=ErrorCode.INVALID_PARAMETERS,
                )
            owned_ids = {r.id for r in owned}
            for moid in sorted(selected):
                if moid not in owned_ids:
                    present = self.client.inventory()
                    known = any(r.id == moid for r in present)
                    raise AdapterRejectedError(
                        "cleanup may only name objects of this reservation held by this adapter",
                        code=ErrorCode.OUTSIDE_CONTEXT if known else ErrorCode.RESOURCE_NOT_FOUND,
                        details={"resource_id": moid},
                    )
            owned = tuple(r for r in owned if r.id in set(selected))
        rank = {kind: i for i, kind in enumerate(self.KINDS)}
        ordered = sorted(owned, key=lambda r: (rank[r.kind], r.id))
        self.destroy(call, ordered)
        call.outputs["released"] = len(call.released)


def _partial(resource_id: str | None) -> AdapterFailedError:
    return AdapterFailedError(
        "the clone finished but the NIC attach did not: the VM exists but is incomplete",
        code=ErrorCode.PARTIAL_CREATE,
        retryable=True,
        details={"resource_id": resource_id},
        operator_action="retry with the same idempotency key to complete it, or clean up",
    )


def _cleanup_failed(remaining: tuple[str, ...]) -> AdapterFailedError:
    return AdapterFailedError(
        "a vCenter task failed partway through teardown",
        code=ErrorCode.CLEANUP_FAILED,
        retryable=True,
        details={"remaining": list(remaining)},
        operator_action="retry cleanup with a fresh idempotency key; if it keeps failing, "
        "remove the listed objects by hand",
    )
