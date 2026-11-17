"""Acceptance 2 (bypass) and 3 (passive IDS placement), plus inline-DUT patterns."""

from __future__ import annotations

from typing import Any

from cyberrange.domain import Topology
from cyberrange.topology import TopologyGraph

from .conftest import base_data, drop_link, node, report_for


def _parallel_paths() -> dict[str, Any]:
    """gen -> sw -> {ips path, direct path} -> rtr -> web: one of two paths skips the DUT."""
    return {
        "name": "parallel",
        "tenant": "t",
        "nodes": [
            {"id": "gen", "type": "traffic_source", "role": "generator", "ports": [{"id": "p0"}]},
            {
                "id": "sw",
                "type": "switch",
                "role": "forwarding",
                "ports": [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "span", "type": "mirror"}],
            },
            {
                "id": "ips",
                "type": "security_appliance",
                "role": "inline_dut",
                "ports": [{"id": "in"}, {"id": "out"}],
            },
            {
                "id": "rtr",
                "type": "router",
                "role": "forwarding",
                "ports": [{"id": "a"}, {"id": "b"}, {"id": "c"}],
            },
            {"id": "web", "type": "target_workload", "role": "application", "ports": [{"id": "e"}]},
            {
                "id": "ids",
                "type": "sensor",
                "role": "passive_sensor",
                "control_class": "ids",
                "ports": [{"id": "m", "type": "mirror"}],
            },
        ],
        "links": [
            {"id": "l1", "type": "l2_segment", "endpoints": ["gen:p0", "sw:a"]},
            {"id": "l2", "type": "inline_forwarding", "endpoints": ["sw:b", "ips:in"]},
            {"id": "l3", "type": "inline_forwarding", "endpoints": ["ips:out", "rtr:a"]},
            {"id": "l-skip", "type": "routed", "endpoints": ["sw:c", "rtr:b"]},
            {"id": "l4", "type": "routed", "endpoints": ["rtr:c", "web:e"]},
            {"id": "l-tap", "type": "tap_mirror", "endpoints": ["sw:span", "ids:m"]},
        ],
        "expected_flows": [
            {
                "id": "f",
                "source_role": "generator",
                "target_role": "application",
                "required_inspection": "ips",
            }
        ],
    }


def test_parallel_path_skipping_dut_is_bypass_and_removing_it_clears() -> None:
    data = _parallel_paths()
    report = report_for(data)
    (bypass,) = report.with_code("inspection_bypass")
    assert bypass.flow == "f"
    assert "l-skip" in bypass.links
    assert "gen -> sw -> rtr -> web" in bypass.message

    drop_link(data, "l-skip")
    assert report_for(data).diagnostics == ()


def test_bypass_found_from_every_source() -> None:
    data = _parallel_paths()
    drop_link(data, "l-skip")
    # a second generator attached behind the DUT reaches web without inspection
    data["nodes"].append(
        {"id": "gen2", "type": "traffic_source", "role": "generator", "ports": [{"id": "p0"}]}
    )
    node(data, "rtr")["ports"].append({"id": "d"})
    data["links"].append({"id": "l-g2", "type": "routed", "endpoints": ["gen2:p0", "rtr:d"]})
    found = report_for(data).with_code("inspection_bypass")
    assert [d.nodes[0] for d in found] == ["gen2"]


def test_passive_sensor_as_required_inspection_checks_mirror_coverage() -> None:
    # The IDS sees what crosses sw; every path crosses sw, so no bypass ...
    data = _parallel_paths()
    data["expected_flows"][0]["required_inspection"] = "ids"
    assert report_for(data).with_code("inspection_bypass") == ()
    # ... but if it mirrors a node off the path, the flow is not inspected.
    data["links"][-1]["endpoints"] = ["rtr:span", "ids:m"]
    node(data, "sw")["ports"] = [p for p in node(data, "sw")["ports"] if p["id"] != "span"]
    node(data, "rtr")["ports"].append({"id": "span", "type": "mirror"})
    drop_link(data, "l4")
    node(data, "sw")["ports"].append({"id": "d"})
    data["links"].append({"id": "l4", "type": "routed", "endpoints": ["sw:d", "web:e"]})
    assert report_for(data).with_code("inspection_bypass")


# ---------------------------------------------------------- acceptance 3: IDS


def test_tap_attached_ids_passes() -> None:
    report = report_for(base_data())
    assert report.diagnostics == ()
    graph = TopologyGraph(Topology.parse(base_data()))
    assert graph.mirrored_by["ids"] == frozenset({"seg"})
    assert "ids" not in graph.transit


def test_ids_placed_inline_is_rejected() -> None:
    data = base_data()
    # gen -> ids -> seg: the IDS sits in the forwarding path.
    drop_link(data, "l-gen-ips")
    ids = node(data, "ids")
    ids["ports"] += [{"id": "in"}, {"id": "out"}]
    node(data, "seg")["ports"].append({"id": "c"})
    data["links"] += [
        {"id": "l-gen-ids", "type": "l2_segment", "endpoints": ["gen:p0", "ids:in"]},
        {"id": "l-ids-seg", "type": "l2_segment", "endpoints": ["ids:out", "seg:c"]},
    ]
    report = report_for(data)
    assert report.has_errors
    (on_path,) = report.with_code("sensor_on_forwarding_path")
    assert on_path.nodes == ("ids",)
    assert set(on_path.links) == {"l-gen-ids", "l-ids-seg"}
    assert len(report.with_code("sensor_non_mirror_attachment")) == 2


def test_ids_with_inline_role_is_rejected() -> None:
    data = base_data()
    node(data, "ids")["role"] = "inline_dut"
    report = report_for(data)
    assert report.with_code("ids_not_passive")
    assert report.with_code("mirror_endpoint_invalid")  # tap must end at a sensor


def test_ids_attached_with_non_mirror_link_is_rejected() -> None:
    data = base_data()
    drop_link(data, "l-tap")
    ids = node(data, "ids")
    ids["ports"] = [{"id": "eth0"}]
    node(data, "seg")["ports"].append({"id": "c"})
    data["links"].append({"id": "l-ids", "type": "l2_segment", "endpoints": ["seg:c", "ids:eth0"]})
    report = report_for(data)
    (diag,) = report.with_code("sensor_non_mirror_attachment")
    assert diag.links == ("l-ids",)
    assert report.with_code("sensor_without_mirror")


def test_ids_on_mirror_port_but_routed_link_is_rejected() -> None:
    data = base_data()
    data["links"][3]["type"] = "routed"
    data["links"][3]["plane"] = "evidence"
    report = report_for(data)
    assert report.with_code("sensor_non_mirror_attachment") == ()  # evidence-plane export
    assert report.with_code("port_link_incompatible")  # but routed cannot use mirror ports
    assert report.has_errors


# --------------------------------------------------------------- inline DUT


def test_inline_dut_needs_exactly_ingress_and_egress() -> None:
    data = base_data()
    node(data, "ips")["ports"].append({"id": "extra"})
    node(data, "seg")["ports"].append({"id": "c"})
    data["links"].append(
        {"id": "l-extra", "type": "inline_forwarding", "endpoints": ["ips:extra", "seg:c"]}
    )
    (diag,) = report_for(data).with_code("inline_dut_attachments")
    assert diag.nodes == ("ips",)
    assert set(diag.links) == {"l-gen-ips", "l-ips-seg", "l-extra"}


def test_inline_dut_with_both_sides_to_same_neighbour_is_rejected() -> None:
    data = base_data()
    drop_link(data, "l-gen-ips")
    node(data, "seg")["ports"].append({"id": "c"})
    data["links"].append(
        {"id": "l-loop", "type": "inline_forwarding", "endpoints": ["ips:in", "seg:c"]}
    )
    assert report_for(data).with_code("inline_dut_attachments")


def test_observation_point_must_be_on_a_path_of_the_flow() -> None:
    def build(mirror_on_path: bool) -> dict[str, Any]:
        mirrored = "rtr" if mirror_on_path else "sw2"
        return {
            "name": "obs",
            "tenant": "t",
            "nodes": [
                {
                    "id": "gen",
                    "type": "traffic_source",
                    "role": "generator",
                    "ports": [{"id": "p"}],
                },
                {
                    "id": "rtr",
                    "type": "router",
                    "role": "forwarding",
                    "ports": [{"id": "a"}, {"id": "b"}, {"id": "c"}]
                    + ([{"id": "span", "type": "mirror"}] if mirror_on_path else []),
                },
                {
                    "id": "sw2",
                    "type": "switch",
                    "role": "forwarding",
                    "ports": [{"id": "a"}]
                    + ([] if mirror_on_path else [{"id": "span", "type": "mirror"}]),
                },
                {
                    "id": "web",
                    "type": "target_workload",
                    "role": "application",
                    "ports": [{"id": "e"}],
                },
                {
                    "id": "ids",
                    "type": "sensor",
                    "role": "passive_sensor",
                    "ports": [{"id": "m", "type": "mirror"}],
                },
            ],
            "links": [
                {"id": "l1", "type": "routed", "endpoints": ["gen:p", "rtr:a"]},
                {"id": "l2", "type": "routed", "endpoints": ["rtr:b", "web:e"]},
                {"id": "l3", "type": "l2_segment", "endpoints": ["rtr:c", "sw2:a"]},
                {"id": "lt", "type": "tap_mirror", "endpoints": [f"{mirrored}:span", "ids:m"]},
            ],
            "expected_flows": [
                {"id": "f", "source_role": "generator", "target_role": "application"}
            ],
        }

    # sw2 hangs off the router: it is reachable but on no gen -> web path.
    assert [d.code for d in report_for(build(False)).diagnostics] == ["missing_observation_point"]
    assert report_for(build(True)).diagnostics == ()
