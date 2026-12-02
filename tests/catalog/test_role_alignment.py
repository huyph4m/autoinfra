"""Components, templates and test-case roles agree (T24; plan sections 4.1, 6.2, 7).

The shipped test cases name logical roles (generator, traffic_sink, database, endpoint).
These tests pin that the shipped components carry those roles and that the shipped templates
declare the flows (with their required inspection) the cases need, so a case resolves on an
instantiated template (resolution and runs: tests/e2e/test_template_to_run.py).
"""

from __future__ import annotations

import pytest

from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler.planner import build_connectivity
from cyberrange.domain import NodeRole, Topology
from cyberrange.topology import TopologyGraph

from .conftest import TENANT, boundary_case, boundary_params


def _flows(topology: Topology) -> dict[str, tuple[str, str, str | None]]:
    return {
        f.id: (f.source_role.value, f.target_role.value, f.required_inspection)
        for f in topology.expected_flows
    }


def test_traffic_sink_component_has_the_traffic_sink_role(components: ComponentCatalog) -> None:
    sink = components.component("traffic-sink")
    assert sink.role is NodeRole.TRAFFIC_SINK
    assert sink.status.value == "approved"
    assert sink.node_type.value == "target_workload"
    assert [i.status.value for i in sink.images] == ["approved"]


def test_windows_edr_endpoint_component_is_an_approved_licensed_endpoint(
    components: ComponentCatalog,
) -> None:
    ep = components.component("edr-protected-windows-endpoint")
    assert ep.role is NodeRole.ENDPOINT
    assert ep.os == "windows"
    assert ep.control_class is not None and ep.control_class.value == "edr"
    assert ep.licence is not None and ep.licence.required


def test_inline_dut_template_sends_generator_traffic_to_a_traffic_sink(
    templates: TemplateCatalog,
) -> None:
    topology, report = templates.instantiate_validated("inline-dut", tenant=TENANT)
    assert not report.errors
    assert _flows(topology)["business-traffic"] == ("generator", "traffic_sink", "dut")
    (sink,) = topology.nodes_with_role(NodeRole.TRAFFIC_SINK)
    assert sink.range_owned
    assert not topology.nodes_with_role(NodeRole.ENDPOINT)  # none unless asked for


@pytest.mark.parametrize("mode", ["routed", "transparent"])
def test_inline_dut_with_endpoint_adds_a_range_owned_endpoint_behind_the_dut(
    templates: TemplateCatalog, mode: str
) -> None:
    topology, report = templates.instantiate_validated(
        "inline-dut", {"with_endpoint": True, "dut_mode": mode}, tenant=TENANT
    )
    assert not report.errors
    (endpoint,) = topology.nodes_with_role(NodeRole.ENDPOINT)
    (sink,) = topology.nodes_with_role(NodeRole.TRAFFIC_SINK)
    (source,) = topology.nodes_with_role(NodeRole.GENERATOR)
    (dut,) = topology.nodes_with_role(NodeRole.INLINE_DUT)
    assert endpoint.range_owned and endpoint.os == "linux"
    graph = TopologyGraph(topology)
    for node in (sink, endpoint):  # both reachable, neither without the DUT
        assert node.id in graph.paths_from(source.id)
        assert node.id not in graph.paths_from(source.id, removed={dut.id})
        assert node.id not in graph.detour_paths_from(source.id, removed={dut.id})


def test_with_endpoint_false_is_the_default_and_adds_nothing(templates: TemplateCatalog) -> None:
    plain = templates.instantiate("inline-dut", {}, tenant=TENANT)
    explicit = templates.instantiate("inline-dut", {"with_endpoint": False}, tenant=TENANT)
    assert plain.compute_hash() == explicit.compute_hash()
    ids = {n.id for n in plain.nodes}
    assert not {"seg", "ep"} & ids


def test_passive_ids_template_declares_a_flow_to_the_traffic_sink(
    templates: TemplateCatalog,
) -> None:
    topology, _ = templates.instantiate_validated("passive-ids", tenant=TENANT)
    assert _flows(topology)["business-traffic"] == ("generator", "traffic_sink", "ids")
    assert len(topology.nodes_with_role(NodeRole.TRAFFIC_SINK)) == 1


@pytest.mark.parametrize("mode", ["inline", "proxy"])
def test_database_firewall_template_puts_the_firewall_between_application_and_database(
    templates: TemplateCatalog, mode: str
) -> None:
    topology, report = templates.instantiate_validated(
        "database-firewall", {"deployment_mode": mode}, tenant=TENANT
    )
    assert not report.errors
    flows = _flows(topology)
    assert flows["client-to-database"] == ("generator", "database", "dbfw")
    assert flows["app-to-database"] == ("application", "database", "dbfw")
    (db,) = topology.nodes_with_role(NodeRole.DATABASE)
    (app,) = topology.nodes_with_role(NodeRole.APPLICATION)
    (client,) = topology.nodes_with_role(NodeRole.GENERATOR)
    (dbfw,) = topology.nodes_with_role(NodeRole.INLINE_DUT)
    assert db.range_owned
    graph = TopologyGraph(topology)
    for source in (app, client):
        assert db.id in graph.paths_from(source.id)
        assert db.id not in graph.paths_from(source.id, removed={dbfw.id})
        assert db.id not in graph.detour_paths_from(source.id, removed={dbfw.id})
    assert app.id in graph.paths_from(client.id)  # the client still reaches the application


@pytest.mark.parametrize(
    ("variables", "os", "component"),
    [
        ({}, "linux", "edr-protected-endpoint"),
        ({"endpoint_os": "windows"}, "windows", "edr-protected-windows-endpoint"),
    ],
)
def test_edr_template_endpoint_os_selects_the_endpoint_component(
    templates: TemplateCatalog, variables: dict, os: str, component: str
) -> None:
    topology, report = templates.instantiate_validated("edr", variables, tenant=TENANT)
    assert not report.errors
    endpoints = topology.nodes_with_role(NodeRole.ENDPOINT)
    assert endpoints and all(n.range_owned and n.os == os for n in endpoints)
    assert {n.component for n in endpoints} == {component}


def test_no_template_joins_hosts_across_an_inspection_node_on_one_management_switch(
    templates: TemplateCatalog,
) -> None:
    """The readiness gate (T13) fails a range whose hosts on opposite sides of an inspection
    node share a segment, management segments included, so the shipped templates keep such
    hosts on separate management switches (found by the template-to-run test)."""
    for template_id, case_id in boundary_params():
        variables = boundary_case(template_id, case_id)
        topology = templates.instantiate(template_id, variables, tenant=TENANT)
        shared = [
            p for p in build_connectivity(topology).prohibited if p.reason == "oob_no_forward"
        ]
        assert shared == [], (template_id, case_id, shared)
