"""ESXi compute adapter: clone-from-template, reconfigure, snapshot/revert, power, delete.

Every VM is placed in the reservation's folder and resource pool (created once per
reservation, on the first clone) and carries the reservation ID and idempotency key as
part of the clone, so a retried create finds its own VM instead of cloning a second one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cyberrange.adapters import (
    AdapterRejectedError,
    Call,
    ComputeAdapter,
    ErrorCode,
    ProviderResource,
)
from cyberrange.domain import NotFoundError
from cyberrange.providers.esxi.base import EsxiAdapter
from cyberrange.providers.esxi.manifests import TEMPLATE_NOT_FOUND

_SIZING = ("cpu", "memory_mb", "disk_gb")
_RESTORED = ("cpu", "memory_mb", "disk_gb", "settings", "power")


def _folder_name(reservation_id: str) -> str:
    return f"cr-{reservation_id}"


def _pool_name(reservation_id: str) -> str:
    return f"cr-{reservation_id}-pool"


class EsxiComputeAdapter(EsxiAdapter, ComputeAdapter):
    """Compute family on vCenter. ``KINDS`` is cleanup order: a VM's snapshots go first,
    then the VM, then the (empty) resource pool and folder."""

    KINDS = ("snapshot", "vm", "resource_pool", "folder")

    # -- placement scaffolding ------------------------------------------------------

    def _ensure_folder(self, call: Call) -> ProviderResource:
        name = _folder_name(call.reservation_id)
        return self.create(
            call,
            kind="folder",
            name=name,
            shared=True,
            make=lambda: self.client.create_folder(
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
            ),
        )

    def _ensure_pool(self, call: Call) -> ProviderResource:
        name = _pool_name(call.reservation_id)
        return self.create(
            call,
            kind="resource_pool",
            name=name,
            shared=True,
            make=lambda: self.client.create_resource_pool(
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
            ),
        )

    def _template(self, call: Call) -> ProviderResource:
        name = call.typed_param("template", str)
        try:
            return self.client.find_template(name)
        except NotFoundError as exc:
            raise AdapterRejectedError(
                "clone refused: the template is not an approved template at this site",
                code=TEMPLATE_NOT_FOUND,
                details={"template": name},
            ) from exc

    def _sizing(self, call: Call) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in _SIZING:
            value = call.param(name, None)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise AdapterRejectedError(
                    f"{name} must be a positive integer",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"parameter": name},
                )
            out[name] = value
        return out

    # -- handlers -------------------------------------------------------------------

    def _placement(self, call: Call) -> tuple[str | None, str | None]:
        """Validate the compiler's ``hints`` (``cluster``, ``datastore``) against the site
        inventory and return them. Fails closed on an unknown cluster, an unknown
        datastore, or a datastore not mounted by the chosen cluster (plan §7, amendment
        A1: the clone is placed on the datastore chosen at placement)."""
        hints = call.param("hints", {})
        if not isinstance(hints, Mapping):
            raise AdapterRejectedError("hints must be a map", code=ErrorCode.INVALID_PARAMETERS)
        cluster = hints.get("cluster")
        datastore = hints.get("datastore")
        config = self.client.config
        if cluster is not None and cluster not in {c.name for c in config.clusters}:
            raise AdapterRejectedError(
                "placement names a cluster that is not in the site inventory",
                code=ErrorCode.PLACEMENT_REJECTED,
                details={"cluster": cluster},
            )
        if datastore is not None:
            store = next((d for d in config.datastores if d.name == datastore), None)
            if store is None:
                raise AdapterRejectedError(
                    "placement names a datastore that is not in the site inventory",
                    code=ErrorCode.PLACEMENT_REJECTED,
                    details={"datastore": datastore},
                )
            if cluster is not None and cluster not in store.clusters:
                raise AdapterRejectedError(
                    "placement datastore is not mounted by the chosen cluster",
                    code=ErrorCode.PLACEMENT_REJECTED,
                    details={"datastore": datastore, "cluster": cluster},
                )
        return cluster, datastore

    def do_compute_vm_clone(self, call: Call) -> None:
        template = self._template(call)
        cluster, datastore = self._placement(call)
        folder = self._ensure_folder(call)
        pool = self._ensure_pool(call)
        attrs: dict[str, Any] = {**self._sizing(call), "power": "off"}
        os_name = call.param("os", None)
        if os_name is not None:
            attrs["os"] = call.typed_param("os", str)
        if call.param("linked", None) is not None:
            attrs["linked"] = call.typed_param("linked", bool)
        name = call.target
        self.create(
            call,
            kind="vm",
            name=name,
            make=lambda: self.client.clone_vm(
                name=name,
                template=template,
                folder=folder.id,
                resource_pool=pool.id,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes=attrs,
                datastore=datastore,
                cluster=cluster,
            ),
        )

    def _ready(self, call: Call) -> ProviderResource:
        vm = self.resolve(call, ("vm",))
        if vm.state != "present":
            raise AdapterRejectedError(
                "VM is not completely provisioned",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": vm.id, "state": vm.state},
            )
        return vm

    def do_compute_workload_configure(self, call: Call) -> None:
        vm = self._ready(call)
        changes = self._sizing(call)
        settings = call.param("settings", None)
        if settings is not None:
            changes["settings"] = call.typed_param("settings", dict)
        self.update(call, vm, lambda: self.client.reconfigure_vm(vm.id, attributes=changes))

    def do_compute_workload_snapshot(self, call: Call) -> None:
        vm = self._ready(call)
        snapshot = call.typed_param("snapshot", str)
        recorded = {k: vm.attributes[k] for k in _RESTORED if k in vm.attributes}
        recorded["running"] = vm.running
        name = f"{vm.name}@{snapshot}"
        self.create(
            call,
            kind="snapshot",
            name=name,
            make=lambda: self.client.create_snapshot(
                vm=vm,
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes={"snapshot": snapshot, "recorded": recorded},
            ),
        )

    def do_compute_workload_revert(self, call: Call) -> None:
        vm = self._ready(call)
        name = f"{vm.name}@{call.typed_param('snapshot', str)}"
        snap = self.resolve(call, ("snapshot",), name=name)
        recorded = dict(snap.attributes["recorded"])
        self.update(call, vm, lambda: self.client.revert_vm(vm, snap, recorded))
        call.outputs["reverted_to"] = snap.id

    def do_compute_snapshot_delete(self, call: Call) -> None:
        vm = self.resolve(call, ("vm",))
        name = f"{vm.name}@{call.typed_param('snapshot', str)}"
        snap = self._by_name(call, name, ("snapshot",))
        if snap is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [snap])

    def _power(self, call: Call, running: bool, power: str) -> None:
        vm = self._ready(call)
        self.update(call, vm, lambda: self.client.set_power(vm.id, running=running, power=power))

    def do_compute_workload_power_on(self, call: Call) -> None:
        self._power(call, True, "on")

    def do_compute_workload_power_cycle(self, call: Call) -> None:
        self._power(call, True, "on")

    def do_compute_workload_power_off(self, call: Call) -> None:
        """Absent-tolerant and idempotent, like ``delete``: a VM that was never created is
        ``already_absent``; a partial one is powered off. Ownership is still enforced by
        ``update`` (another reservation's VM is refused)."""
        vm = self.find(call, ("vm",))
        if vm is None:
            call.outputs["already_absent"] = True
            return
        self.update(call, vm, lambda: self.client.set_power(vm.id, running=False, power="off"))

    def do_compute_workload_delete(self, call: Call) -> None:
        vm = self.find(call, ("vm",))
        if vm is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [vm])
