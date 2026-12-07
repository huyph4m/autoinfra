"""ESXi network adapter: one distributed port group per segment, NIC binding, TAP mirrors.

Port groups are created on the inventory-named VDS, VLAN-tagged from the site's allocated
range, named ``cr-<reservation>-<segment>``, with a security policy that rejects
promiscuous mode, MAC changes and forged transmits by default. TAP links use a VDS
port-mirroring session, or a promiscuous port group where the site forbids sessions. The
adapter never creates, reconfigures, or removes the distributed switch or its uplinks, and
refuses any VLAN outside the site's range-allocated VLAN range.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from cyberrange.adapters import (
    AdapterFailedError,
    AdapterRejectedError,
    Call,
    ErrorCode,
    NetworkAdapter,
    ProviderResource,
)
from cyberrange.providers.esxi.base import EsxiAdapter
from cyberrange.providers.esxi.manifests import MIRRORING_NOT_PERMITTED, VLAN_OUT_OF_RANGE

_MIRROR_MODES = ("session", "promiscuous")


def _pg_name(reservation_id: str, segment: str) -> str:
    return f"cr-{reservation_id}-{segment}"


def _prefix(value: Any, name: str) -> str:
    if isinstance(value, str):
        try:
            return str(ipaddress.ip_network(value, strict=False))
        except ValueError:
            pass
    raise AdapterRejectedError(
        f"{name} must be an IP prefix",
        code=ErrorCode.INVALID_PARAMETERS,
        details={"parameter": name},
    )


class EsxiNetworkAdapter(EsxiAdapter, NetworkAdapter):
    """Network family on a vCenter distributed switch. ``KINDS`` is cleanup order: mirror
    sessions and NIC bindings go before the port groups they attach to."""

    KINDS = ("mirror_session", "port_binding", "portgroup")

    def _check_vlan(self, call: Call) -> int:
        vlan = call.param("vlan", None)
        if vlan is None:
            raise AdapterRejectedError(
                "a range segment needs a VLAN from the site's allocated range",
                code=ErrorCode.INVALID_PARAMETERS,
                details={"parameter": "vlan"},
            )
        if isinstance(vlan, bool) or not isinstance(vlan, int):
            raise AdapterRejectedError("vlan must be an integer", code=ErrorCode.INVALID_PARAMETERS)
        ranges = self.client.config.distributed_switch.range_vlans
        if not any(vlan in rng for rng in ranges):
            allowed = [f"{r.first}-{r.last}" for r in ranges]
            raise AdapterRejectedError(
                "VLAN is outside the site's range-allocated VLAN range",
                code=VLAN_OUT_OF_RANGE,
                details={"vlan": vlan, "allowed": allowed},
            )
        return vlan

    def _realise_segment(self, call: Call, binding: Any) -> None:
        """A definition-backed switch: the engine creates the port group. The adapter checks
        the VLAN against the pool first, tells the engine the segment's VLAN and plane, and
        reads the port group back and verifies the network afterwards."""
        assert self.iac is not None
        vlan = self._check_vlan(call)
        segment: dict[str, Any] = {"vlan": vlan, "name": _pg_name(call.reservation_id, call.target)}
        for extra in ("plane", "cidr"):
            if call.param(extra, None) is not None:
                segment[extra] = call.param(extra)
        vsphere = {
            "datacenter": self.client.config.datacenter,
            "vds": self.client.config.distributed_switch.name,
            "tag_fields": dict(self.client.tag_field_keys()),
        }
        context = {
            **binding.context,
            "segment": segment,
            "vsphere": vsphere,
            "reservation": call.reservation_id,
        }
        receipt = self.iac.run(call, binding.evolve(context=context), apply=True)
        for pg in self.client.inventory(call.reservation_id):
            if pg.kind == "portgroup" and pg.name == segment["name"]:
                call.record_created(pg)
        self.iac.raise_for(receipt)
        pg = self.readback(call, call.target, ("portgroup",), name=str(segment["name"]))
        call.record_created(pg)
        planes = {call.target: segment["plane"]} if "plane" in segment else None
        self.require_verified(call, planes)
        call.outputs["node"] = receipt.node
        call.outputs["engine"] = receipt.engine
        call.outputs.update({f"output_{k}": v for k, v in sorted(receipt.outputs.items())})

    def do_network_segment_create(self, call: Call) -> None:
        binding = self.iac_binding(call, call.target)
        if binding is not None:
            self._realise_segment(call, binding)
            return
        vlan = self._check_vlan(call)
        name = _pg_name(call.reservation_id, call.target)
        attrs: dict[str, Any] = {"segment": call.target}
        if call.param("cidr", None) is not None:
            attrs["cidr"] = _prefix(call.param("cidr"), "cidr")
        for extra in ("plane", "isolated", "vni", "vrf", "labels"):
            if call.param(extra, None) is not None:
                attrs[extra] = call.param(extra)
        self.create(
            call,
            kind="portgroup",
            name=name,
            make=lambda: self.client.create_portgroup(
                name=name,
                vlan=vlan,
                promiscuous=False,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes=attrs,
            ),
        )

    def _segment(self, call: Call, segment: str) -> ProviderResource:
        return self.resolve(call, ("portgroup",), name=_pg_name(call.reservation_id, segment))

    def do_network_port_bind(self, call: Call) -> None:
        vm = self.resolve(call, ("vm",), name=call.typed_param("workload", str))
        pg = self._segment(call, call.typed_param("segment", str))
        port = call.typed_param("port", str)
        name = f"{vm.name}:{port}"
        for binding in self.client.inventory(call.reservation_id):
            if binding.kind != "port_binding" or binding.parent_id != vm.id:
                continue
            if binding.attributes.get("port") == port and binding.idempotency_key != call.key:
                raise AdapterRejectedError(
                    "workload port is already bound",
                    code=ErrorCode.RESOURCE_CONFLICT,
                    details={"port": port},
                )
        attrs: dict[str, Any] = {"port": port, "segment": call.typed_param("segment", str)}
        for extra in ("address", "mac"):
            if call.param(extra, None) is not None:
                attrs[extra] = call.typed_param(extra, str)
        self.create(
            call,
            kind="port_binding",
            name=name,
            make=lambda: self.client.bind_nic(
                name=name,
                vm=vm,
                portgroup=pg,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes=attrs,
            ),
        )

    def do_network_mirror_create(self, call: Call) -> None:
        source = self._segment(call, call.typed_param("source_segment", str))
        destination = self.resolve(
            call, ("vm",), name=call.typed_param("destination_workload", str)
        )
        allowed = self.client.config.distributed_switch.mirroring_sessions_allowed
        requested = call.param("mode", None)
        if requested is not None and requested not in _MIRROR_MODES:
            raise AdapterRejectedError(
                "mode must be 'session' or 'promiscuous'", code=ErrorCode.INVALID_PARAMETERS
            )
        if requested == "session" and not allowed:
            raise AdapterRejectedError(
                "this site does not permit VDS mirroring sessions; use a promiscuous port group",
                code=MIRRORING_NOT_PERMITTED,
            )
        mode = requested if requested is not None else ("session" if allowed else "promiscuous")
        name = _pg_name(call.reservation_id, call.target)
        attrs = {
            "mode": mode,
            "destination_port": call.typed_param("destination_port", str),
            "direction": call.param("direction", "both"),
        }
        self.create(
            call,
            kind="mirror_session",
            name=name,
            make=lambda: self.client.create_mirror_session(
                name=name,
                source=source,
                destination=destination,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes=attrs,
            ),
        )

    # -- removals -------------------------------------------------------------------

    def _delete_named(self, call: Call, kind: str, name: str) -> None:
        found = self._by_name(call, name, (kind,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [found])

    def do_network_port_unbind(self, call: Call) -> None:
        found = self.find(call, ("port_binding",))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [found])

    def do_network_mirror_delete(self, call: Call) -> None:
        self._delete_named(call, "mirror_session", _pg_name(call.reservation_id, call.target))

    def _destroy_segment_by_engine(self, call: Call, binding: Any) -> None:
        assert self.iac is not None
        attached = sorted(
            r.id
            for pg in self.client.inventory(call.reservation_id)
            if pg.kind == "portgroup" and pg.name == _pg_name(call.reservation_id, call.target)
            for r in self.client.inventory()
            if pg.id in r.attributes.get("references", ())
        )
        if attached:  # NICs go first: never pull a port group out from under a NIC
            raise AdapterRejectedError(
                "port group still has NIC bindings or mirror sessions attached",
                code=ErrorCode.RESOURCE_IN_USE,
                details={"attached": attached},
            )
        footprint = [
            r
            for r in self.client.inventory(call.reservation_id)
            if r.kind == "portgroup" and r.name == _pg_name(call.reservation_id, call.target)
        ]
        receipt = self.iac.run(call, binding, apply=False)
        self.iac.raise_for(receipt)
        call.outputs["engine_removed"] = len(receipt.removed)
        left = self._by_name(call, _pg_name(call.reservation_id, call.target), ("portgroup",))
        if left is not None:
            raise AdapterFailedError(
                "the engine reported the segment destroyed but vCenter still shows its port group",
                code="destroy_failed",
                retryable=True,
                details={"remaining": [left.id]},
                operator_action="retry the delete or clean up the reservation",
            )
        self.record_gone(call, footprint)

    def do_network_segment_delete(self, call: Call) -> None:
        binding = self.iac_binding(call, call.target)
        if binding is not None and self.iac is not None and self.iac.has_state(call, call.target):
            self._destroy_segment_by_engine(call, binding)
            return
        name = _pg_name(call.reservation_id, call.target)
        pg = self._by_name(call, name, ("portgroup",))
        if pg is None:
            call.outputs["already_absent"] = True
            return
        attached = sorted(
            r.id for r in self.client.inventory() if pg.id in r.attributes.get("references", ())
        )
        if attached:
            raise AdapterRejectedError(
                "port group still has NIC bindings or mirror sessions attached",
                code=ErrorCode.RESOURCE_IN_USE,
                details={"attached": attached},
            )
        self.destroy(call, [pg])
