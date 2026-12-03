"""Acceptance 1: every rule has a passing topology and a minimal failing one."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from cyberrange.domain import ImageRef, Node
from cyberrange.topology import (
    DEFINITION_CODES,
    DIAGNOSTIC_CODES,
    ApprovalState,
    StaticApprovalLookup,
    TopologyValidator,
    validate_data,
)

from .conftest import APPROVALS, base_data, drop_link, node, report_for

Mutator = Callable[[dict[str, Any]], None]


def test_baseline_is_clean() -> None:
    report = report_for(base_data())
    assert report.diagnostics == ()
    assert report.ok


# ----------------------------------------------------------------- mutations


def _mirror_port_to_data(d: dict[str, Any]) -> None:
    node(d, "ids")["ports"][0]["type"] = "data"


def _access_port_on_l2(d: dict[str, Any]) -> None:
    node(d, "web")["ports"][0]["type"] = "access"


def _reverse_tap(d: dict[str, Any]) -> None:
    d["links"][3]["endpoints"] = ["ids:mon0", "seg:span"]


def _inline_without_dut(d: dict[str, Any]) -> None:
    d["links"][2]["type"] = "inline_forwarding"


def _bandwidth_over_speed(d: dict[str, Any]) -> None:
    node(d, "gen")["ports"][0]["speed_mbps"] = 1000
    d["links"][0]["bandwidth_mbps"] = 10000


def _overlapping_segments(d: dict[str, Any]) -> None:
    d["links"][4]["subnet"] = "10.0.0.0/16"


def _overlap_within_segment(d: dict[str, Any]) -> None:
    d["links"][1]["subnet"] = "10.0.2.0/25"


def _address_outside(d: dict[str, Any]) -> None:
    node(d, "web")["ports"][0]["address"] = "10.0.3.10/24"


def _duplicate_address(d: dict[str, Any]) -> None:
    node(d, "gen")["ports"][0]["address"] = "10.0.2.10/24"


def _flow_role_missing(d: dict[str, Any]) -> None:
    d["expected_flows"][0]["target_role"] = "database"


def _flow_unreachable(d: dict[str, Any]) -> None:
    drop_link(d, "l-seg-web")


def _bypass(d: dict[str, Any]) -> None:
    node(d, "gen")["ports"].append({"id": "p1"})
    node(d, "seg")["ports"].append({"id": "c"})
    d["links"].append({"id": "l-bypass", "type": "l2_segment", "endpoints": ["gen:p1", "seg:c"]})


def _no_observation(d: dict[str, Any]) -> None:
    drop_link(d, "l-tap")
    drop_link(d, "l-tel")


def _inspection_unmet(d: dict[str, Any]) -> None:
    drop_link(d, "l-tap")
    d["links"][2]["inspection_required"] = True


def _sensor_by_l2(d: dict[str, Any]) -> None:
    node(d, "ids")["ports"].append({"id": "d0"})
    node(d, "seg")["ports"].append({"id": "c"})
    d["links"].append({"id": "l-ids-seg", "type": "l2_segment", "endpoints": ["seg:c", "ids:d0"]})


def _ids_inline_role(d: dict[str, Any]) -> None:
    node(d, "ids")["role"] = "inline_dut"


def _sensor_without_mirror(d: dict[str, Any]) -> None:
    drop_link(d, "l-tap")


def _dut_one_attachment(d: dict[str, Any]) -> None:
    drop_link(d, "l-gen-ips")


def _mgmt_node_on_lab(d: dict[str, Any]) -> None:
    node(d, "oob")["ports"].append({"id": "d1"})
    node(d, "seg")["ports"].append({"id": "c"})
    d["links"].append({"id": "l-oob-lab", "type": "l2_segment", "endpoints": ["oob:d1", "seg:c"]})


def _segment_mixes_planes(d: dict[str, Any]) -> None:
    node(d, "seg")["ports"].append({"id": "m", "type": "management"})
    node(d, "oob")["ports"].append({"id": "m2", "type": "management"})
    d["links"].append(
        {"id": "l-seg-mgmt", "type": "oob_management", "endpoints": ["oob:m2", "seg:m"]}
    )


def _oob_link_on_data_port(d: dict[str, Any]) -> None:
    d["links"][5]["plane"] = "lab_data"


def _telemetry_in_band(d: dict[str, Any]) -> None:
    del d["links"][4]["plane"]  # routed defaults to lab_data


def _collector_on_data_port(d: dict[str, Any]) -> None:
    node(d, "collector")["ports"].append({"id": "d0"})
    node(d, "seg")["ports"].append({"id": "c"})
    d["links"].append(
        {"id": "l-col-lab", "type": "l2_segment", "endpoints": ["seg:c", "collector:d0"]}
    )


def _unknown_component(d: dict[str, Any]) -> None:
    node(d, "web")["component"] = "mystery"


def _unknown_image(d: dict[str, Any]) -> None:
    node(d, "ids")["image"]["version"] = "8.0"


def _bare_vm(d: dict[str, Any]) -> None:
    d["nodes"].append({"id": "vm1", "type": "vm", "role": "endpoint"})


CASES: list[tuple[str, Mutator]] = [
    ("port_link_incompatible", _mirror_port_to_data),
    ("port_type_mismatch", _access_port_on_l2),
    ("mirror_endpoint_invalid", _reverse_tap),
    ("inline_link_without_dut", _inline_without_dut),
    ("bandwidth_exceeds_port_speed", _bandwidth_over_speed),
    ("subnet_overlap", _overlapping_segments),
    ("subnet_overlap", _overlap_within_segment),
    ("address_outside_subnet", _address_outside),
    ("duplicate_address", _duplicate_address),
    ("flow_role_missing", _flow_role_missing),
    ("flow_unreachable", _flow_unreachable),
    ("inspection_bypass", _bypass),
    ("missing_observation_point", _no_observation),
    ("link_inspection_unmet", _inspection_unmet),
    ("sensor_non_mirror_attachment", _sensor_by_l2),
    ("ids_not_passive", _ids_inline_role),
    ("sensor_without_mirror", _sensor_without_mirror),
    ("inline_dut_attachments", _dut_one_attachment),
    ("plane_separation", _mgmt_node_on_lab),
    ("plane_separation", _segment_mixes_planes),
    ("plane_separation", _oob_link_on_data_port),
    ("evidence_path_in_band", _telemetry_in_band),
    ("evidence_path_in_band", _collector_on_data_port),
    ("component_unknown", _unknown_component),
    ("image_unknown", _unknown_image),
    ("image_unspecified", _bare_vm),
]


@pytest.mark.parametrize(
    ("code", "mutate"), CASES, ids=[f"{c}-{m.__name__.strip('_')}" for c, m in CASES]
)
def test_minimal_failing_topology_reports_code(code: str, mutate: Mutator) -> None:
    data = base_data()
    mutate(data)
    report = report_for(data)
    found = report.with_code(code)
    assert found, report.render()
    assert all(d.severity is DIAGNOSTIC_CODES[code][0] for d in found)


def test_every_rule_code_is_exercised() -> None:
    exercised = {code for code, _ in CASES} | {
        "external_enclave_unlinked",
        "external_link_not_encrypted",
        "site_to_site_endpoints",
        "egress_allowance_missing",
        "egress_too_broad",
        "default_route_forbidden",
        "route_too_broad",
        "component_unapproved",
        "image_unapproved",
        "licence_unapproved",
        "licence_unknown",
        "sensor_on_forwarding_path",
        "schema_error",
        # node definitions: each code is triggered in tests/topology/test_definitions.py
        *DEFINITION_CODES,
    }
    assert exercised == set(DIAGNOSTIC_CODES)


def test_errors_and_warnings_split() -> None:
    data = base_data()
    _sensor_without_mirror(data)
    report = report_for(data)
    assert report.codes == ("sensor_without_mirror",)
    assert report.warnings and not report.errors and report.ok


def test_validator_collects_every_problem_not_just_the_first() -> None:
    data = base_data()
    for mutate in (_bypass, _duplicate_address, _unknown_component, _telemetry_in_band):
        mutate(data)
    report = report_for(data)
    assert {
        "inspection_bypass",
        "duplicate_address",
        "component_unknown",
        "evidence_path_in_band",
    } <= set(report.codes)


def test_diagnostics_carry_references() -> None:
    data = base_data()
    _bypass(data)
    (diag,) = report_for(data).with_code("inspection_bypass")
    assert diag.flow == "biz"
    assert diag.nodes == ("gen", "web", "ips")
    assert diag.links == ("l-bypass", "l-seg-web")
    assert "gen -> seg -> web" in diag.message
    assert diag.render().startswith("error[inspection_bypass]")


# --------------------------------------------------------- external enclaves


def _with_enclave(data: dict[str, Any]) -> dict[str, Any]:
    data["nodes"] += [
        {
            "id": "vendor",
            "type": "external_enclave",
            "role": "external_enclave",
            "ports": [{"id": "t0", "type": "tunnel"}, {"id": "d0"}],
        },
        {
            "id": "vpn",
            "type": "access_gateway",
            "role": "access_gateway",
            "ports": [{"id": "t0", "type": "tunnel"}, {"id": "d0"}],
        },
    ]
    data["links"].append(
        {
            "id": "l-s2s",
            "type": "encrypted_site_to_site",
            "endpoints": ["vpn:t0", "vendor:t0"],
            "routes": [{"destination": "198.51.100.0/24"}],
        }
    )
    data["egress"] = {
        "allow": [
            {
                "id": "vendor-mgmt",
                "destination": "198.51.100.0/24",
                "protocol": "tcp",
                "ports": [443],
                "source_node": "vpn",
                "justification": "vendor console over the POC tunnel",
            }
        ]
    }
    return data


def test_external_enclave_with_tunnel_and_egress_passes() -> None:
    assert report_for(_with_enclave(base_data())).diagnostics == ()


@pytest.mark.parametrize(
    ("code", "mutate"),
    [
        ("external_enclave_unlinked", lambda d: drop_link(d, "l-s2s")),
        ("egress_allowance_missing", lambda d: d.pop("egress")),
        (
            "egress_too_broad",
            lambda d: d["egress"]["allow"][0].update(destination="0.0.0.0/0"),
        ),
        (
            "default_route_forbidden",
            lambda d: d["links"][-1]["routes"].append({"destination": "0.0.0.0/0"}),
        ),
        (
            "external_link_not_encrypted",
            lambda d: d["links"].append(
                {"id": "l-plain", "type": "routed", "endpoints": ["vpn:d0", "vendor:d0"]}
            ),
        ),
        (
            "site_to_site_endpoints",
            lambda d: (
                d["links"][-1].update(endpoints=["vpn:t0", "ips:tunnel"])
                or node(d, "ips")["ports"].append({"id": "tunnel", "type": "tunnel"})
            ),
        ),
    ],
)
def test_external_enclave_rules(code: str, mutate: Mutator) -> None:
    data = _with_enclave(base_data())
    mutate(data)
    report = report_for(data)
    assert report.with_code(code), report.render()


# ------------------------------------------------------------------ approvals


class _Lookup:
    def __init__(self, component: Any, image: Any, licence: Any) -> None:
        self.answers = (component, image, licence)

    def component_state(self, component: str) -> Any:
        return self.answers[0]

    def image_state(self, image: ImageRef) -> Any:
        return self.answers[1]

    def licence_state(self, node: Node) -> Any:
        return self.answers[2]


@pytest.mark.parametrize(
    ("answers", "codes"),
    [
        (("approved", "approved", "approved"), set()),
        (("unapproved", "approved", "approved"), {"component_unapproved"}),
        (("approved", "unapproved", "approved"), {"image_unapproved"}),
        (("approved", "approved", "unapproved"), {"licence_unapproved"}),
        (("approved", "approved", "unknown"), {"licence_unknown"}),
        (("unknown", "unknown", "approved"), {"component_unknown", "image_unknown"}),
        # an unrecognised answer is treated as unknown (fail closed)
        (("approved", "yes!", None), {"image_unknown", "licence_unknown"}),
    ],
)
def test_approval_lookup_answers(answers: tuple[Any, Any, Any], codes: set[str]) -> None:
    report = report_for(base_data(), _Lookup(*answers))
    assert set(report.codes) == codes


def test_static_lookup_known_but_unapproved_and_licences() -> None:
    lookup = StaticApprovalLookup(
        known_components=["nginx-target"],
        images=[("vendor-ips", "9.1")],
        known_images=[("suricata", "7.0")],
        licence_required=["vendor-ips"],
    )
    report = report_for(base_data(), lookup)
    assert set(report.codes) == {"component_unapproved", "image_unapproved", "licence_unapproved"}
    assert report.with_code("licence_unapproved")[0].nodes == ("ips",)
    licensed = StaticApprovalLookup(
        components=["nginx-target"],
        images=[("vendor-ips", "9.1"), ("suricata", "7.0")],
        licence_required=["vendor-ips"],
        licences_approved=["vendor-ips"],
    )
    assert report_for(base_data(), licensed).diagnostics == ()
    assert lookup.component_state("nope") is ApprovalState.UNKNOWN


# ------------------------------------------------------------- unparsed input


def test_validate_data_turns_structural_errors_into_diagnostics() -> None:
    data = base_data()
    data["links"][0]["endpoints"] = ["gen:p9", "ips:in"]
    report = validate_data(data, APPROVALS)
    assert report.codes == ("dangling_link_endpoint",)
    assert report.topology_hash is None and report.has_errors


def test_validate_data_schema_and_yaml_errors() -> None:
    data = base_data()
    data["nodes"][0]["type"] = "toaster"
    data["surprise"] = 1
    report = validate_data(data, APPROVALS)
    assert report.codes == ("schema_error",)
    assert len(report.diagnostics) >= 2  # unknown type also leaves the plane unresolved
    assert validate_data("nodes: [", APPROVALS).codes == ("yaml_syntax",)


def test_validate_data_accepts_yaml_text() -> None:
    from cyberrange.domain import Topology

    text = Topology.parse(base_data()).to_yaml()
    report = TopologyValidator(APPROVALS).validate_data(text)
    assert report.diagnostics == () and report.topology_hash is not None
