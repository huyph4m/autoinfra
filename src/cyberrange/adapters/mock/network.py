"""Mock network adapter: segments, port bindings, routes, ACLs, NAT and mirrors."""

from __future__ import annotations

import ipaddress
from typing import Any

from cyberrange.adapters.contract import Call, NetworkAdapter
from cyberrange.adapters.errors import AdapterRejectedError, ErrorCode
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.mock.compute import WORKLOAD_KINDS

_SEGMENT = ("segment",)
_MIRROR_MODES = ("session", "promiscuous")
DEFAULT_ROUTE_FORBIDDEN = "default_route_forbidden"
ACL_DEFAULT_ALLOW_FORBIDDEN = "acl_default_allow_forbidden"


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


class MockNetworkAdapter(MockAdapter, NetworkAdapter):
    KINDS = ("mirror", "port_binding", "nat_rule", "acl", "route", "segment")

    def do_network_segment_create(self, call: Call) -> None:
        attrs: dict[str, Any] = {}
        vlan = call.param("vlan", None)
        if vlan is not None:
            if isinstance(vlan, bool) or not isinstance(vlan, int) or not 1 <= vlan <= 4094:
                raise AdapterRejectedError("vlan must be 1-4094", code=ErrorCode.INVALID_PARAMETERS)
            in_use = [
                s
                for s in self.mock.inventory(kinds=_SEGMENT)
                if s.attributes.get("vlan") == vlan
                and (s.reservation_id, s.idempotency_key) != (call.reservation_id, call.key)
            ]
            if in_use:
                raise AdapterRejectedError(
                    "vlan already in use at this site",
                    code=ErrorCode.RESOURCE_CONFLICT,
                    details={"vlan": vlan},
                )
            attrs["vlan"] = vlan
        if call.param("cidr", None) is not None:
            attrs["cidr"] = _prefix(call.param("cidr"), "cidr")
        for name in ("vni", "vrf", "plane", "isolated", "labels"):
            if call.param(name, None) is not None:
                attrs[name] = call.param(name)
        attrs.setdefault("isolated", True)
        self.create(call, kind="segment", attributes=attrs)

    def do_network_port_bind(self, call: Call) -> None:
        workload = self.resolve(call, WORKLOAD_KINDS, name=call.typed_param("workload", str))
        segment = self.resolve(call, _SEGMENT, name=call.typed_param("segment", str))
        port = call.typed_param("port", str)
        for binding in self.mock.inventory(kinds=("port_binding",)):
            same_port = binding.parent_id == workload.id and binding.attributes["port"] == port
            mine = (binding.reservation_id, binding.idempotency_key) == (
                call.reservation_id,
                call.key,
            )
            if same_port and not mine:
                raise AdapterRejectedError(
                    "workload port is already bound",
                    code=ErrorCode.RESOURCE_CONFLICT,
                    details={"port": port},
                )
        attrs: dict[str, Any] = {"port": port, "segment": segment.id}
        for name in ("address", "mac"):
            if call.param(name, None) is not None:
                attrs[name] = call.typed_param(name, str)
        self.create(
            call,
            kind="port_binding",
            parent_id=workload.id,
            references=(segment.id,),
            attributes=attrs,
        )

    def do_network_route_add(self, call: Call) -> None:
        segment = self.resolve(call, _SEGMENT, name=call.typed_param("segment", str))
        destination = _prefix(call.param("destination"), "destination")
        if ipaddress.ip_network(destination).prefixlen == 0:
            raise AdapterRejectedError(
                "default routes are not created by adapters; an external path needs an "
                "approved topology egress design",
                code=DEFAULT_ROUTE_FORBIDDEN,
            )
        attrs: dict[str, Any] = {"destination": destination}
        for name in ("next_hop", "vrf"):
            if call.param(name, None) is not None:
                attrs[name] = call.typed_param(name, str)
        self.create(call, kind="route", parent_id=segment.id, attributes=attrs)

    def do_network_acl_apply(self, call: Call) -> None:
        segment = self.resolve(call, _SEGMENT, name=call.typed_param("segment", str))
        default_action = call.param("default_action", "deny")
        if default_action != "deny":
            raise AdapterRejectedError("ACLs are default-deny", code=ACL_DEFAULT_ALLOW_FORBIDDEN)
        rules = call.typed_param("rules", tuple)
        if not all(isinstance(r, dict) for r in rules):
            raise AdapterRejectedError(
                "rules must be a list of declarative rule maps", code=ErrorCode.INVALID_PARAMETERS
            )
        self.create(
            call,
            kind="acl",
            parent_id=segment.id,
            attributes={"rules": rules, "default_action": "deny"},
        )

    def do_network_nat_add(self, call: Call) -> None:
        segment = self.resolve(call, _SEGMENT, name=call.typed_param("segment", str))
        attrs: dict[str, Any] = {
            "source": _prefix(call.param("source"), "source"),
            "translated": _prefix(call.param("translated"), "translated"),
        }
        for name in ("destination", "ports", "kind"):
            if call.param(name, None) is not None:
                attrs[name] = call.param(name)
        self.create(call, kind="nat_rule", parent_id=segment.id, attributes=attrs)

    def do_network_mirror_create(self, call: Call) -> None:
        segment = self.resolve(call, _SEGMENT, name=call.typed_param("source_segment", str))
        workload = self.resolve(
            call, WORKLOAD_KINDS, name=call.typed_param("destination_workload", str)
        )
        mode = call.param("mode", "session")
        if mode not in _MIRROR_MODES:
            raise AdapterRejectedError(
                "mode must be 'session' or 'promiscuous'", code=ErrorCode.INVALID_PARAMETERS
            )
        attrs = {
            "destination_port": call.typed_param("destination_port", str),
            "mode": mode,
            "direction": call.param("direction", "both"),
        }
        self.create(
            call, kind="mirror", parent_id=segment.id, references=(workload.id,), attributes=attrs
        )

    def _delete(self, call: Call, kind: str) -> None:
        found = self.find(call, (kind,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        if found.kind != kind:
            raise AdapterRejectedError(
                f"resource is not a {kind}", code=ErrorCode.INVALID_PARAMETERS
            )
        self.destroy(call, [found])

    def do_network_mirror_delete(self, call: Call) -> None:
        self._delete(call, "mirror")

    def do_network_nat_remove(self, call: Call) -> None:
        self._delete(call, "nat_rule")

    def do_network_acl_remove(self, call: Call) -> None:
        self._delete(call, "acl")

    def do_network_route_remove(self, call: Call) -> None:
        self._delete(call, "route")

    def do_network_port_unbind(self, call: Call) -> None:
        self._delete(call, "port_binding")

    def do_network_segment_delete(self, call: Call) -> None:
        segment = self.find(call, _SEGMENT)
        if segment is not None:
            attached = sorted(r.id for r in self.mock.referencing(segment.id))
            if attached:
                raise AdapterRejectedError(
                    "segment still has attachments",
                    code=ErrorCode.RESOURCE_IN_USE,
                    details={"attached": attached},
                )
        self._delete(call, "segment")
