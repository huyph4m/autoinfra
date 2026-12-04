"""Shared machinery of the mock adapters: fault hook, idempotent create, owned destroy."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, ClassVar

from cyberrange.adapters.backend import SimulatedBackend
from cyberrange.adapters.connection import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    ProbeResult,
    ProbeTarget,
)
from cyberrange.adapters.contract import Adapter, Call, Handler
from cyberrange.adapters.errors import (
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    ErrorCode,
)
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.mock.probe import simulated_probe
from cyberrange.adapters.mock.provider import FaultMode, ProviderCall
from cyberrange.adapters.model import HealthCheckResult, ProviderResource
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import AuditSink, Clock, IdFactory

_FAULT = "fault"
_FAULT_USED = "fault_used"


class MockAdapter(Adapter):
    """Base of the mock adapters. ``KINDS`` lists the resource kinds the adapter owns, in
    cleanup order (dependents first)."""

    KINDS: ClassVar[tuple[str, ...]] = ()

    def __init__(
        self,
        *,
        provider: SimulatedBackend,
        manifest: CapabilityManifest,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        receipts: ReceiptStore | None = None,
    ) -> None:
        super().__init__(
            manifest=manifest,
            site=provider.site,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts,
        )
        self.mock = provider

    # -- contract hooks -------------------------------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        return self.mock.inventory(reservation_id, kinds=self.KINDS)

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        return tuple(
            HealthCheckResult(name=check, status=self.mock.health_of(check))
            for check in self.manifest.runtime.health_checks
        )

    def probe(
        self,
        target: ProbeTarget | None = None,
        *,
        timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    ) -> ProbeResult:
        if target is not None and target.connection_type == "simulated":
            return simulated_probe(target, self.clock, timeout_seconds=timeout_seconds)
        return super().probe(target, timeout_seconds=timeout_seconds)

    def _invoke(self, call: Call, handler: Handler) -> None:
        fault = self.mock.faults.next_fault(call.spec.name, call.spec.effect, call.reservation_id)
        self.mock.record_call(
            ProviderCall(
                adapter=self.name,
                operation=call.spec.name,
                reservation_id=call.reservation_id,
                idempotency_key=call.key,
                fault=fault,
            )
        )
        if fault is FaultMode.FAIL:
            raise AdapterFailedError(
                "injected provider failure", code=ErrorCode.PROVIDER_ERROR, retryable=True
            )
        call.flags[_FAULT] = fault
        handler(call)
        if fault is FaultMode.TIMEOUT:
            raise AdapterTimeoutError(
                "injected provider timeout: the outcome was not reported",
                operator_action="read provider inventory for this reservation, then retry "
                "with the same idempotency key",
            )
        if fault is FaultMode.PARTIAL_CREATE and not call.flags.get(_FAULT_USED):
            raise _partial(None)
        if fault is FaultMode.FAIL_ON_CLEANUP and not call.flags.get(_FAULT_USED):
            raise _cleanup_failed(())

    # -- helpers for handlers -------------------------------------------------------

    def resolve(
        self, call: Call, kinds: Iterable[str], name: str | None = None
    ) -> ProviderResource:
        """A resource of the reservation by ``name`` (default: the request target), or the
        ownership-checked ``resource_id``. Never finds another reservation's resource."""
        wanted = tuple(kinds)
        if name is None and call.resource is not None:
            if call.resource.kind not in wanted:
                raise AdapterRejectedError(
                    "resource is not of a kind this operation acts on",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"resource_id": call.resource.id, "kind": call.resource.kind},
                )
            return call.resource
        lookup = name if name is not None else call.target
        found = self.mock.by_name(call.reservation_id, lookup, wanted)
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
            if call.resource.kind not in wanted:
                raise AdapterRejectedError(
                    "resource is not of a kind this operation acts on",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"resource_id": call.resource.id, "kind": call.resource.kind},
                )
            return call.resource
        return self.mock.by_name(call.reservation_id, call.target, wanted)

    def create(
        self,
        call: Call,
        *,
        kind: str,
        name: str | None = None,
        unique_among: Iterable[str] | None = None,
        parent_id: str | None = None,
        references: Iterable[str] = (),
        attributes: dict[str, Any] | None = None,
        running: bool = False,
    ) -> ProviderResource:
        """Idempotently create one resource tagged with the reservation and call key.

        A retry with the same key finds the resource (completing it if a fault left it
        ``partial``) instead of creating another one.
        """
        name = name if name is not None else call.target
        request_hash = call.request.payload_hash()
        existing = self.mock.by_key(call.reservation_id, call.key, (kind,))
        if existing is not None:
            if existing.attributes.get("request_hash") != request_hash:
                raise AdapterRejectedError(
                    "idempotency key reused with a different request",
                    code=ErrorCode.IDEMPOTENCY_CONFLICT,
                )
            if existing.state == "partial":
                existing = self.mock.replace(existing.evolve(state="present"))
            call.record_created(existing)
            return existing
        if self.mock.by_name(call.reservation_id, name, tuple(unique_among or (kind,))):
            raise AdapterRejectedError(
                f"{name!r} already exists in this reservation",
                code=ErrorCode.RESOURCE_CONFLICT,
                details={"name": name},
            )
        limit = self.manifest.tool.capacity.get(kind)
        if limit is not None:
            used = len(self.mock.inventory(kinds=(kind,), owned_only=True))
            if used >= limit:
                raise AdapterRejectedError(
                    f"site capacity for {kind} is exhausted",
                    code=ErrorCode.CAPACITY_EXCEEDED,
                    details={"kind": kind, "limit": limit},
                )
        attrs = dict(attributes or {})
        attrs["request_hash"] = request_hash
        if references:
            attrs["references"] = sorted(references)
        resource = self.mock.add(
            kind=kind,
            name=name,
            reservation_id=call.reservation_id,
            tenant=call.context.tenant,
            idempotency_key=call.key,
            state="partial",
            running=running,
            parent_id=parent_id,
            attributes=attrs,
        )
        call.record_created(resource)
        if call.flags.get(_FAULT) is FaultMode.PARTIAL_CREATE and not call.flags.get(_FAULT_USED):
            call.flags[_FAULT_USED] = True
            raise _partial(resource.id)
        return self.mock.replace(resource.evolve(state="present"))

    def update(self, call: Call, resource: ProviderResource, **changes: Any) -> ProviderResource:
        """Change a resource of the reservation and record it as affected."""
        if resource.reservation_id != call.reservation_id:
            raise AdapterRejectedError(
                "resource belongs to another reservation", code=ErrorCode.OUTSIDE_CONTEXT
            )
        attributes = changes.pop("attributes", None)
        if attributes is not None:
            merged = dict(resource.attributes)
            merged.update(attributes)
            changes["attributes"] = merged
        updated = self.mock.replace(resource.evolve(**changes))
        call.record_affected(updated)
        return updated

    def dependents(self, resource: ProviderResource) -> list[ProviderResource]:
        """Everything that must go before ``resource`` (children and referrers), deepest
        first, then ``resource`` itself."""
        order: list[ProviderResource] = []
        seen: set[str] = set()

        def visit(res: ProviderResource) -> None:
            if res.id in seen:
                return
            seen.add(res.id)
            deps = {r.id: r for r in (*self.mock.children(res.id), *self.mock.referencing(res.id))}
            for dep_id in sorted(deps):
                visit(deps[dep_id])
            order.append(res)

        visit(resource)
        return order

    def destroy(self, call: Call, resources: Iterable[ProviderResource]) -> None:
        """Remove resources and everything depending on them. Refuses (removing nothing)
        if any of them belongs to another reservation or to none."""
        order: list[ProviderResource] = []
        for res in resources:
            for item in self.dependents(res):
                if item not in order:
                    order.append(item)
        foreign = sorted(r.id for r in order if r.reservation_id != call.reservation_id)
        if foreign:
            raise AdapterRejectedError(
                "refusing to remove resources outside the reservation",
                code=ErrorCode.RESOURCE_IN_USE,
                details={"foreign_resources": foreign},
            )
        inject = call.flags.get(_FAULT) is FaultMode.FAIL_ON_CLEANUP and not call.flags.get(
            _FAULT_USED
        )
        fail_at = min(1, len(order) - 1)
        for index, res in enumerate(order):
            if inject and index == fail_at:
                call.flags[_FAULT_USED] = True
                raise _cleanup_failed(tuple(r.id for r in order[index:]))
            self.mock.remove(res.id)
            call.record_released(res)

    # -- universal handlers ----------------------------------------------------------

    def do_lifecycle_stop(self, call: Call) -> None:
        """Safe stop: everything running for the reservation stops; nothing is removed."""
        for res in self.provider_inventory(call.reservation_id):
            if res.running:
                self.update(call, res, running=False)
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
            for rid in sorted(selected):
                if rid not in owned_ids:
                    present = self.mock.find(rid)
                    code = (
                        ErrorCode.RESOURCE_NOT_FOUND
                        if present is None
                        else ErrorCode.OUTSIDE_CONTEXT
                    )
                    raise AdapterRejectedError(
                        "cleanup may only name resources of this reservation held by this adapter",
                        code=code,
                        details={"resource_id": rid},
                    )
            owned = tuple(r for r in owned if r.id in set(selected))
        rank = {kind: i for i, kind in enumerate(self.KINDS)}
        ordered = sorted(owned, key=lambda r: (rank[r.kind], r.id))
        self.destroy(call, ordered)
        call.outputs["released"] = len(call.released)


def _partial(resource_id: str | None) -> AdapterFailedError:
    return AdapterFailedError(
        "injected partial create: the resource exists but is incomplete",
        code=ErrorCode.PARTIAL_CREATE,
        retryable=True,
        details={"resource_id": resource_id},
        operator_action="retry with the same idempotency key to complete it, or clean up",
    )


def _cleanup_failed(remaining: tuple[str, ...]) -> AdapterFailedError:
    return AdapterFailedError(
        "injected failure during cleanup",
        code=ErrorCode.CLEANUP_FAILED,
        retryable=True,
        details={"remaining": list(remaining)},
        operator_action="retry cleanup with the same idempotency key; if it keeps failing, "
        "remove the listed resources by hand",
    )
