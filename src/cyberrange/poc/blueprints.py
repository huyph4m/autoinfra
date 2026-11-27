"""Control-class blueprints and their executable special gates (plan §7 table, §10.4).

One :class:`ControlBlueprint` per control class maps the plan's table row (placement
pattern, primary measures, special gate) to code: the "special gate" column is a list of
:class:`GateCheck` functions, each an executable check over the topology, the approved
charter and (for the runtime stages) what was observed on the range. Each check returns a
:class:`GateFinding` with a stable ``code``; a gate passes only when every check that
applies to the stage passes. A check that cannot be evaluated (missing flows, missing
evidence) fails (CLAUDE.md invariant 1, fail closed).

Stages are cumulative: ``DESIGN`` (before provisioning), ``NEGATIVE_STIMULUS`` (before any
negative stimulus), ``ENFORCEMENT`` (before enforcement is enabled).

* **IDS** - never in the forwarding path: it has no data port or forwarding link, and the
  reachability between every expected flow's sources and targets is identical with and
  without the sensor.
* **IPS** - inline on every protected flow with no bypass path in the topology; fail-open
  or fail-closed is agreed in the charter, a POC-specific bypass test is declared, and
  before enforcement the observed bypass-test result matches the agreed behaviour.
* **NGFW** - inline with no bypass; the business baseline traffic is validated (observed)
  before any negative stimulus.
* **Database firewall** - synthetic or attested-sanitized data only, range-owned database
  nodes, credentials held as secret references, evidence retention and access defined.
* **EDR** - only named range-owned endpoints running the agent, only non-destructive
  behaviour.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import IntEnum

from pydantic import Field

from cyberrange.domain import (
    ControlClass,
    DomainModel,
    LinkType,
    Name,
    Node,
    NodeRole,
    NodeType,
    Plane,
    PortType,
    Topology,
    UtcDatetime,
)
from cyberrange.poc.models import DataClass, FailMode, PocCharter, ScoreMeasure, TopologyMode


class GateStage(IntEnum):
    """When a check applies. Stages are cumulative (a later stage includes earlier ones)."""

    DESIGN = 1
    NEGATIVE_STIMULUS = 2
    ENFORCEMENT = 3


class BypassTestResult(DomainModel):
    """The observed outcome of the agreed bypass test (recorded from the range)."""

    path: Name
    induced_failure: Name
    traffic_forwarded_when_failed: bool
    observed_at: UtcDatetime

    @property
    def observed_mode(self) -> FailMode:
        return FailMode.FAIL_OPEN if self.traffic_forwarded_when_failed else FailMode.FAIL_CLOSED


class BusinessBaselineResult(DomainModel):
    """The observed validation of the business baseline traffic (NGFW gate)."""

    flows_validated: tuple[Name, ...]
    healthy: bool
    observed_at: UtcDatetime


class GateObservations(DomainModel):
    """What was observed on the range that the runtime checks need."""

    bypass_test: BypassTestResult | None = None
    business_baseline: BusinessBaselineResult | None = None


class GateFinding(DomainModel):
    """The result of one check."""

    code: str
    stage: GateStage
    passed: bool
    detail: str


class GateResult(DomainModel):
    """The result of a gate at a stage: passed only if every applicable check passed."""

    control_class: ControlClass
    stage: GateStage
    findings: tuple[GateFinding, ...] = Field(min_length=1)

    @property
    def passed(self) -> bool:
        return all(f.passed for f in self.findings)

    @property
    def failures(self) -> tuple[GateFinding, ...]:
        return tuple(f for f in self.findings if not f.passed)

    @property
    def failed_codes(self) -> tuple[str, ...]:
        return tuple(f.code for f in self.failures)


@dataclass(frozen=True)
class GateContext:
    """Everything a check may look at."""

    topology: Topology
    charter: PocCharter
    observations: GateObservations = field(default_factory=GateObservations)


CheckFn = Callable[[GateContext], tuple[bool, str]]


@dataclass(frozen=True)
class GateCheck:
    """One executable check of a special gate."""

    code: str
    stage: GateStage
    description: str
    run: CheckFn


@dataclass(frozen=True)
class ControlBlueprint:
    """A plan §7 table row: placement pattern, primary measures and the special gate."""

    control_class: ControlClass
    placement_pattern: str
    primary_measures: tuple[str, ...]
    special_gate: str
    """The plan's wording of the special gate."""
    scorecard_measures: tuple[ScoreMeasure, ...]
    """Scorecard measures a charter for this class must define."""
    checks: tuple[GateCheck, ...]

    def evaluate(self, context: GateContext, stage: GateStage = GateStage.DESIGN) -> GateResult:
        """Run every check up to ``stage``; never raises for a failing check."""
        findings: list[GateFinding] = []
        for check in self.checks:
            if check.stage > stage:
                continue
            try:
                passed, detail = check.run(context)
            except Exception as exc:  # a check that cannot be evaluated fails closed
                passed, detail = False, f"the check could not be evaluated: {type(exc).__name__}"
            findings.append(
                GateFinding(code=check.code, stage=check.stage, passed=passed, detail=detail)
            )
        return GateResult(control_class=self.control_class, stage=stage, findings=tuple(findings))


# -- topology graph helpers -----------------------------------------------------------

_FORWARDING_TYPES = frozenset(
    {
        LinkType.L2_SEGMENT,
        LinkType.ROUTED,
        LinkType.INLINE_FORWARDING,
        LinkType.ENCRYPTED_SITE_TO_SITE,
    }
)
_FORWARDING_PLANES = frozenset({Plane.LAB_DATA, Plane.ACCESS, Plane.EXTERNAL_POC})
_FORWARDING_ROLES = frozenset({NodeRole.FORWARDING})


def forwarding_adjacency(topology: Topology) -> dict[str, set[str]]:
    """Node adjacency over the lab-data forwarding links only (mirror, management,
    telemetry and evidence links never carry the flows under test)."""
    adjacency: dict[str, set[str]] = {n.id: set() for n in topology.nodes}
    for link in topology.links:
        if link.type not in _FORWARDING_TYPES or link.plane not in _FORWARDING_PLANES:
            continue
        a, b = (ep.node for ep in link.endpoints)
        adjacency[a].add(b)
        adjacency[b].add(a)
    return adjacency


def reachable(adjacency: dict[str, set[str]], start: str, *, without: frozenset[str]) -> set[str]:
    """Nodes reachable from ``start`` without passing through ``without``."""
    if start in without:
        return set()
    seen = {start}
    queue = deque([start])
    while queue:
        for nxt in sorted(adjacency.get(queue.popleft(), ())):
            if nxt not in seen and nxt not in without:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def flow_pairs(topology: Topology, *, inspected_by: str | None = None) -> list[tuple[str, str]]:
    """(source node, target node) pairs of the expected flows (all, or those that name
    ``inspected_by`` as their required inspection)."""
    pairs: list[tuple[str, str]] = []
    for flow in topology.expected_flows:
        if inspected_by is not None and flow.required_inspection != inspected_by:
            continue
        for src in topology.nodes_with_role(flow.source_role):
            for dst in topology.nodes_with_role(flow.target_role):
                if src.id != dst.id:
                    pairs.append((src.id, dst.id))
    return sorted(set(pairs))


def _control_nodes(topology: Topology, control: ControlClass) -> list[Node]:
    return [n for n in topology.nodes if n.control_class is control]


def _names(items: Iterable[str]) -> str:
    return ", ".join(sorted(items)) or "none"


# -- generic checks -------------------------------------------------------------------


def _control_node_present(ctx: GateContext) -> tuple[bool, str]:
    found = _control_nodes(ctx.topology, ctx.charter.control_class)
    if not found:
        return False, f"no node of control class {ctx.charter.control_class.value}"
    return True, f"control node(s): {_names(n.id for n in found)}"


def _dut_nodes_are_control_nodes(ctx: GateContext) -> tuple[bool, str]:
    control = ctx.charter.control_class
    bad = []
    for node_id in ctx.charter.scope.dut_nodes:
        try:
            node = ctx.topology.node(node_id)
        except Exception:
            bad.append(f"{node_id} (not in the topology)")
            continue
        if node.control_class is not control:
            bad.append(f"{node_id} (not a {control.value} node)")
    if bad:
        return False, f"charter DUT nodes are wrong: {_names(bad)}"
    return True, "every charter DUT node is a control node of the charter's class"


def _scope_targets_range_owned(ctx: GateContext) -> tuple[bool, str]:
    bad = []
    for node_id in ctx.charter.scope.target_nodes:
        try:
            node = ctx.topology.node(node_id)
        except Exception:
            bad.append(f"{node_id} (not in the topology)")
            continue
        if not node.range_owned:
            bad.append(f"{node_id} (not range-owned)")
    if bad:
        return False, f"scope targets must be named, range-owned nodes: {_names(bad)}"
    return True, "every scope target is a named range-owned node"


def _topology_mode_matches(ctx: GateContext) -> tuple[bool, str]:
    topo, mode = ctx.topology, ctx.charter.topology_mode
    duts = [topo.node(d) for d in ctx.charter.scope.dut_nodes if _has_node(topo, d)]
    if mode.is_inline:
        ok = any(
            link.type is LinkType.INLINE_FORWARDING and link.touches(d.id)
            for d in duts
            for link in topo.links
        )
        return ok, (
            "an inline forwarding link touches the DUT"
            if ok
            else f"mode {mode.value} but no inline forwarding link touches a DUT node"
        )
    if mode is TopologyMode.PASSIVE_TAP:
        ok = any(
            link.type is LinkType.TAP_MIRROR and link.touches(d.id)
            for d in duts
            for link in topo.links
        )
        return ok, (
            "a mirror link feeds the DUT"
            if ok
            else "mode passive_tap but no mirror link touches a DUT node"
        )
    return True, f"mode {mode.value} has no link requirement"


def _has_node(topology: Topology, node_id: str) -> bool:
    return any(n.id == node_id for n in topology.nodes)


def _scorecard_covers_measures(blueprint_measures: tuple[ScoreMeasure, ...]) -> CheckFn:
    def run(ctx: GateContext) -> tuple[bool, str]:
        missing = [m.value for m in blueprint_measures if m not in ctx.charter.scorecard.measures]
        if missing:
            return False, f"the charter scorecard lacks: {_names(missing)}"
        return True, "the charter scorecard defines the class's primary measures"

    return run


# -- IDS ------------------------------------------------------------------------------


def _sensors(ctx: GateContext) -> list[Node]:
    return [
        n
        for n in _control_nodes(ctx.topology, ControlClass.IDS)
        if n.id in ctx.charter.scope.dut_nodes
    ]


def _ids_no_forwarding_ports(ctx: GateContext) -> tuple[bool, str]:
    sensors = _sensors(ctx)
    if not sensors:
        return False, "no IDS sensor among the charter DUT nodes"
    bad = [
        s.id
        for s in sensors
        if s.role is not NodeRole.PASSIVE_SENSOR or any(p.type is PortType.DATA for p in s.ports)
    ]
    if bad:
        return False, f"sensor(s) with a forwarding role or a data port: {_names(bad)}"
    return True, "sensors are passive and have no data port"


def _ids_no_forwarding_links(ctx: GateContext) -> tuple[bool, str]:
    sensors = {s.id for s in _sensors(ctx)}
    bad = sorted(
        link.id
        for link in ctx.topology.links
        if any(link.touches(s) for s in sensors)
        and link.type in _FORWARDING_TYPES
        and link.plane in _FORWARDING_PLANES
    )
    if bad:
        return False, f"forwarding link(s) touch a sensor: {_names(bad)}"
    return True, "no forwarding link touches a sensor"


def _ids_reachability_unchanged(ctx: GateContext) -> tuple[bool, str]:
    sensors = frozenset(s.id for s in _sensors(ctx))
    pairs = flow_pairs(ctx.topology)
    if not pairs:
        return False, "the topology declares no expected flow, so no dependency can be ruled out"
    adjacency = forwarding_adjacency(ctx.topology)
    broken = []
    for src, dst in pairs:
        with_sensor = dst in reachable(adjacency, src, without=frozenset())
        without_sensor = dst in reachable(adjacency, src, without=sensors)
        if with_sensor and not without_sensor:
            broken.append(f"{src}->{dst}")
    if broken:
        return False, f"forwarding depends on the sensor for: {_names(broken)}"
    return True, "every flow reaches its target with the sensor removed"


# -- inline classes (IPS, NGFW, DB firewall) ----------------------------------------


def _inline_duts(ctx: GateContext) -> list[Node]:
    return [
        n
        for n in _control_nodes(ctx.topology, ctx.charter.control_class)
        if n.id in ctx.charter.scope.dut_nodes
    ]


def _inline_on_every_flow(ctx: GateContext) -> tuple[bool, str]:
    duts = _inline_duts(ctx)
    if not duts:
        return False, "no inline DUT among the charter DUT nodes"
    adjacency = forwarding_adjacency(ctx.topology)
    covered = 0
    bypass: list[str] = []
    for dut in duts:
        pairs = flow_pairs(ctx.topology, inspected_by=dut.id)
        for src, dst in pairs:
            covered += 1
            through = dst in reachable(adjacency, src, without=frozenset())
            around = dst in reachable(adjacency, src, without=frozenset({dut.id}))
            if not through:
                bypass.append(f"{src}->{dst} (no path at all)")
            elif around:
                bypass.append(f"{src}->{dst}")
    if covered == 0:
        return False, "no expected flow names the DUT as its required inspection"
    if bypass:
        return False, f"flow(s) can avoid the DUT: {_names(bypass)}"
    return True, f"all {covered} protected flow(s) traverse the DUT with no bypass path"


def _all_flows_to_protected_inspected(ctx: GateContext) -> tuple[bool, str]:
    """No expected flow into a protected target skips inspection by the DUT."""
    duts = {d.id for d in _inline_duts(ctx)}
    protected_roles = {
        flow.target_role for flow in ctx.topology.expected_flows if flow.required_inspection in duts
    }
    skipping = sorted(
        flow.id
        for flow in ctx.topology.expected_flows
        if flow.target_role in protected_roles
        and flow.source_role is NodeRole.GENERATOR
        and flow.required_inspection not in duts
    )
    if skipping:
        return False, f"generator flow(s) to a protected role skip the DUT: {_names(skipping)}"
    return True, "every generator flow to a protected role names the DUT"


# -- IPS ------------------------------------------------------------------------------


def _ips_fail_mode_agreed(ctx: GateContext) -> tuple[bool, str]:
    agreements = ctx.charter.agreements
    if agreements.fail_mode is None:
        return False, "no fail-open or fail-closed behaviour is agreed in the charter"
    if not agreements.agreed_by:
        return False, "the agreed fail mode names nobody who agreed it"
    return True, f"{agreements.fail_mode.value} agreed by {_names(agreements.agreed_by)}"


def _ips_bypass_test_declared(ctx: GateContext) -> tuple[bool, str]:
    agreements = ctx.charter.agreements
    test = agreements.bypass_test
    if test is None:
        return False, "the charter declares no POC-specific bypass test"
    if agreements.fail_mode is None or test.expected is not agreements.fail_mode:
        return False, "the bypass test's expected behaviour differs from the agreed fail mode"
    return True, f"bypass test on {test.path} expects {test.expected.value}"


def _ips_bypass_test_observed(ctx: GateContext) -> tuple[bool, str]:
    test = ctx.charter.agreements.bypass_test
    observed = ctx.observations.bypass_test
    if test is None or ctx.charter.agreements.fail_mode is None:
        return False, "no declared bypass test to compare with"
    if observed is None:
        return False, "the bypass test has not been run"
    if observed.path != test.path or observed.induced_failure != test.induced_failure:
        return False, "the observed bypass test is not the declared one"
    if observed.observed_mode is not ctx.charter.agreements.fail_mode:
        return False, (
            f"the DUT behaved {observed.observed_mode.value}, agreed "
            f"{ctx.charter.agreements.fail_mode.value}"
        )
    return True, f"observed {observed.observed_mode.value} as agreed"


# -- NGFW -----------------------------------------------------------------------------


def _ngfw_business_baseline_declared(ctx: GateContext) -> tuple[bool, str]:
    inspected_by_dut = {
        f.id
        for f in ctx.topology.expected_flows
        if f.required_inspection in {d.id for d in _inline_duts(ctx)}
    }
    if not inspected_by_dut:
        return False, "no business flow through the firewall is declared to baseline"
    return True, f"business flow(s) to baseline: {_names(inspected_by_dut)}"


def _ngfw_business_baseline_observed(ctx: GateContext) -> tuple[bool, str]:
    observed = ctx.observations.business_baseline
    if observed is None:
        return False, "the business baseline has not been validated"
    if not observed.healthy:
        return False, "the business baseline traffic is not healthy"
    required = {
        f.id
        for f in ctx.topology.expected_flows
        if f.required_inspection in {d.id for d in _inline_duts(ctx)}
    }
    missing = sorted(required - set(observed.flows_validated))
    if missing:
        return False, f"business flow(s) not validated: {_names(missing)}"
    return True, f"business baseline validated for {_names(observed.flows_validated)}"


# -- database firewall ----------------------------------------------------------------


def _db_nodes(topology: Topology) -> list[Node]:
    return [n for n in topology.nodes if n.role is NodeRole.DATABASE or n.type is NodeType.DATABASE]


def _dbfw_synthetic_database(ctx: GateContext) -> tuple[bool, str]:
    dbs = _db_nodes(ctx.topology)
    if not dbs:
        return False, "the topology has no database node"
    bad = [d.id for d in dbs if not d.range_owned]
    if bad:
        return False, f"database node(s) not range-owned (synthetic only): {_names(bad)}"
    return True, "every database node is range-owned"


def _dbfw_data_class(ctx: GateContext) -> tuple[bool, str]:
    handling = ctx.charter.data_handling
    if handling.data_class is DataClass.SANITIZED and handling.sanitization_attested_by is None:
        return False, "sanitized data without a named attestor"
    return True, f"{handling.data_class.value} data only"


def _dbfw_credentials_protected(ctx: GateContext) -> tuple[bool, str]:
    handling = ctx.charter.data_handling
    if not handling.credential_refs:
        return False, "no database credential is held as a secret reference"
    if not handling.evidence_access:
        return False, "no evidence access list"
    return True, (
        f"{len(handling.credential_refs)} credential reference(s); evidence retained "
        f"{handling.evidence_retention_days} days for {_names(handling.evidence_access)}"
    )


# -- EDR ------------------------------------------------------------------------------


def _edr_named_endpoints(ctx: GateContext) -> tuple[bool, str]:
    topo = ctx.topology
    problems = []
    for node_id in ctx.charter.scope.target_nodes:
        if not _has_node(topo, node_id):
            problems.append(f"{node_id} (not in the topology)")
            continue
        node = topo.node(node_id)
        if node.type is not NodeType.ENDPOINT and node.role is not NodeRole.ENDPOINT:
            problems.append(f"{node_id} (not an endpoint)")
        elif node.control_class is not ControlClass.EDR:
            problems.append(f"{node_id} (no EDR agent)")
        elif not node.range_owned:
            problems.append(f"{node_id} (not range-owned)")
    if problems:
        return False, f"EDR targets must be named range-owned agent endpoints: {_names(problems)}"
    return True, f"EDR targets: {_names(ctx.charter.scope.target_nodes)}"


def _edr_non_destructive(ctx: GateContext) -> tuple[bool, str]:
    if not ctx.charter.scope.non_destructive_only:
        return False, "the charter does not restrict behaviour to non-destructive actions"
    return True, "only approved non-destructive behaviour"


# -- the blueprints -------------------------------------------------------------------


def _generic_checks(measures: tuple[ScoreMeasure, ...]) -> tuple[GateCheck, ...]:
    return (
        GateCheck(
            "common.control_node_present",
            GateStage.DESIGN,
            "The topology has a node of the charter's control class.",
            _control_node_present,
        ),
        GateCheck(
            "common.dut_nodes_valid",
            GateStage.DESIGN,
            "Every charter DUT node is a control node of the charter's class.",
            _dut_nodes_are_control_nodes,
        ),
        GateCheck(
            "common.scope_targets_range_owned",
            GateStage.DESIGN,
            "Every scope target is a named, range-owned node.",
            _scope_targets_range_owned,
        ),
        GateCheck(
            "common.topology_mode_matches",
            GateStage.DESIGN,
            "The topology realises the charter's placement mode.",
            _topology_mode_matches,
        ),
        GateCheck(
            "common.scorecard_measures",
            GateStage.DESIGN,
            "The charter scorecard defines the class's primary measures.",
            _scorecard_covers_measures(measures),
        ),
    )


_IDS_MEASURES = (
    ScoreMeasure.DETECTION_RATE,
    ScoreMeasure.ALERT_LATENCY_P95_MS,
    ScoreMeasure.FALSE_POSITIVES,
)
_IPS_MEASURES = (
    ScoreMeasure.DETECTION_RATE,
    ScoreMeasure.ENFORCEMENT_LATENCY_P95_MS,
    ScoreMeasure.PACKET_LOSS_RATIO,
    ScoreMeasure.TARGET_AVAILABILITY,
)
_NGFW_MEASURES = (
    ScoreMeasure.DETECTION_RATE,
    ScoreMeasure.ENFORCEMENT_LATENCY_P95_MS,
    ScoreMeasure.TARGET_AVAILABILITY,
)
_DBFW_MEASURES = (ScoreMeasure.DETECTION_RATE, ScoreMeasure.TARGET_AVAILABILITY)
_EDR_MEASURES = (ScoreMeasure.DETECTION_RATE, ScoreMeasure.ALERT_LATENCY_P95_MS)

_INLINE_FLOW_CHECKS = (
    GateCheck(
        "inline.dut_on_every_flow",
        GateStage.DESIGN,
        "The DUT is inline on every protected flow and no bypass path exists.",
        _inline_on_every_flow,
    ),
    GateCheck(
        "inline.no_uninspected_generator_flow",
        GateStage.DESIGN,
        "No generator flow to a protected role skips the DUT.",
        _all_flows_to_protected_inspected,
    ),
)

BLUEPRINTS: dict[ControlClass, ControlBlueprint] = {
    ControlClass.IDS: ControlBlueprint(
        control_class=ControlClass.IDS,
        placement_pattern=(
            "Passive TAP, SPAN, or virtual packet broker; never in the forwarding path."
        ),
        primary_measures=(
            "Detection coverage",
            "Alert latency",
            "Ground-truth correlation",
            "False positives",
        ),
        special_gate="Mechanically validate no packet-forwarding dependency exists.",
        scorecard_measures=_IDS_MEASURES,
        checks=(
            *_generic_checks(_IDS_MEASURES),
            GateCheck(
                "ids.no_forwarding_ports",
                GateStage.DESIGN,
                "The sensor is passive and has no data port.",
                _ids_no_forwarding_ports,
            ),
            GateCheck(
                "ids.no_forwarding_links",
                GateStage.DESIGN,
                "No forwarding link touches the sensor.",
                _ids_no_forwarding_links,
            ),
            GateCheck(
                "ids.no_forwarding_dependency",
                GateStage.DESIGN,
                "Every flow reaches its target identically with the sensor removed.",
                _ids_reachability_unchanged,
            ),
        ),
    ),
    ControlClass.IPS: ControlBlueprint(
        control_class=ControlClass.IPS,
        placement_pattern=(
            "Inline routed or transparent path between source and protected workload."
        ),
        primary_measures=(
            "Allow and block correctness",
            "Throughput",
            "Latency",
            "Loss",
            "Resilience",
            "Target availability",
        ),
        special_gate=(
            "Agree fail-open or fail-closed behavior and test the POC-specific bypass path."
        ),
        scorecard_measures=_IPS_MEASURES,
        checks=(
            *_generic_checks(_IPS_MEASURES),
            *_INLINE_FLOW_CHECKS,
            GateCheck(
                "ips.fail_mode_agreed",
                GateStage.DESIGN,
                "Fail-open or fail-closed behaviour is agreed in the charter.",
                _ips_fail_mode_agreed,
            ),
            GateCheck(
                "ips.bypass_test_declared",
                GateStage.DESIGN,
                "A POC-specific bypass test is declared and matches the agreed behaviour.",
                _ips_bypass_test_declared,
            ),
            GateCheck(
                "ips.bypass_test_observed",
                GateStage.ENFORCEMENT,
                "The bypass test ran and the DUT behaved as agreed.",
                _ips_bypass_test_observed,
            ),
        ),
    ),
    ControlClass.FIREWALL_NGFW: ControlBlueprint(
        control_class=ControlClass.FIREWALL_NGFW,
        placement_pattern="Inline north-south or segmented east-west policy path.",
        primary_measures=(
            "Policy hit accuracy",
            "Session establishment",
            "Application recognition",
            "Enforcement",
            "Logging",
        ),
        special_gate="Validate business baseline traffic before any negative stimulus.",
        scorecard_measures=_NGFW_MEASURES,
        checks=(
            *_generic_checks(_NGFW_MEASURES),
            *_INLINE_FLOW_CHECKS,
            GateCheck(
                "ngfw.business_baseline_declared",
                GateStage.DESIGN,
                "A business flow through the firewall exists to baseline.",
                _ngfw_business_baseline_declared,
            ),
            GateCheck(
                "ngfw.business_baseline_validated",
                GateStage.NEGATIVE_STIMULUS,
                "Business baseline traffic is validated before any negative stimulus.",
                _ngfw_business_baseline_observed,
            ),
        ),
    ),
    ControlClass.DATABASE_FIREWALL: ControlBlueprint(
        control_class=ControlClass.DATABASE_FIREWALL,
        placement_pattern=(
            "Proxy, inline, agent, or monitoring point between app and synthetic database."
        ),
        primary_measures=(
            "Query-policy decisions",
            "Session logs",
            "Transaction result",
            "Database performance",
        ),
        special_gate=(
            "Synthetic/sanitized data only; protect database credentials and retained evidence."
        ),
        scorecard_measures=_DBFW_MEASURES,
        checks=(
            *_generic_checks(_DBFW_MEASURES),
            GateCheck(
                "dbfw.synthetic_database",
                GateStage.DESIGN,
                "Every database node is range-owned (synthetic).",
                _dbfw_synthetic_database,
            ),
            GateCheck(
                "dbfw.data_class",
                GateStage.DESIGN,
                "Only synthetic or attested-sanitized data.",
                _dbfw_data_class,
            ),
            GateCheck(
                "dbfw.credentials_and_evidence_protected",
                GateStage.DESIGN,
                "Database credentials are secret references; evidence retention and access set.",
                _dbfw_credentials_protected,
            ),
        ),
    ),
    ControlClass.EDR: ControlBlueprint(
        control_class=ControlClass.EDR,
        placement_pattern=(
            "Agent on designated endpoint with controller and management in POC enclave."
        ),
        primary_measures=(
            "Technique coverage",
            "Event quality",
            "Response latency",
            "Containment behavior",
            "Endpoint usability",
        ),
        special_gate="Only approved non-destructive behavior on named range-owned endpoints.",
        scorecard_measures=_EDR_MEASURES,
        checks=(
            *_generic_checks(_EDR_MEASURES),
            GateCheck(
                "edr.named_range_owned_endpoints",
                GateStage.DESIGN,
                "Targets are named, range-owned endpoints running the agent.",
                _edr_named_endpoints,
            ),
            GateCheck(
                "edr.non_destructive_only",
                GateStage.DESIGN,
                "Only approved non-destructive behaviour is in scope.",
                _edr_non_destructive,
            ),
        ),
    ),
}


def blueprint_for(control_class: ControlClass) -> ControlBlueprint:
    """The blueprint of a control class (every class has one)."""
    return BLUEPRINTS[control_class]


def evaluate_gate(context: GateContext, stage: GateStage = GateStage.DESIGN) -> GateResult:
    """The special gate of the charter's control class at ``stage``."""
    return blueprint_for(context.charter.control_class).evaluate(context, stage)


__all__ = [
    "BLUEPRINTS",
    "BusinessBaselineResult",
    "BypassTestResult",
    "ControlBlueprint",
    "GateCheck",
    "GateContext",
    "GateFinding",
    "GateObservations",
    "GateResult",
    "GateStage",
    "blueprint_for",
    "evaluate_gate",
    "flow_pairs",
    "forwarding_adjacency",
    "reachable",
]
