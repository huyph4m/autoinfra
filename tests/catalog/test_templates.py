"""Template engine: variables (AC1-AC4) and load-time schema (AC6)."""

from __future__ import annotations

import ipaddress
import json
from typing import Any

import pytest

from cyberrange.catalog import (
    CatalogLoadError,
    ComponentCatalog,
    TemplateCatalog,
    TemplateNotFoundError,
    VariableError,
)
from cyberrange.domain import LinkType, NodeRole, Topology
from cyberrange.topology import TopologyGraph, validate_topology

from .conftest import TENANT, boundary_case, boundary_params, template_data, template_yaml

SHIPPED = {"trainee-sandbox", "inline-dut", "passive-ids", "edr", "database-firewall"}


def test_the_mvp_templates_are_shipped(templates: TemplateCatalog) -> None:
    assert {t.id for t in templates.templates()} == SHIPPED
    gallery = templates.gallery()
    assert len(gallery) == len(SHIPPED)
    json.dumps(gallery)
    for entry in gallery:
        assert entry["display_name"] and entry["icon"] and entry["description"]
        assert entry["variables"]


# ---------------------------------------------------------------------- AC1


@pytest.mark.parametrize(("template_id", "case_id"), boundary_params())
def test_every_template_validates_clean_at_defaults_and_each_boundary(
    templates: TemplateCatalog, template_id: str, case_id: str
) -> None:
    topology, report = templates.instantiate_validated(
        template_id, boundary_case(template_id, case_id), tenant=TENANT
    )
    assert not report.errors, [(d.code, d.message) for d in report.errors]
    assert not report.diagnostics, [(d.code, d.message) for d in report.diagnostics]
    assert report.topology_hash == topology.compute_hash()


def test_inline_dut_every_class_and_mode_combination_validates(templates: TemplateCatalog) -> None:
    for dut_class in ("ips", "ngfw"):
        for mode in ("routed", "transparent"):
            _, report = templates.instantiate_validated(
                "inline-dut", {"dut_class": dut_class, "dut_mode": mode}, tenant=TENANT
            )
            assert not report.diagnostics, (dut_class, mode)


def test_all_variables_at_maximum_validate(templates: TemplateCatalog) -> None:
    for template in templates.templates():
        maxima = {name: spec.boundary_values()[-1] for name, spec in template.variables.items()}
        _, report = templates.instantiate_validated(template.id, maxima, tenant=TENANT)
        assert not report.diagnostics, template.id


def test_instantiation_is_deterministic_and_records_its_inputs(templates: TemplateCatalog) -> None:
    a = templates.instantiate("trainee-sandbox", {"cohort_size": 4}, tenant=TENANT)
    b = templates.instantiate("trainee-sandbox", {"cohort_size": 4}, tenant=TENANT)
    assert a.compute_hash() == b.compute_hash()
    assert a.variables["template"] == "trainee-sandbox"
    assert a.variables["cohort_size"] == 4
    assert a.variables["duration_minutes"] == 120
    assert a.tenant == TENANT


def test_every_shipped_node_uses_an_approved_catalog_component(
    templates: TemplateCatalog, components: ComponentCatalog
) -> None:
    for template in templates.templates():
        topology = templates.instantiate(template.id, tenant=TENANT)
        for node in topology.nodes:
            assert node.component is not None, (template.id, node.id)
            assert components.component(node.component).status.value == "approved"


# ---------------------------------------------------------------------- AC2


@pytest.mark.parametrize(
    ("variables", "code"),
    [
        ({"cohort_size": 0}, "variable_out_of_range"),
        ({"cohort_size": 21}, "variable_out_of_range"),
        ({"cohort_size": -1}, "variable_out_of_range"),
        ({"cohort_size": "3"}, "variable_type"),
        ({"cohort_size": 3.0}, "variable_type"),
        ({"cohort_size": True}, "variable_type"),
        ({"cohort_size": None}, "variable_type"),
        ({"duration_minutes": 29}, "variable_out_of_range"),
        ({"duration_minutes": 481}, "variable_out_of_range"),
        ({"port_speed_mbps": 500}, "variable_not_allowed"),
        ({"port_speed_mbps": 10001}, "variable_out_of_range"),
        ({"surprise": 1}, "variable_unknown"),
        ({"cohort_size": 2, "extra": "x"}, "variable_unknown"),
    ],
)
def test_bad_variables_are_rejected(
    templates: TemplateCatalog, variables: dict[str, Any], code: str
) -> None:
    with pytest.raises(VariableError) as err:
        templates.instantiate("trainee-sandbox", variables, tenant=TENANT)
    assert err.value.code == code


@pytest.mark.parametrize(
    ("variables", "code"),
    [
        ({"dut_mode": "bridge"}, "variable_not_allowed"),
        ({"dut_mode": 1}, "variable_type"),
        ({"dut_mode": None}, "variable_type"),
        ({"dut_class": "waf"}, "variable_not_allowed"),
        ({"traffic_scale_pct": 0}, "variable_out_of_range"),
        ({"traffic_scale_pct": 1001}, "variable_out_of_range"),
    ],
)
def test_bad_enum_and_scale_variables_are_rejected(
    templates: TemplateCatalog, variables: dict[str, Any], code: str
) -> None:
    with pytest.raises(VariableError) as err:
        templates.instantiate("inline-dut", variables, tenant=TENANT)
    assert err.value.code == code


def test_a_template_cannot_be_given_variables_it_does_not_declare(
    templates: TemplateCatalog,
) -> None:
    # dut_mode belongs to inline-dut; the sandbox does not declare it.
    with pytest.raises(VariableError) as err:
        templates.instantiate("trainee-sandbox", {"dut_mode": "routed"}, tenant=TENANT)
    assert err.value.code == "variable_unknown"
    assert err.value.details["unknown_count"] == 1
    assert "dut_mode" not in str(err.value.details["declared"])
    assert "dut_mode" not in str(err.value)


def test_rejected_values_are_not_echoed(templates: TemplateCatalog) -> None:
    with pytest.raises(VariableError) as err:
        templates.instantiate("inline-dut", {"dut_mode": "hunter2-secret"}, tenant=TENANT)
    assert "hunter2" not in str(err.value) + json.dumps(err.value.details)


def test_unknown_template(templates: TemplateCatalog) -> None:
    with pytest.raises(TemplateNotFoundError) as err:
        templates.instantiate("nope", tenant=TENANT)
    assert err.value.code == "template_not_found"


# ---------------------------------------------------------------------- AC3


@pytest.mark.parametrize("cohort", [1, 2, 7, 20])
def test_cohort_scaling_gives_isolated_segments_with_disjoint_addressing(
    templates: TemplateCatalog, cohort: int
) -> None:
    topology = templates.instantiate("trainee-sandbox", {"cohort_size": cohort}, tenant=TENANT)
    segments = [n for n in topology.nodes if n.id.startswith("seg-")]
    assert len(segments) == cohort
    assert len([n for n in topology.nodes if n.id.startswith("jump-")]) == cohort

    subnets: dict[int, ipaddress.IPv4Network] = {}
    for i in range(1, cohort + 1):
        own = {
            link.subnet
            for link in topology.links
            if link.subnet is not None and any(ep.node == f"seg-{i}" for ep in link.endpoints)
        }
        assert len(own) == 1, f"trainee {i} segment must have exactly one subnet"
        subnets[i] = own.pop()  # type: ignore[assignment]
    nets = list(subnets.values())
    for a in range(len(nets)):
        for b in range(a + 1, len(nets)):
            assert not nets[a].overlaps(nets[b]), (nets[a], nets[b])

    addresses = [p.address.ip for n in topology.nodes for p in n.ports if p.address is not None]
    assert len(addresses) == len(set(addresses))
    for i in range(1, cohort + 1):
        for node in topology.nodes:
            if node.id in (f"jump-{i}", f"ws-{i}", f"tgt-{i}"):
                (addr,) = [p.address for p in node.ports if p.address is not None]
                assert addr.ip in subnets[i]


def test_trainee_segments_do_not_connect_to_each_other(templates: TemplateCatalog) -> None:
    topology = templates.instantiate("trainee-sandbox", {"cohort_size": 5}, tenant=TENANT)
    graph = TopologyGraph(topology)
    for i in range(1, 6):
        reach = set(graph.paths_from(f"jump-{i}"))
        mine = {f"jump-{i}", f"seg-{i}", f"ws-{i}", f"tgt-{i}"}
        assert reach == mine, reach
    # No lab-data link touches two trainees' nodes.
    for link in topology.links:
        if link.plane.value == "lab_data":
            owners = {ep.node.rsplit("-", 1)[1] for ep in link.endpoints}
            assert len(owners) == 1


def test_cohort_size_one_is_a_valid_minimum(templates: TemplateCatalog) -> None:
    topology = templates.instantiate("trainee-sandbox", {"cohort_size": 1}, tenant=TENANT)
    assert len(topology.nodes_with_role(NodeRole.JUMP_HOST)) == 1


# ---------------------------------------------------------------------- AC4


@pytest.mark.parametrize("dut_class", ["ips", "ngfw"])
@pytest.mark.parametrize("mode", ["routed", "transparent"])
def test_inline_template_places_the_dut_on_every_source_target_path(
    templates: TemplateCatalog, dut_class: str, mode: str
) -> None:
    topology, report = templates.instantiate_validated(
        "inline-dut", {"dut_class": dut_class, "dut_mode": mode}, tenant=TENANT
    )
    assert not report.diagnostics
    graph = TopologyGraph(topology)
    (dut,) = topology.nodes_with_role(NodeRole.INLINE_DUT)
    (source,) = topology.nodes_with_role(NodeRole.GENERATOR)
    (target,) = topology.nodes_with_role(NodeRole.TRAFFIC_SINK)
    # The target is reachable, and not once the DUT is removed (even on the fail-closed
    # graph that treats every multi-homed node as forwarding).
    assert target.id in graph.paths_from(source.id)
    assert target.id not in graph.paths_from(source.id, removed={dut.id})
    assert target.id not in graph.detour_paths_from(source.id, removed={dut.id})
    forwarding = graph.forwarding_links(dut.id)
    assert len(forwarding) == 2
    assert {link.type for link in forwarding} == {LinkType.INLINE_FORWARDING}
    assert dut.config["mode"] == mode
    assert dut.control_class is not None
    assert dut.control_class.value == ("ips" if dut_class == "ips" else "firewall_ngfw")


def test_routed_and_transparent_modes_address_the_dut_differently(
    templates: TemplateCatalog,
) -> None:
    routed = templates.instantiate("inline-dut", {"dut_mode": "routed"}, tenant=TENANT)
    transparent = templates.instantiate("inline-dut", {"dut_mode": "transparent"}, tenant=TENANT)
    for topology, expect_addresses in ((routed, True), (transparent, False)):
        dut = topology.node("dut")
        addressed = [p.address is not None for p in dut.ports if p.id in ("in", "out")]
        assert all(addressed) is expect_addresses and any(addressed) is expect_addresses
    assert routed.link("l-gen-dut").subnet != routed.link("l-dut-target").subnet
    assert transparent.link("l-gen-dut").subnet == transparent.link("l-dut-target").subnet


def test_ids_template_attaches_the_sensor_by_mirror_only(templates: TemplateCatalog) -> None:
    topology, report = templates.instantiate_validated("passive-ids", tenant=TENANT)
    assert not report.diagnostics  # includes no sensor_* placement diagnostics
    graph = TopologyGraph(topology)
    (sensor,) = topology.nodes_with_role(NodeRole.PASSIVE_SENSOR)
    assert graph.forwarding_links(sensor.id) == []
    assert not graph.adjacency[sensor.id]  # on no lab-data path at all
    kinds = {link.type for link in graph.links_of[sensor.id]}
    assert kinds == {LinkType.TAP_MIRROR, LinkType.OOB_MANAGEMENT, LinkType.L2_SEGMENT}
    taps = [link for link in graph.links_of[sensor.id] if link.type == LinkType.TAP_MIRROR]
    assert len(taps) == 1
    assert taps[0].endpoints[1].node == sensor.id
    other_links = [link for link in graph.links_of[sensor.id] if link is not taps[0]]
    assert all(link.plane.value in ("management", "evidence") for link in other_links)
    assert graph.mirrored_by[sensor.id] == frozenset({"seg"})
    # The sensor is never between source and target.
    (source,) = topology.nodes_with_role(NodeRole.GENERATOR)
    (target,) = topology.nodes_with_role(NodeRole.TRAFFIC_SINK)
    path_nodes, _ = graph.trace(graph.paths_from(source.id), target.id)
    assert sensor.id not in path_nodes


def test_removing_the_tap_makes_the_ids_template_fail_validation(
    templates: TemplateCatalog, components: ComponentCatalog
) -> None:
    topology = templates.instantiate("passive-ids", tenant=TENANT)
    data = topology.to_data()
    data["links"] = [lk for lk in data["links"] if lk["id"] != "l-tap"]
    report = validate_topology(Topology.parse(data), components)
    assert {"sensor_without_mirror", "inspection_bypass"} & {d.code for d in report.diagnostics}


def test_database_firewall_is_on_the_app_to_database_path(templates: TemplateCatalog) -> None:
    for mode in ("inline", "proxy"):
        topology = templates.instantiate(
            "database-firewall", {"deployment_mode": mode}, tenant=TENANT
        )
        graph = TopologyGraph(topology)
        assert "db" in graph.paths_from("app")
        assert "db" not in graph.detour_paths_from("app", removed={"dbfw"})


def test_edr_endpoints_are_range_owned_and_scale(templates: TemplateCatalog) -> None:
    topology = templates.instantiate("edr", {"endpoint_count": 10}, tenant=TENANT)
    endpoints = [n for n in topology.nodes if n.id.startswith("ep-")]
    assert len(endpoints) == 10
    assert all(
        n.range_owned and n.control_class and n.control_class.value == "edr" for n in endpoints
    )


# ---------------------------------------------------------------------- AC6


def _load(components: ComponentCatalog, **files: str) -> TemplateCatalog:
    return TemplateCatalog.from_yaml_texts(components, files)


def test_a_minimal_template_loads_and_expands(components: ComponentCatalog) -> None:
    catalog = _load(components, **{"mini.yaml": template_yaml()})
    topology = catalog.instantiate("mini", {"count": 3}, tenant=TENANT)
    assert [n.id for n in topology.nodes] == ["vm-1", "vm-2", "vm-3"]


def _topology_override(**body: Any) -> dict[str, Any]:
    base = template_data()["topology"]
    return {**base, **body}


BAD_TEMPLATES: dict[str, tuple[str, str]] = {
    "syntax": ("topology: [", "yaml_syntax"),
    "not-a-mapping": ("- 1\n", "<document>"),
    "unknown-key": (template_yaml(surprise=1), "surprise"),
    "bad-schema-version": (template_yaml(schema_version=2), "unsupported_schema_version"),
    "prohibited": (template_yaml(safety_class="prohibited"), "prohibited_safety_class"),
    "bad-category": (template_yaml(category="nope"), "category"),
    "unbounded-integer": (
        template_yaml(variables={"count": {"type": "integer", "default": 1}}),
        "unbounded_integer",
    ),
    "default-out-of-range": (
        template_yaml(variables={"count": {"type": "integer", "min": 1, "max": 3, "default": 9}}),
        "default_out_of_range",
    ),
    "enum-without-allowed": (
        template_yaml(variables={"count": {"type": "enum", "default": "a"}}),
        "invalid_allowed",
    ),
    "unknown-placeholder": (
        template_yaml(
            topology=_topology_override(
                nodes=[{"id": "vm-{{nope}}", "component": "generic-vm", "ports": [{"id": "p0"}]}]
            )
        ),
        "unknown placeholder",
    ),
    "unknown-body-section": (
        template_yaml(topology=_topology_override(provisioning=[])),
        "unknown section",
    ),
    "repeat-count-not-a-variable": (
        template_yaml(
            topology=_topology_override(
                nodes=[
                    {
                        "item": {"id": "v{{i}}", "component": "generic-vm"},
                        "repeat": {"var": "i", "count": "flavour"},
                    }
                ]
            )
        ),
        "repeat count",
    ),
    "repeat-count-unbounded": (
        template_yaml(
            variables={"count": {"type": "integer", "min": 1, "max": 5000, "default": 1}}
        ),
        "max <= 250",
    ),
    "derived-bad-keys": (
        template_yaml(derived={"d": {"source": "flavour", "map": {"a": 1}}}),
        "map keys must be exactly",
    ),
    "derived-from-integer": (
        template_yaml(derived={"d": {"source": "count", "map": {"1": 1}}}),
        "must be an enum variable",
    ),
}


@pytest.mark.parametrize("name", sorted(BAD_TEMPLATES))
def test_malformed_template_fails_with_a_precise_error(
    components: ComponentCatalog, name: str
) -> None:
    text, fragment = BAD_TEMPLATES[name]
    with pytest.raises(CatalogLoadError) as err:
        _load(components, **{"bad.yaml": text})
    assert err.value.details["file"] == "bad.yaml"
    assert str(err.value).startswith("bad.yaml")
    assert fragment in str(err.value) + json.dumps(err.value.details["errors"])


BAD_BODIES: dict[str, tuple[dict[str, Any], str]] = {
    "unknown-component": (
        {"id": "a", "component": "no-such-component", "ports": [{"id": "p0"}]},
        "component_not_found",
    ),
    "no-component": ({"id": "a", "ports": [{"id": "p0"}]}, "template_component_missing"),
    "type-override": (
        {"id": "a", "component": "generic-vm", "type": "router"},
        "template_component_override",
    ),
    "image-override": (
        {
            "id": "a",
            "component": "generic-vm",
            "image": {"name": "evil", "version": "1"},
        },
        "template_component_override",
    ),
    "port-type-not-allowed": (
        {"id": "a", "component": "generic-vm", "ports": [{"id": "p0", "type": "mirror"}]},
        "template_port_type",
    ),
    "config-not-in-schema": (
        {"id": "a", "component": "generic-vm", "config": {"x": 1}},
        "config_field_unknown",
    ),
    "structurally-invalid": (
        {"id": "a", "component": "generic-vm", "ports": [{"id": "p0"}, {"id": "p0"}]},
        "template_topology_invalid",
    ),
}


@pytest.mark.parametrize("name", sorted(BAD_BODIES))
def test_template_that_does_not_instantiate_fails_at_load(
    components: ComponentCatalog, name: str
) -> None:
    node, code = BAD_BODIES[name]
    text = template_yaml(topology={"name": "Bad", "nodes": [node]})
    with pytest.raises(CatalogLoadError) as err:
        _load(components, **{"bad.yaml": text})
    assert err.value.details["file"] == "mini"
    assert code in json.dumps(err.value.details["errors"])


def test_duplicate_template_ids_are_rejected(components: ComponentCatalog) -> None:
    with pytest.raises(CatalogLoadError) as err:
        _load(components, **{"a.yaml": template_yaml(), "b.yaml": template_yaml()})
    assert err.value.code == "duplicate_template_id"


def test_template_cannot_carry_credentials_in_node_config(components: ComponentCatalog) -> None:
    text = template_yaml(
        topology={
            "name": "Bad",
            "nodes": [{"id": "a", "component": "generic-vm", "config": {"password": "hunter2"}}],
        }
    )
    with pytest.raises(CatalogLoadError) as err:
        _load(components, **{"bad.yaml": text})
    assert "config_field_unknown" in json.dumps(err.value.details["errors"])
    assert "hunter2" not in str(err.value) + json.dumps(err.value.details["errors"])
