"""Mock physical-lab adapter: device leases, interface maps, cabling checks, PDU."""

from __future__ import annotations

from cyberrange.adapters.contract import Call, PhysicalLabAdapter
from cyberrange.adapters.errors import AdapterRejectedError, ErrorCode
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.model import ProviderResource

CABLING_MISMATCH = "cabling_mismatch"


class MockPhysicalLabAdapter(MockAdapter, PhysicalLabAdapter):
    """Devices are site infrastructure seeded with ``MockProvider.add_device``; a
    reservation holds a ``device_lease`` on one, never the device itself."""

    KINDS = ("interface_map", "device_lease")

    def _device(self, name: str) -> ProviderResource:
        for res in self.mock.inventory(kinds=("device",)):
            if res.name == name:
                return res
        raise AdapterRejectedError(
            f"no device named {name!r} at this site",
            code=ErrorCode.RESOURCE_NOT_FOUND,
            details={"device": name},
        )

    def _lease(self, call: Call, name: str) -> ProviderResource:
        lease = self.mock.by_name(call.reservation_id, name, ("device_lease",))
        if lease is None:
            self._device(name)  # unknown device -> not found
            raise AdapterRejectedError(
                f"device {name!r} is not reserved for this reservation",
                code=ErrorCode.OUTSIDE_CONTEXT,
                details={"device": name},
            )
        return lease

    def do_physical_device_reserve(self, call: Call) -> None:
        device = self._device(call.target)
        for lease in self.mock.children(device.id):
            mine = (lease.reservation_id, lease.idempotency_key) == (call.reservation_id, call.key)
            if lease.kind == "device_lease" and not mine:
                raise AdapterRejectedError(
                    "device is leased by another reservation",
                    code=ErrorCode.RESOURCE_IN_USE,
                    details={"device": device.name},
                )
        self.create(
            call, kind="device_lease", parent_id=device.id, attributes={"device": device.id}
        )

    def do_physical_cabling_validate(self, call: Call) -> None:
        expected = call.typed_param("expected", tuple)
        mismatches = []
        for item in expected:
            if not isinstance(item, dict) or not {"device", "interface", "peer"} <= set(item):
                raise AdapterRejectedError(
                    "expected cabling entries need device, interface and peer",
                    code=ErrorCode.INVALID_PARAMETERS,
                )
            self._lease(call, item["device"])
            actual = self.mock.cabling(item["device"], item["interface"])
            if actual != item["peer"]:
                mismatches.append(
                    {"device": item["device"], "interface": item["interface"], "found": actual}
                )
        if mismatches:
            raise AdapterRejectedError(
                "cabling does not match the expected map",
                code=CABLING_MISMATCH,
                details={"mismatches": mismatches},
            )
        call.outputs["checked"] = len(expected)

    def do_physical_interface_map(self, call: Call) -> None:
        lease = self._lease(call, call.typed_param("device", str))
        interface = call.typed_param("interface", str)
        device = self.mock.get(lease.attributes["device"])
        if interface not in device.attributes["interfaces"]:
            raise AdapterRejectedError(
                "device has no such interface",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"interface": interface},
            )
        segment = self.mock.by_name(
            call.reservation_id, call.typed_param("segment", str), ("segment",)
        )
        if segment is None:
            raise AdapterRejectedError(
                "no such segment in this reservation", code=ErrorCode.RESOURCE_NOT_FOUND
            )
        self.create(
            call,
            kind="interface_map",
            parent_id=lease.id,
            references=(segment.id,),
            attributes={"interface": interface, "segment": segment.id},
        )

    def _pdu(self, call: Call, running: bool, cycle: bool = False) -> None:
        lease = self.resolve(call, ("device_lease",))
        attrs = {"pdu": "on" if running else "off"}
        if cycle and lease.attributes.get("cycle_idempotency_key") != call.key:
            attrs["power_cycles"] = lease.attributes.get("power_cycles", 0) + 1
            attrs["cycle_idempotency_key"] = call.key
        self.update(call, lease, running=running, attributes=attrs)

    def do_physical_pdu_power_on(self, call: Call) -> None:
        self._pdu(call, True)

    def do_physical_pdu_power_cycle(self, call: Call) -> None:
        self._pdu(call, True, cycle=True)

    def do_physical_pdu_power_off(self, call: Call) -> None:
        """Absent-tolerant like ``delete``; ownership is still enforced by ``update``."""
        if self.find(call, ("device_lease",)) is None:
            call.outputs["already_absent"] = True
            return
        self._pdu(call, False)

    def _remove(self, call: Call, kind: str) -> None:
        found = self.find(call, (kind,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [found])

    def do_physical_interface_unmap(self, call: Call) -> None:
        self._remove(call, "interface_map")

    def do_physical_device_release(self, call: Call) -> None:
        self._remove(call, "device_lease")
