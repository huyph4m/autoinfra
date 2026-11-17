"""Review round 1, findings 1 and 2: fail-closed bypass search and plane bridging."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import base_data, drop_link, node, report_for


def _helper_bridge(node_type: str, role: str) -> dict[str, Any]:
    """A second generator NIC on segA; a multi-homed helper joins segA to seg (behind IPS)."""
    data = base_data()
    node(data, "gen")["ports"].append({"id": "p1"})
    node(data, "seg")["ports"].append({"id": "c"})
    data["nodes"] += [
        {
            "id": "segA",
            "type": "network",
            "role": "forwarding",
            "ports": [{"id": "g"}, {"id": "h"}],
        },
        {
            "id": "helper",
            "type": node_type,
            "role": role,
            "component": "nginx-target",
            "ports": [{"id": "n0"}, {"id": "n1"}],
        },
    ]
    data["links"] += [
        {"id": "l-gen-segA", "type": "l2_segment", "endpoints": ["gen:p1", "segA:g"]},
        {"id": "l-helper-a", "type": "l2_segment", "endpoints": ["segA:h", "helper:n0"]},
        {"id": "l-helper-b", "type": "l2_segment", "endpoints": ["seg:c", "helper:n1"]},
    ]
    return data


@pytest.mark.parametrize(
    ("node_type", "role"),
    [
        ("vm", "endpoint"),
        ("security_appliance", "endpoint"),
        ("jump_host", "jump_host"),
        ("endpoint", "endpoint"),
        ("database", "database"),
        ("container", "controller"),
    ],
)
def test_bypass_through_multi_homed_host(node_type: str, role: str) -> None:
    data = _helper_bridge(node_type, role)
    report = report_for(data)
    (bypass,) = report.with_code("inspection_bypass")
    assert "helper" in bypass.message
    assert {"l-helper-a", "l-helper-b"} <= set(bypass.links)

    # removing the helper's second NIC clears it
    drop_link(data, "l-helper-b")
    assert report_for(data).with_code("inspection_bypass") == ()


def test_dual_homed_passive_sensor_is_not_a_forwarder_for_bypass() -> None:
    data = _helper_bridge("sensor", "passive_sensor")
    report = report_for(data)
    assert report.with_code("inspection_bypass") == ()
    assert report.with_code("sensor_on_forwarding_path")  # still rejected, by its own rule


def _enclave_bridge() -> dict[str, Any]:
    data = base_data()
    node(data, "gen")["ports"].append({"id": "tun", "type": "tunnel"})
    node(data, "web")["ports"].append({"id": "tun", "type": "tunnel"})
    data["nodes"].append(
        {
            "id": "ext",
            "type": "external_enclave",
            "role": "external_enclave",
            "ports": [{"id": "t1", "type": "tunnel"}, {"id": "t2", "type": "tunnel"}],
        }
    )
    data["links"] += [
        {"id": "l-s2s-gen", "type": "encrypted_site_to_site", "endpoints": ["gen:tun", "ext:t1"]},
        {"id": "l-s2s-web", "type": "encrypted_site_to_site", "endpoints": ["ext:t2", "web:tun"]},
    ]
    data["egress"] = {
        "allow": [
            {
                "id": "vendor",
                "destination": "198.51.100.0/24",
                "protocol": "tcp",
                "source_node": "ext",
                "justification": "vendor enclave",
            }
        ]
    }
    return data


def test_bypass_through_external_enclave() -> None:
    data = _enclave_bridge()
    (bypass,) = report_for(data).with_code("inspection_bypass")
    assert "gen -> ext -> web" in bypass.message
    drop_link(data, "l-s2s-web")
    assert report_for(data).diagnostics == ()


# ------------------------------------------------------------ plane bridging


def _routers_with(link: dict[str, Any], port_type: str) -> dict[str, Any]:
    """r1 (data on the generator side) and r2 (data on seg) joined by ``link``."""
    data = base_data()
    node(data, "gen")["ports"].append({"id": "p1"})
    node(data, "seg")["ports"].append({"id": "c"})
    data["nodes"] += [
        {
            "id": "r1",
            "type": "router",
            "role": "forwarding",
            "ports": [{"id": "d"}, {"id": "x", "type": port_type}],
        },
        {
            "id": "r2",
            "type": "router",
            "role": "forwarding",
            "ports": [{"id": "d"}, {"id": "x", "type": port_type}],
        },
    ]
    data["links"] += [
        {"id": "l-gen-r1", "type": "routed", "endpoints": ["gen:p1", "r1:d"]},
        {"id": "l-r2-seg", "type": "l2_segment", "endpoints": ["r2:d", "seg:c"]},
        {"id": "l-r1-r2", "endpoints": ["r1:x", "r2:x"], **link},
    ]
    return data


@pytest.mark.parametrize(
    ("plane", "port_type"),
    [("control", "management"), ("management", "management"), ("access", "access")],
)
def test_routers_bridging_through_another_plane(plane: str, port_type: str) -> None:
    data = _routers_with({"type": "routed", "plane": plane}, port_type)
    report = report_for(data)
    separation = report.with_code("plane_separation")
    assert {d.nodes for d in separation} >= {("r1",), ("r2",)}
    assert all(d.links == ("l-r1-r2",) for d in separation if d.nodes in (("r1",), ("r2",)))
    # defence in depth: the non-lab-data link is still a bypass path
    (bypass,) = report.with_code("inspection_bypass")
    assert "l-r1-r2" in bypass.links


@pytest.mark.parametrize("node_type", ["switch", "router"])
def test_lab_device_with_management_on_forwarding_link(node_type: str) -> None:
    data = base_data()
    node(data, "seg")["ports"].append({"id": "c"})
    node(data, "oob")["ports"].append({"id": "m2", "type": "management"})
    data["nodes"].append(
        {
            "id": "dev",
            "type": node_type,
            "role": "forwarding",
            "ports": [{"id": "d"}, {"id": "mg", "type": "management"}],
        }
    )
    data["links"] += [
        {"id": "l-dev-seg", "type": "l2_segment", "endpoints": ["dev:d", "seg:c"]},
        {
            "id": "l-dev-mgmt",
            "type": "l2_segment",
            "plane": "management",
            "endpoints": ["dev:mg", "oob:m2"],
        },
    ]
    (diag,) = [d for d in report_for(data).with_code("plane_separation") if d.nodes == ("dev",)]
    assert diag.links == ("l-dev-mgmt",)
    # the managed-out-of-band pattern stays clean
    data["links"][-1] = {
        "id": "l-dev-mgmt",
        "type": "oob_management",
        "endpoints": ["dev:mg", "oob:m2"],
    }
    assert report_for(data).diagnostics == ()


def test_router_relaying_evidence_is_in_band() -> None:
    data = base_data()
    node(data, "seg")["ports"].append({"id": "c"})
    node(data, "ids")["ports"].append({"id": "t", "type": "telemetry"})
    node(data, "collector")["ports"].append({"id": "t1", "type": "telemetry"})
    data["nodes"].append(
        {
            "id": "rtr",
            "type": "router",
            "role": "forwarding",
            "ports": [
                {"id": "d"},
                {"id": "t1", "type": "telemetry"},
                {"id": "t2", "type": "telemetry"},
            ],
        }
    )
    data["links"] += [
        {"id": "l-rtr-seg", "type": "routed", "endpoints": ["rtr:d", "seg:c"]},
        {"id": "l-ev1", "type": "routed", "plane": "evidence", "endpoints": ["ids:t", "rtr:t1"]},
        {
            "id": "l-ev2",
            "type": "routed",
            "plane": "evidence",
            "endpoints": ["rtr:t2", "collector:t1"],
        },
    ]
    (diag,) = report_for(data).with_code("evidence_path_in_band")
    assert diag.nodes == ("rtr",) and diag.links == ("l-ev1",)
    # the router exporting only its own telemetry to the collector is fine
    drop_link(data, "l-ev1")
    assert report_for(data).diagnostics == ()


def test_access_gateway_may_join_access_to_lab_data() -> None:
    data = base_data()
    node(data, "seg")["ports"].append({"id": "c"})
    data["nodes"] += [
        {
            "id": "gw",
            "type": "access_gateway",
            "role": "access_gateway",
            "ports": [{"id": "d"}, {"id": "a", "type": "access"}],
        },
        {
            "id": "trainee",
            "type": "jump_host",
            "role": "jump_host",
            "ports": [{"id": "a", "type": "access"}],
        },
    ]
    data["links"] += [
        {"id": "l-gw-seg", "type": "l2_segment", "endpoints": ["gw:d", "seg:c"]},
        {"id": "l-gw-acc", "type": "routed", "plane": "access", "endpoints": ["gw:a", "trainee:a"]},
    ]
    assert report_for(data).diagnostics == ()
