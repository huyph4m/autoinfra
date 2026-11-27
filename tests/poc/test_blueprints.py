"""Acceptance 2: each control-class special gate passes on a conforming topology and fails
on a violating one. Every gate is an executable check over the topology, the charter and
(for the runtime stages) what was observed."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from cyberrange.catalog import TemplateCatalog
from cyberrange.domain import (
    DEFAULT_EPOCH,
    ControlClass,
    DomainValidationError,
    Link,
    Node,
    Port,
    PortType,
    SecretRef,
    Topology,
)
from cyberrange.poc import (
    BLUEPRINTS,
    BusinessBaselineResult,
    BypassTest,
    BypassTestResult,
    DataHandling,
    DutAgreements,
    FailMode,
    GateContext,
    GateObservations,
    GateStage,
    PocScope,
    ScorecardDefinition,
    ScoreMeasure,
    StopAuthority,
    TopologyMode,
    blueprint_for,
    evaluate_gate,
)

from ._world import make_charter, runs_fixtures

NOW = DEFAULT_EPOCH + timedelta(minutes=5)


def topo(control: ControlClass) -> Topology:
    return runs_fixtures.range_topology(control)


def extend(
    topology: Topology,
    *,
    ports: dict[str, tuple[Port, ...]] | None = None,
    links: tuple[Link, ...] = (),
    **node_changes: dict,
) -> Topology:
    """``topology`` with extra ports on nodes, extra links, and per-node field changes."""
    nodes = []
    for node in topology.nodes:
        update: dict = dict(node_changes.get(node.id, {}))
        if ports and node.id in ports:
            update["ports"] = (*node.ports, *ports[node.id])
        nodes.append(node.evolve(**update) if update else node)
    return topology.evolve(nodes=tuple(nodes), links=(*topology.links, *links))


def gate(topology: Topology, charter, stage=GateStage.DESIGN, **observations):
    return evaluate_gate(GateContext(topology, charter, GateObservations(**observations)), stage)


def failed(result) -> set[str]:
    return set(result.failed_codes)


# -- the table ----------------------------------------------------------------------


def test_every_control_class_has_a_blueprint_with_its_plan_row() -> None:
    assert set(BLUEPRINTS) == set(ControlClass)
    for control, blueprint in BLUEPRINTS.items():
        assert blueprint.control_class is control
        assert blueprint.placement_pattern and blueprint.primary_measures
        assert blueprint.special_gate and blueprint.checks
        assert blueprint_for(control) is blueprint
    assert "no packet-forwarding dependency" in BLUEPRINTS[ControlClass.IDS].special_gate
    assert "fail-open or fail-closed" in BLUEPRINTS[ControlClass.IPS].special_gate
    assert "business baseline" in BLUEPRINTS[ControlClass.FIREWALL_NGFW].special_gate
    assert "Synthetic" in BLUEPRINTS[ControlClass.DATABASE_FIREWALL].special_gate
    assert "named range-owned endpoints" in BLUEPRINTS[ControlClass.EDR].special_gate


@pytest.mark.parametrize("control", list(ControlClass))
def test_conforming_topology_passes_the_design_gate(control: ControlClass) -> None:
    result = gate(topo(control), make_charter(control))
    assert result.passed, [(f.code, f.detail) for f in result.failures]
    assert result.control_class is control and len(result.findings) >= 5


@pytest.mark.parametrize("control", list(ControlClass))
def test_gate_with_no_dut_node_fails_closed(control: ControlClass) -> None:
    topology = topo(control)
    charter = make_charter(control)
    stripped = topology.evolve(
        nodes=tuple(
            n.evolve(control_class=None) if n.control_class is control else n
            for n in topology.nodes
        )
    )
    result = gate(stripped, charter)
    assert not result.passed
    assert "common.control_node_present" in failed(result)


def test_shipped_templates_pass_their_design_gates() -> None:
    catalog = TemplateCatalog.load_default()
    cases = {
        "passive-ids": (
            ControlClass.IDS,
            ("target",),
            ("ids",),
            TopologyMode.PASSIVE_TAP,
        ),
        "inline-dut": (ControlClass.IPS, ("target",), ("dut",), TopologyMode.INLINE_TRANSPARENT),
        "database-firewall": (
            ControlClass.DATABASE_FIREWALL,
            ("app", "db"),
            ("dbfw",),
            TopologyMode.INLINE_TRANSPARENT,
        ),
        "edr": (ControlClass.EDR, ("ep-1", "ep-2"), ("ep-1", "ep-2"), TopologyMode.AGENT),
    }
    for template, (control, targets, duts, mode) in cases.items():
        topology = catalog.instantiate(template, {}, tenant="tenant-a")
        charter = make_charter(
            control,
            topology_mode=mode,
            scope=PocScope(target_nodes=targets, dut_nodes=duts),
        )
        result = gate(topology, charter)
        assert result.passed, (template, [(f.code, f.detail) for f in result.failures])


# -- IDS: never in the forwarding path ------------------------------------------------


def test_ids_gate_fails_when_the_sensor_is_in_the_forwarding_path() -> None:
    sensor_ports = (Port(id="d0", type=PortType.DATA), Port(id="d1", type=PortType.DATA))
    inline = extend(
        topo(ControlClass.IDS),
        ports={
            "sensor": sensor_ports,
            "lan": (Port(id="x", type=PortType.DATA),),
            "wan": (Port(id="y", type=PortType.DATA),),
        },
        links=(
            Link(id="s1", type="inline_forwarding", endpoints=("lan:x", "sensor:d0")),
            Link(id="s2", type="inline_forwarding", endpoints=("sensor:d1", "wan:y")),
        ),
    )
    result = gate(inline, make_charter(ControlClass.IDS))
    assert not result.passed
    assert {"ids.no_forwarding_ports", "ids.no_forwarding_links"} <= failed(result)


def test_ids_gate_detects_a_forwarding_dependency_by_reachability() -> None:
    # gen -- sensor -- sink with the sensor the only path: removing it breaks the flow.
    nodes = (
        Node(
            id="gen",
            type="traffic_source",
            role="generator",
            range_owned=True,
            ports=(Port(id="g", type=PortType.DATA),),
        ),
        Node(
            id="sensor",
            type="sensor",
            role="passive_sensor",
            control_class="ids",
            ports=(Port(id="a", type=PortType.DATA), Port(id="b", type=PortType.DATA)),
        ),
        Node(
            id="sink",
            type="target_workload",
            role="traffic_sink",
            range_owned=True,
            ports=(Port(id="t", type=PortType.DATA),),
        ),
    )
    topology = Topology(
        name="dep",
        tenant="tenant-a",
        nodes=nodes,
        links=(
            Link(id="la", type="l2_segment", endpoints=("gen:g", "sensor:a")),
            Link(id="lb", type="l2_segment", endpoints=("sensor:b", "sink:t")),
        ),
        expected_flows=(
            {
                "id": "f",
                "source_role": "generator",
                "target_role": "traffic_sink",
                "required_inspection": "sensor",
            },
        ),
    )
    charter = make_charter(
        ControlClass.IDS, scope=PocScope(target_nodes=("sink",), dut_nodes=("sensor",))
    )
    assert "ids.no_forwarding_dependency" in failed(gate(topology, charter))


def test_ids_gate_without_expected_flows_cannot_rule_out_a_dependency() -> None:
    topology = topo(ControlClass.IDS).evolve(expected_flows=())
    result = gate(topology, make_charter(ControlClass.IDS))
    assert "ids.no_forwarding_dependency" in failed(result)


# -- IPS: inline, fail mode agreed, bypass tested ------------------------------------


def test_ips_gate_fails_when_a_bypass_path_exists() -> None:
    bypass = extend(
        topo(ControlClass.IPS),
        ports={
            "lan": (Port(id="x", type=PortType.DATA),),
            "wan": (Port(id="y", type=PortType.DATA),),
        },
        links=(Link(id="bp", type="l2_segment", endpoints=("lan:x", "wan:y")),),
    )
    result = gate(bypass, make_charter(ControlClass.IPS))
    assert "inline.dut_on_every_flow" in failed(result)
    assert gate(topo(ControlClass.IPS), make_charter(ControlClass.IPS)).passed


def test_ips_gate_needs_an_agreed_fail_mode_and_a_declared_bypass_test() -> None:
    topology = topo(ControlClass.IPS)
    none_agreed = make_charter(ControlClass.IPS, agreements=DutAgreements())
    assert {"ips.fail_mode_agreed", "ips.bypass_test_declared"} <= failed(
        gate(topology, none_agreed)
    )
    nobody = make_charter(
        ControlClass.IPS,
        agreements=DutAgreements(
            fail_mode=FailMode.FAIL_OPEN,
            bypass_test=BypassTest(
                path="p", induced_failure="power_loss", expected=FailMode.FAIL_OPEN
            ),
        ),
    )
    assert "ips.fail_mode_agreed" in failed(gate(topology, nobody))
    disagree = make_charter(
        ControlClass.IPS,
        agreements=DutAgreements(
            fail_mode=FailMode.FAIL_OPEN,
            agreed_by=("a",),
            bypass_test=BypassTest(
                path="p", induced_failure="power_loss", expected=FailMode.FAIL_CLOSED
            ),
        ),
    )
    assert "ips.bypass_test_declared" in failed(gate(topology, disagree))


def test_ips_enforcement_stage_checks_the_observed_bypass_test() -> None:
    topology, charter = topo(ControlClass.IPS), make_charter(ControlClass.IPS)

    def observed(forwarded: bool, **kw):
        return BypassTestResult(
            path=kw.get("path", "hw-bypass"),
            induced_failure="power_loss",
            traffic_forwarded_when_failed=forwarded,
            observed_at=NOW,
        )

    stage = GateStage.ENFORCEMENT
    assert "ips.bypass_test_observed" in failed(gate(topology, charter, stage))  # not run
    # fail-closed agreed, but traffic flowed: the DUT behaved fail-open
    wrong = gate(topology, charter, stage, bypass_test=observed(True))
    assert "ips.bypass_test_observed" in failed(wrong)
    other_path = gate(topology, charter, stage, bypass_test=observed(False, path="sw-bypass"))
    assert "ips.bypass_test_observed" in failed(other_path)
    assert gate(topology, charter, stage, bypass_test=observed(False)).passed
    # the design stage does not need the observation
    assert gate(topology, charter, GateStage.DESIGN).passed


# -- NGFW: business baseline before any negative stimulus ---------------------------


def test_ngfw_gate_requires_business_baseline_before_negative_stimulus() -> None:
    topology, charter = topo(ControlClass.FIREWALL_NGFW), make_charter(ControlClass.FIREWALL_NGFW)
    stage = GateStage.NEGATIVE_STIMULUS
    assert gate(topology, charter, GateStage.DESIGN).passed
    assert failed(gate(topology, charter, stage)) == {"ngfw.business_baseline_validated"}

    def baseline(flows, healthy=True):
        return BusinessBaselineResult(flows_validated=flows, healthy=healthy, observed_at=NOW)

    partial = gate(topology, charter, stage, business_baseline=baseline(("f1",)))
    assert "ngfw.business_baseline_validated" in failed(partial)
    unhealthy = gate(topology, charter, stage, business_baseline=baseline(("f1", "f2"), False))
    assert "ngfw.business_baseline_validated" in failed(unhealthy)
    assert gate(topology, charter, stage, business_baseline=baseline(("f1", "f2"))).passed


# -- database firewall: synthetic data, protected credentials -------------------------


def test_dbfw_gate_requires_synthetic_range_owned_database() -> None:
    charter = make_charter(ControlClass.DATABASE_FIREWALL)
    topology = topo(ControlClass.DATABASE_FIREWALL)
    assert gate(topology, charter).passed
    real_db = extend(topology, db={"range_owned": False})
    assert "dbfw.synthetic_database" in failed(gate(real_db, charter))
    no_db = topology.evolve(
        nodes=tuple(n for n in topology.nodes if n.id != "db"),
        links=tuple(link for link in topology.links if not link.touches("db")),
    )
    assert "dbfw.synthetic_database" in failed(gate(no_db, charter))


def test_dbfw_gate_requires_credentials_as_references_and_evidence_controls() -> None:
    topology = topo(ControlClass.DATABASE_FIREWALL)
    no_creds = make_charter(
        ControlClass.DATABASE_FIREWALL,
        data_handling=DataHandling(
            data_class="synthetic", evidence_retention_days=30, evidence_access=("evaluator-1",)
        ),
    )
    assert "dbfw.credentials_and_evidence_protected" in failed(gate(topology, no_creds))
    with_creds = make_charter(
        ControlClass.DATABASE_FIREWALL,
        data_handling=DataHandling(
            data_class="synthetic",
            evidence_retention_days=30,
            evidence_access=("evaluator-1",),
            credential_refs=(SecretRef(ref="secret://tenant-a/db/admin"),),
        ),
    )
    assert gate(topology, with_creds).passed
    # production data has no representation: sanitized needs a named attestor
    with pytest.raises(ValidationError):
        DataHandling(data_class="production", evidence_retention_days=1, evidence_access=("a",))
    with pytest.raises(DomainValidationError):
        make_charter(
            ControlClass.DATABASE_FIREWALL,
            data_handling=DataHandling(
                data_class="sanitized", evidence_retention_days=1, evidence_access=("a",)
            ),
        )


# -- EDR: named range-owned endpoints, non-destructive only ---------------------------


def test_edr_gate_only_named_range_owned_agent_endpoints() -> None:
    topology, charter = topo(ControlClass.EDR), make_charter(ControlClass.EDR)
    assert gate(topology, charter).passed
    not_owned = extend(topology, ep={"range_owned": False})
    assert "edr.named_range_owned_endpoints" in failed(gate(not_owned, charter))
    no_agent = extend(topology, ep={"control_class": None})
    assert "edr.named_range_owned_endpoints" in failed(gate(no_agent, charter))
    aimed_at_server = make_charter(
        ControlClass.EDR, scope=PocScope(target_nodes=("sink",), dut_nodes=("ep",))
    )
    assert "edr.named_range_owned_endpoints" in failed(gate(topology, aimed_at_server))
    missing = make_charter(
        ControlClass.EDR, scope=PocScope(target_nodes=("ghost",), dut_nodes=("ep",))
    )
    assert "edr.named_range_owned_endpoints" in failed(gate(topology, missing))


def test_edr_gate_requires_non_destructive_scope() -> None:
    charter = make_charter(
        ControlClass.EDR,
        scope=PocScope(target_nodes=("ep",), dut_nodes=("ep",), non_destructive_only=False),
    )
    assert failed(gate(topo(ControlClass.EDR), charter)) == {"edr.non_destructive_only"}


# -- generic ---------------------------------------------------------------------------


def test_scorecard_must_define_the_class_primary_measures() -> None:
    charter = make_charter(
        ControlClass.IPS,
        scorecard=ScorecardDefinition(version="v", measures=(ScoreMeasure.DETECTION_RATE,)),
    )
    result = gate(topo(ControlClass.IPS), charter)
    assert "common.scorecard_measures" in failed(result)


def test_topology_mode_must_be_realised_by_a_link() -> None:
    # IDS charter against a topology whose sensor has no mirror feed
    topology = topo(ControlClass.IDS)
    no_mirror = topology.evolve(
        links=tuple(link for link in topology.links if link.type.value != "tap_mirror")
    )
    result = gate(no_mirror, make_charter(ControlClass.IDS))
    assert "common.topology_mode_matches" in failed(result)
    # an IPS charter whose DUT has no inline link
    ips = topo(ControlClass.IPS)
    flat = ips.evolve(
        links=tuple(link for link in ips.links if link.type.value != "inline_forwarding")
    )
    assert "common.topology_mode_matches" in failed(gate(flat, make_charter(ControlClass.IPS)))


def test_scope_nodes_must_exist_and_be_range_owned() -> None:
    charter = make_charter(
        ControlClass.IPS, scope=PocScope(target_nodes=("db", "gen"), dut_nodes=("dut",))
    )
    assert "common.scope_targets_range_owned" in failed(gate(topo(ControlClass.IPS), charter))
    wrong_dut = make_charter(
        ControlClass.IPS, scope=PocScope(target_nodes=("db",), dut_nodes=("lan",))
    )
    assert "common.dut_nodes_valid" in failed(gate(topo(ControlClass.IPS), wrong_dut))


def test_gate_stages_are_cumulative_and_a_crashing_check_fails_closed() -> None:
    topology, charter = topo(ControlClass.IPS), make_charter(ControlClass.IPS)
    design = gate(topology, charter, GateStage.DESIGN)
    enforcement = gate(topology, charter, GateStage.ENFORCEMENT)
    assert {f.code for f in design.findings} < {f.code for f in enforcement.findings}
    assert StopAuthority(primary="a").names == ("a",)
    # a check that raises is a failed check, not an exception
    from cyberrange.poc import ControlBlueprint, GateCheck

    def boom(ctx):
        raise RuntimeError("x")

    bp = ControlBlueprint(
        control_class=ControlClass.IPS,
        placement_pattern="p",
        primary_measures=("m",),
        special_gate="g",
        scorecard_measures=(),
        checks=(GateCheck("x.boom", GateStage.DESIGN, "d", boom),),
    )
    result = bp.evaluate(GateContext(topology, charter))
    assert not result.passed and result.failed_codes == ("x.boom",)
