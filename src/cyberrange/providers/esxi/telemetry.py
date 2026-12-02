"""ESXi telemetry adapter: simulated collection on collector VMs the compute adapter cloned.

On vCenter the evidence collector is an ordinary VM, cloned by :mod:`.compute` from the
approved ``evidence-collector`` template. This adapter implements the T06 telemetry family
(``telemetry.collector.attach/detach``, ``source.configure/remove``,
``collection.start/pause/stop``, ``artifacts.export``) on top of those VMs. It is
*simulated* by design (plan §4.4, CLAUDE.md): it never contacts a collector, never enters
a guest, holds no credential and no raw collector configuration text. What it records is
provider-neutral: a ``collector`` row per attached VM and a ``telemetry_source`` row per
configured source, in a :class:`CollectionStore`, plus deterministic artifact references
(name, kind, hash, size, opaque locator) for the evidence service.

Ownership is proven against the vSphere inventory exactly as the T19 base adapter does
before a destructive call: a collector VM must carry this reservation's tag *and*
annotation (``EsxiAdapter._prove_ownership``) and must have been cloned from the collector
template. A VM of another reservation, an unowned VM, a VM without the reservation
annotation, or a VM cloned from any other template is refused with nothing changed. The
adapter never writes to vSphere: it reads the inventory, so it cannot create, modify or
destroy any VM, port group or switch.

Evidence is never erased by this adapter (CLAUDE.md invariant 5): ``collector.detach``,
``source.remove`` and ``lifecycle.cleanup`` list every artifact reference in their receipt
before the corresponding rows are removed, and a safe stop only pauses collection.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from cyberrange.adapters import (
    AdapterFailedError,
    AdapterRejectedError,
    ArtifactRef,
    Call,
    CapabilityManifest,
    ErrorCode,
    ProviderResource,
    ReceiptStore,
    TelemetryAdapter,
    WorkloadContext,
)
from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import AuditSink, Clock, IdFactory, canonical_hash
from cyberrange.providers.esxi.base import _FAULT, _FAULT_USED, EsxiAdapter
from cyberrange.providers.esxi.client import PROVIDER, VSphereClient
from cyberrange.providers.esxi.manifests import COLLECTOR_TEMPLATE, NOT_A_COLLECTOR, SOURCE_KINDS

COLLECTOR = "collector"
SOURCE = "telemetry_source"

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,99}$")
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
_MAX_ENTRIES = 16


class CollectionStore(Protocol):
    """Where simulated collection state lives: ``collector`` and ``telemetry_source`` rows.

    Rows are :class:`ProviderResource` values so they appear in provider-neutral inventory
    and reconcile like any other resource. The store is not durable (the plan does not
    require durable collection state for the simulated MVP backend); a real collector
    integration would replace it.
    """

    def rows(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        """Every row, sorted by ID; optionally only one reservation's."""
        ...

    def get(self, row_id: str) -> ProviderResource | None: ...

    def put(self, row: ProviderResource) -> None: ...

    def remove(self, row_id: str) -> None: ...


class InMemoryCollectionStore:
    def __init__(self) -> None:
        self._rows: dict[str, ProviderResource] = {}

    def rows(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        return tuple(
            r
            for _, r in sorted(self._rows.items())
            if reservation_id is None or r.reservation_id == reservation_id
        )

    def get(self, row_id: str) -> ProviderResource | None:
        return self._rows.get(row_id)

    def put(self, row: ProviderResource) -> None:
        self._rows[row.id] = row

    def remove(self, row_id: str) -> None:
        self._rows.pop(row_id, None)


def is_collector_template(template: object) -> bool:
    """True for the approved collector template name, bare or as ``name:version``."""
    if not isinstance(template, str):
        return False
    if template == COLLECTOR_TEMPLATE:
        return True
    prefix = f"{COLLECTOR_TEMPLATE}:"
    version = template[len(prefix) :] if template.startswith(prefix) else ""
    return bool(version) and _VERSION.fullmatch(version) is not None


def _metadata(call: Call, name: str) -> dict[str, Any] | None:
    """A small structured map (``filter`` / ``correlation``): identifier keys, and values
    that are booleans, integers or single tokens. Free text (anything with whitespace or
    punctuation a collector configuration line would need) is refused, so no raw collector
    configuration can be recorded."""
    value = call.param(name, None)
    if value is None:
        return None
    if not isinstance(value, Mapping) or len(value) > _MAX_ENTRIES:
        raise AdapterRejectedError(
            f"{name} must be a small map of identifiers to simple values",
            code=ErrorCode.INVALID_PARAMETERS,
            details={"parameter": name},
        )
    out: dict[str, Any] = {}
    for key in sorted(value):
        item = value[key]
        ok_value = isinstance(item, bool) or (
            isinstance(item, int) or (isinstance(item, str) and bool(_TOKEN.fullmatch(item)))
        )
        if not isinstance(key, str) or not _KEY.fullmatch(key) or not ok_value:
            raise AdapterRejectedError(
                f"{name} may hold only identifier keys with boolean, integer or token values",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"parameter": name},
            )
        out[key] = item
    return out


class EsxiTelemetryAdapter(EsxiAdapter, TelemetryAdapter):
    """Telemetry family on vCenter sites. ``KINDS`` is cleanup order: sources before the
    collector they belong to."""

    KINDS = (SOURCE, COLLECTOR)

    def __init__(
        self,
        *,
        client: VSphereClient,
        manifest: CapabilityManifest,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        receipts: ReceiptStore | None = None,
        store: CollectionStore | None = None,
    ) -> None:
        super().__init__(
            client=client,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts,
        )
        self.store: CollectionStore = store if store is not None else InMemoryCollectionStore()

    # -- contract hooks -------------------------------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        return tuple(r for r in self.store.rows(reservation_id) if r.kind in self.KINDS)

    def artifacts(self, context: WorkloadContext) -> tuple[ArtifactRef, ...]:
        out: list[ArtifactRef] = []
        for row in self.provider_inventory(context.reservation_id):
            if row.kind == COLLECTOR:
                out.extend(self._artifacts_of(row))
        return tuple(out)

    # -- vSphere ownership proof (read-only) ----------------------------------------

    def _vm_named(self, call: Call, name: str) -> ProviderResource:
        """The reservation's collector VM called ``name``, proven owned and a collector.

        A VM that exists but belongs to another reservation or to none is refused as
        ``outside_context``; the lookup never returns it."""
        own = next(
            (
                r
                for r in self.client.inventory(call.reservation_id)
                if r.kind == "vm" and r.name == name
            ),
            None,
        )
        if own is None:
            elsewhere = any(r.kind == "vm" and r.name == name for r in self.client.inventory())
            raise AdapterRejectedError(
                f"no VM named {name!r} owned by this reservation",
                code=ErrorCode.OUTSIDE_CONTEXT if elsewhere else ErrorCode.RESOURCE_NOT_FOUND,
                details={"name": name},
            )
        return self._prove_collector_vm(own, call)

    def _prove_collector_vm(self, vm: ProviderResource, call: Call) -> ProviderResource:
        self._prove_ownership(vm, call)
        if vm.state != "present":
            raise AdapterRejectedError(
                "collector VM is not completely provisioned",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": vm.id, "state": vm.state},
            )
        if not is_collector_template(vm.attributes.get("template")):
            raise AdapterRejectedError(
                "VM was not cloned from the approved collector template",
                code=NOT_A_COLLECTOR,
                details={"resource_id": vm.id},
            )
        return vm

    def _attached_vm(self, call: Call, collector: ProviderResource) -> ProviderResource | None:
        """The VM a collector row is bound to, re-proven against the live inventory, or
        ``None`` if it is gone. A VM that exists but is no longer provably ours refuses."""
        vm_id = collector.attributes.get("vm")
        found = next((r for r in self.client.inventory() if r.id == vm_id), None)
        if found is None:
            return None
        return self._prove_collector_vm(found, call)

    def _required_vm(self, call: Call, collector: ProviderResource) -> ProviderResource:
        vm = self._attached_vm(call, collector)
        if vm is None:
            raise AdapterRejectedError(
                "the collector's VM no longer exists in the vSphere inventory",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"collector": collector.name},
            )
        return vm

    def _owned_vm_or_segment(self, call: Call, kind: str, name: str, what: str) -> ProviderResource:
        wanted = name if kind == "vm" else f"cr-{call.reservation_id}-{name}"
        found = next(
            (
                r
                for r in self.client.inventory(call.reservation_id)
                if r.kind == kind and r.name == wanted
            ),
            None,
        )
        if found is None:
            raise AdapterRejectedError(
                f"{what} {name!r} is not part of this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"name": name},
            )
        self._prove_ownership(found, call)
        return found

    # -- row access -----------------------------------------------------------------

    def _row(self, call: Call, kind: str, name: str | None = None) -> ProviderResource:
        found = self._find_row(call, kind, name)
        if found is None:
            raise AdapterRejectedError(
                f"no {kind} named {name if name is not None else call.target!r} "
                "in this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"name": name if name is not None else call.target},
            )
        return found

    def _find_row(self, call: Call, kind: str, name: str | None = None) -> ProviderResource | None:
        if name is None and call.resource is not None:
            if call.resource.kind != kind:
                raise AdapterRejectedError(
                    "resource is not of a kind this operation acts on",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"resource_id": call.resource.id, "kind": call.resource.kind},
                )
            row = self.store.get(call.resource.id)
            if row is None or row.reservation_id != call.reservation_id:
                raise AdapterRejectedError(
                    "no such resource in this reservation",
                    code=ErrorCode.RESOURCE_NOT_FOUND,
                    details={"resource_id": call.resource.id},
                )
            return row
        lookup = name if name is not None else call.target
        return next(
            (
                r
                for r in self.store.rows(call.reservation_id)
                if r.kind == kind and r.name == lookup
            ),
            None,
        )

    def _ready(self, row: ProviderResource) -> ProviderResource:
        if row.state != "present":
            raise AdapterRejectedError(
                "collector is not completely attached",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": row.id, "state": row.state},
            )
        return row

    def _replayed(self, call: Call, kind: str) -> ProviderResource | None:
        """The row an earlier call with this key created (completing it if a fault left it
        ``partial``), so a retry never creates a second one."""
        existing = next(
            (
                r
                for r in self.store.rows(call.reservation_id)
                if r.kind == kind and r.idempotency_key == call.key
            ),
            None,
        )
        if existing is None:
            return None
        if existing.attributes.get("request_hash") != call.request.payload_hash():
            raise AdapterRejectedError(
                "idempotency key reused with a different request",
                code=ErrorCode.IDEMPOTENCY_CONFLICT,
            )
        if existing.state == "partial":
            existing = existing.evolve(state="present")
            self.store.put(existing)
        call.record_created(existing)
        return existing

    def _new_row(
        self,
        call: Call,
        *,
        kind: str,
        name: str,
        row_id: str,
        parent_id: str,
        attributes: Mapping[str, Any],
    ) -> ProviderResource:
        clash = self.store.get(row_id) is not None or any(
            r.kind == kind and r.name == name for r in self.store.rows(call.reservation_id)
        )
        if clash:
            raise AdapterRejectedError(
                f"{name!r} already exists in this reservation",
                code=ErrorCode.RESOURCE_CONFLICT,
                details={"name": name},
            )
        limit = self.manifest.tool.capacity.get(kind)
        if limit is not None and sum(1 for r in self.store.rows() if r.kind == kind) >= limit:
            raise AdapterRejectedError(
                f"site capacity for {kind} is exhausted",
                code=ErrorCode.CAPACITY_EXCEEDED,
                details={"kind": kind, "limit": limit},
            )
        row = ProviderResource.parse(
            {
                "id": row_id,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self.client.site,
                "reservation_id": call.reservation_id,
                "tenant": call.context.tenant,
                "idempotency_key": call.key,
                "state": "present",
                "running": False,
                "parent_id": parent_id,
                "attributes": {**attributes, "request_hash": call.request.payload_hash()},
            }
        )
        self.store.put(row)
        call.record_created(row)
        if call.flags.get(_FAULT) is FaultMode.PARTIAL_CREATE and not call.flags.get(_FAULT_USED):
            call.flags[_FAULT_USED] = True
            row = row.evolve(state="partial")
            self.store.put(row)
            raise AdapterFailedError(
                "the collection row was recorded but is incomplete",
                code=ErrorCode.PARTIAL_CREATE,
                retryable=True,
                details={"resource_id": row.id},
                operator_action="retry with the same idempotency key to complete it, or clean up",
            )
        return row

    def _set(
        self,
        call: Call,
        row: ProviderResource,
        *,
        running: bool | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> ProviderResource:
        self._prove_ownership(row, call)
        changes: dict[str, Any] = {}
        if running is not None:
            changes["running"] = running
        if attributes:
            changes["attributes"] = {**row.attributes, **attributes}
        updated = row.evolve(**changes)
        self.store.put(updated)
        call.record_affected(updated)
        return updated

    # -- artifacts ------------------------------------------------------------------

    def _artifacts_of(self, collector: ProviderResource) -> list[ArtifactRef]:
        sessions = int(collector.attributes.get("sessions", 0))
        sources = sorted(
            (
                r
                for r in self.store.rows(collector.reservation_id)
                if r.kind == SOURCE and r.parent_id == collector.id
            ),
            key=lambda r: r.name,
        )
        out = []
        for source in sources:
            kind = str(source.attributes["source_kind"])
            record = {
                "collector": collector.id,
                "source": source.id,
                "kind": kind,
                "sessions": sessions,
            }
            out.append(
                ArtifactRef(
                    name=f"{collector.name}.{source.name}",
                    kind=kind,
                    content_hash=canonical_hash(record),
                    size_bytes=1024 * sessions,
                    locator=f"sim://esxi/{self.client.site}/{collector.reservation_id}/"
                    f"{collector.name}/{source.name}",
                    source=collector.name,
                )
            )
        return out

    # -- handlers -------------------------------------------------------------------

    def do_telemetry_collector_attach(self, call: Call) -> None:
        if call.resource is not None:
            raise AdapterRejectedError(
                "attach names the collector VM by target, not by resource_id",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        existing = self._replayed(call, COLLECTOR)
        if existing is not None:
            call.outputs["vm"] = existing.attributes.get("vm")
            return
        vm = self._vm_named(call, call.target)
        self._new_row(
            call,
            kind=COLLECTOR,
            name=vm.name,
            row_id=f"collector-{vm.id}",
            parent_id=vm.id,
            attributes={
                "vm": vm.id,
                "template": vm.attributes["template"],
                "collection": "idle",
                "sessions": 0,
                "start_calls": (),
            },
        )
        call.outputs["vm"] = vm.id

    def do_telemetry_source_configure(self, call: Call) -> None:
        existing = self._replayed(call, SOURCE)
        if existing is not None:
            return
        collector = self._ready(self._row(call, COLLECTOR, name=call.typed_param("collector", str)))
        self._required_vm(call, collector)
        kind = call.typed_param("kind", str)
        if kind not in SOURCE_KINDS:
            raise AdapterRejectedError(
                f"source kind must be one of {', '.join(SOURCE_KINDS)}",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        node = call.param("node", None)
        segment = call.param("segment", None)
        if node is None and segment is None:
            raise AdapterRejectedError(
                "a telemetry source needs a node or a segment to collect from",
                code=ErrorCode.INVALID_PARAMETERS,
            )
        attrs: dict[str, Any] = {
            "collector": collector.id,
            "source_kind": kind,
            "references": (collector.id,),
        }
        for label, vsphere_kind, what, value in (
            ("node", "vm", "node", node),
            ("segment", "portgroup", "segment", segment),
        ):
            if value is None:
                continue
            if not isinstance(value, str):
                raise AdapterRejectedError(
                    f"{label} must be a name", code=ErrorCode.INVALID_PARAMETERS
                )
            found = self._owned_vm_or_segment(call, vsphere_kind, value, what)
            attrs[label] = value
            attrs[f"{label}_id"] = found.id
        for label in ("filter", "correlation"):
            value = _metadata(call, label)
            if value is not None:
                attrs[label] = value
        name = call.target
        self._new_row(
            call,
            kind=SOURCE,
            name=name,
            row_id=f"tsource-{collector.attributes['vm']}-{name}",
            parent_id=collector.id,
            attributes=attrs,
        )

    def _collector(self, call: Call) -> ProviderResource:
        return self._ready(self._row(call, COLLECTOR))

    def do_telemetry_collection_start(self, call: Call) -> None:
        collector = self._collector(call)
        self._required_vm(call, collector)
        calls = tuple(collector.attributes.get("start_calls", ()))
        if call.key in calls:
            # A retry of a start that already happened (e.g. after a lost answer).
            call.record_affected(collector)
            return
        sessions = int(collector.attributes.get("sessions", 0))
        self._set(
            call,
            collector,
            running=True,
            attributes={
                "collection": "running",
                "sessions": sessions if collector.running else sessions + 1,
                "start_calls": (*calls, call.key),
            },
        )

    def do_telemetry_collection_pause(self, call: Call) -> None:
        collector = self._collector(call)
        self._attached_vm(call, collector)
        if collector.running:
            self._set(call, collector, running=False, attributes={"collection": "paused"})
        else:
            call.record_affected(collector)

    def do_telemetry_collection_stop(self, call: Call) -> None:
        """Absent-tolerant like ``delete``: a collector that was never attached is
        ``already_absent``; a partial one is stopped. Ownership is still proven."""
        collector = self._find_row(call, COLLECTOR)
        if collector is None:
            call.outputs["already_absent"] = True
            return
        self._attached_vm(call, collector)
        self._set(call, collector, running=False, attributes={"collection": "stopped"})

    def do_telemetry_artifacts_export(self, call: Call) -> None:
        if self._find_row(call, COLLECTOR) is None:
            # Nothing was collected: succeed with no artifacts (never synthesize one), so
            # the evidence layer sees an empty export (invariant 5).
            call.outputs["already_absent"] = True
            return
        call.artifacts.extend(self._artifacts_of(self._collector(call)))

    def do_telemetry_source_remove(self, call: Call) -> None:
        found = self._find_row(call, SOURCE)
        if found is None:
            call.outputs["already_absent"] = True
            return
        collector = self.store.get(str(found.parent_id))
        if collector is not None:
            call.artifacts.extend(
                a
                for a in self._artifacts_of(collector)
                if a.name == f"{collector.name}.{found.name}"
            )
        self.destroy(call, [found])

    def do_telemetry_collector_detach(self, call: Call) -> None:
        found = self._find_row(call, COLLECTOR)
        if found is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [found])

    # -- teardown -------------------------------------------------------------------

    def _dependents(self, resource: ProviderResource) -> list[ProviderResource]:
        """``resource`` preceded by the sources that belong to it."""
        order = [r for r in self.store.rows() if r.parent_id == resource.id and r.kind == SOURCE]
        return [*sorted(order, key=lambda r: r.id), resource]

    def destroy(self, call: Call, resources: Iterable[ProviderResource]) -> None:
        """Remove collection rows, sources first. Evidence references are listed in the
        receipt before anything goes. Refuses, removing nothing, if any row is outside the
        reservation or a collector's VM is still in vSphere but no longer provably ours."""
        order: list[ProviderResource] = []
        for res in resources:
            for item in self._dependents(res):
                if item not in order:
                    order.append(item)
        for item in order:
            self._prove_ownership(item, call)
            if item.kind == COLLECTOR:
                self._attached_vm(call, item)
        for item in order:
            if item.kind == COLLECTOR:
                call.artifacts.extend(
                    a for a in self._artifacts_of(item) if a not in call.artifacts
                )
        inject = call.flags.get(_FAULT) is FaultMode.FAIL_ON_CLEANUP and not call.flags.get(
            _FAULT_USED
        )
        fail_at = min(1, len(order) - 1)
        for position, res in enumerate(order):
            if inject and position == fail_at:
                call.flags[_FAULT_USED] = True
                raise AdapterFailedError(
                    "removing collection state failed partway through",
                    code=ErrorCode.CLEANUP_FAILED,
                    retryable=True,
                    details={"remaining": [r.id for r in order[position:]]},
                    operator_action="retry cleanup with a fresh idempotency key",
                )
            self.store.remove(res.id)
            call.record_released(res)

    # -- universal handlers ---------------------------------------------------------

    def do_lifecycle_stop(self, call: Call) -> None:
        """Safe stop: pause collection on every running collector; remove nothing. (The
        compute adapter's safe stop powers the VMs off.)"""
        for row in self.provider_inventory(call.reservation_id):
            if row.running:
                self._set(call, row, running=False, attributes={"collection": "stopped"})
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
            for row_id in sorted(selected):
                if row_id not in owned_ids:
                    known = self.store.get(row_id) is not None
                    raise AdapterRejectedError(
                        "cleanup may only name rows of this reservation held by this adapter",
                        code=ErrorCode.OUTSIDE_CONTEXT if known else ErrorCode.RESOURCE_NOT_FOUND,
                        details={"resource_id": row_id},
                    )
            owned = tuple(r for r in owned if r.id in set(selected))
        rank = {kind: i for i, kind in enumerate(self.KINDS)}
        self.destroy(call, sorted(owned, key=lambda r: (rank[r.kind], r.id)))
        call.outputs["released"] = len(call.released)
