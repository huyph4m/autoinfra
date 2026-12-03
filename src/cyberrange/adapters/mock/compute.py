"""Mock compute adapter: VMs and containers in the mock provider's inventory."""

from __future__ import annotations

from typing import Any

from cyberrange.adapters.contract import Call, ComputeAdapter
from cyberrange.adapters.errors import AdapterRejectedError, ErrorCode
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.model import ProviderResource

WORKLOAD_KINDS = ("vm", "container")
_SIZING = ("cpu", "memory_mb", "disk_gb")
_RESTORED = ("cpu", "memory_mb", "disk_gb", "settings", "power")


class MockComputeAdapter(MockAdapter, ComputeAdapter):
    KINDS = ("container", "snapshot", "vm")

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

    def _workload(self, call: Call, kind: str, source: dict[str, Any]) -> None:
        attrs: dict[str, Any] = {**source, **self._sizing(call), "power": "off"}
        os_name = call.param("os", None)
        if os_name is not None:
            attrs["os"] = call.typed_param("os", str)
        labels = call.param("labels", None)
        if labels is not None:
            attrs["labels"] = labels
        parent = None
        host_name = call.param("host", None)
        if host_name is not None:
            host = self.resolve(call, ("vm",), name=call.typed_param("host", str))
            parent = host.id
            attrs["host"] = host.id
        self.create(
            call, kind=kind, unique_among=WORKLOAD_KINDS, parent_id=parent, attributes=attrs
        )

    def do_compute_vm_create(self, call: Call) -> None:
        self._workload(call, "vm", {"image": call.typed_param("image", str)})

    def do_compute_vm_clone(self, call: Call) -> None:
        source = {"template": call.typed_param("template", str)}
        if call.param("linked", None) is not None:
            source["linked"] = call.typed_param("linked", bool)
        self._workload(call, "vm", source)

    def do_compute_container_create(self, call: Call) -> None:
        self._workload(call, "container", {"image": call.typed_param("image", str)})

    def _ready(self, call: Call) -> ProviderResource:
        workload = self.resolve(call, WORKLOAD_KINDS)
        if workload.state != "present":
            raise AdapterRejectedError(
                "workload is not completely provisioned",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": workload.id, "state": workload.state},
            )
        return workload

    def do_compute_workload_configure(self, call: Call) -> None:
        workload = self._ready(call)
        changes = self._sizing(call)
        settings = call.param("settings", None)
        if settings is not None:
            changes["settings"] = call.typed_param("settings", dict)
        self.update(call, workload, attributes=changes)

    def do_compute_workload_snapshot(self, call: Call) -> None:
        workload = self._ready(call)
        snapshot = call.typed_param("snapshot", str)
        recorded = {k: workload.attributes[k] for k in _RESTORED if k in workload.attributes}
        recorded["running"] = workload.running
        self.create(
            call,
            kind="snapshot",
            name=f"{workload.name}@{snapshot}",
            parent_id=workload.id,
            attributes={"workload": workload.id, "recorded": recorded},
        )

    def do_compute_workload_revert(self, call: Call) -> None:
        workload = self._ready(call)
        name = f"{workload.name}@{call.typed_param('snapshot', str)}"
        snap = self.resolve(call, ("snapshot",), name=name)
        recorded = dict(snap.attributes["recorded"])
        running = bool(recorded.pop("running"))
        restored = {k: v for k, v in workload.attributes.items() if k not in _RESTORED}
        restored.update(recorded)
        updated = self.mock.replace(workload.evolve(attributes=restored, running=running))
        call.record_affected(updated)
        call.outputs["reverted_to"] = snap.id

    def do_compute_snapshot_delete(self, call: Call) -> None:
        workload = self.resolve(call, WORKLOAD_KINDS)
        name = f"{workload.name}@{call.typed_param('snapshot', str)}"
        snap = self.mock.by_name(call.reservation_id, name, ("snapshot",))
        if snap is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [snap])

    def _power(self, call: Call, power: str, running: bool) -> None:
        workload = self._ready(call)
        self.update(call, workload, running=running, attributes={"power": power})

    def do_compute_workload_power_on(self, call: Call) -> None:
        self._power(call, "on", True)

    def do_compute_workload_power_cycle(self, call: Call) -> None:
        workload = self._ready(call)
        if workload.attributes.get("cycle_idempotency_key") == call.key:
            self.update(call, workload, running=True, attributes={"power": "on"})
            return
        cycles = workload.attributes.get("power_cycles", 0)
        self.update(
            call,
            workload,
            running=True,
            attributes={
                "power": "on",
                "power_cycles": cycles + 1,
                "cycle_idempotency_key": call.key,
            },
        )

    def do_compute_workload_suspend(self, call: Call) -> None:
        """Only a running workload suspends; an already suspended one is left as it is. The
        workload keeps its resource, bindings and addresses (nothing is released)."""
        workload = self._ready(call)
        if workload.attributes.get("power") == "suspended":
            call.outputs["already_suspended"] = True
            return
        if not workload.running:
            raise AdapterRejectedError(
                "only a running workload can be suspended",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": workload.id, "power": workload.attributes.get("power")},
            )
        self._power(call, "suspended", False)

    def do_compute_workload_resume(self, call: Call) -> None:
        """A suspended workload runs again; a running one is left as it is; anything else
        (powered off) is refused rather than silently started."""
        workload = self._ready(call)
        power = workload.attributes.get("power")
        if power == "suspended":
            self._power(call, "on", True)
        elif workload.running:
            call.outputs["already_running"] = True
        else:
            raise AdapterRejectedError(
                "only a suspended workload can be resumed",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": workload.id, "power": power},
            )

    def do_compute_workload_power_off(self, call: Call) -> None:
        """Absent-tolerant and idempotent, like ``delete``: a workload that was never
        created is ``already_absent``; a partial one is powered off. Ownership is still
        enforced by ``update`` (another reservation's workload is refused)."""
        workload = self.find(call, WORKLOAD_KINDS)
        if workload is None:
            call.outputs["already_absent"] = True
            return
        self.update(call, workload, running=False, attributes={"power": "off"})

    def do_compute_workload_delete(self, call: Call) -> None:
        workload = self.find(call, WORKLOAD_KINDS)
        if workload is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [workload])

    def do_lifecycle_stop(self, call: Call) -> None:
        """Safe stop powers every running workload of the reservation off."""
        for res in self.provider_inventory(call.reservation_id):
            if res.running:
                self.update(call, res, running=False, attributes={"power": "off"})
        call.outputs["stopped"] = [r.id for r in call.affected]
