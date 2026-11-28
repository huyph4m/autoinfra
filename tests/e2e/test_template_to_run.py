"""Template to run, end to end (T24; plan sections 4.1, 6.2, 7, 13).

For every shipped template this instantiates it, validates and approves the revision,
compiles it on the mock site, provisions it through the T13 lifecycle, resolves every
compatible shipped test case against it (no fallback, no override), runs each through the
T14 controller to a CLOSED, VALID run with a verified evidence package, and tears the range
down to an empty provider inventory with its allocations released.

"Compatible" is decided only by the resolver (T25): a case is compatible with an instance
when the resolver resolves it, with no fallback and no override. Every other shipped case
must be REJECTED (never substituted, never NEEDS_AUTHORING) with the stable code the
scenario predicts from the case's own data: ``control_class_mismatch`` when the instance
does not exercise the case's control class, else ``missing_role`` or
``missing_inspection_path`` when a logical role is absent, else ``target_os_mismatch`` when
no target runs an allowed operating system. The pinned table below records the verdicts.

One simulated provider is shared by the lifecycle and the stimulus adapters, as in
production. The run controller (T14) plants range-node rows for the nodes the lifecycle
provisioned and removes them when each run closes (T26), so the one provider ends empty.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.audit import InMemoryAuditStore
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DEFAULT_EPOCH,
    EvidenceValidity,
    FixedClock,
    Principal,
    QuotaRequest,
    RangeState,
    RecordingAuditSink,
    Role,
    RunState,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.evidence import InMemoryArtifactStore
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    NoApprovalRequired,
    ReservationService,
    ReservationState,
    StaticQuotaLimits,
    sample_inventory,
)
from cyberrange.policy import ApprovalService, InMemoryApprovalStore, PolicyEngine
from cyberrange.runs import (
    HmacSigner,
    InMemoryRunIdentityService,
    InMemoryRunStore,
    RecordingSourceIsolator,
    RunController,
    RunRequest,
    SimulatedRangeProbe,
)
from cyberrange.stimulus import build_stimulus_adapters
from cyberrange.testcases import (
    ResolutionStatus,
    ResolveRequest,
    StimulusResolver,
    load_default_catalog,
)
from cyberrange.testcases import TestCase as ShippedCase
from cyberrange.topology import (
    InMemoryRevisionStore,
    RevisionService,
    RevisionStatus,
    TopologyGraph,
)
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    WorkflowEngine,
    WorkflowStatus,
)

from .poc_guard_stub import AllowAllPocGuardForTests

TENANT = "tenant-a"
REQUESTER = Principal(id="trainer-1", tenant=TENANT, roles=(Role.TRAINER,))


@dataclass(frozen=True)
class Scenario:
    """One instantiation of a shipped template and the control classes it exercises."""

    id: str
    template: str
    variables: dict[str, Any]
    control_classes: frozenset[str]
    endpoint_os: str | None = None


SCENARIOS = [
    Scenario("inline-ips", "inline-dut", {}, frozenset({"ips"})),
    Scenario(
        "inline-ngfw-transparent",
        "inline-dut",
        {"dut_class": "ngfw", "dut_mode": "transparent"},
        frozenset({"firewall_ngfw"}),
    ),
    Scenario(
        "inline-ips-with-endpoint",
        "inline-dut",
        {"with_endpoint": True},
        frozenset({"ips"}),
        endpoint_os="linux",
    ),
    Scenario("passive-ids", "passive-ids", {}, frozenset({"ids"})),
    Scenario("dbfw-inline", "database-firewall", {}, frozenset({"database_firewall"})),
    Scenario(
        "dbfw-proxy",
        "database-firewall",
        {"deployment_mode": "proxy"},
        frozenset({"database_firewall"}),
    ),
    Scenario("edr-linux", "edr", {}, frozenset({"edr"}), endpoint_os="linux"),
    Scenario(
        "edr-windows",
        "edr",
        {"endpoint_os": "windows", "endpoint_count": 1},
        frozenset({"edr"}),
        endpoint_os="windows",
    ),
    Scenario("trainee-sandbox", "trainee-sandbox", {}, frozenset()),
]

SHIPPED = load_default_catalog(clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory())
ALL_CASES = sorted(r.test_case_id for r in SHIPPED.latest())


# ------------------------------------------------------------------------ the world


@dataclass
class Env:
    components: ComponentCatalog
    templates: TemplateCatalog
    clock: FixedClock
    ids: SequentialIdFactory
    site: str
    inventory: Inventory
    provider: MockProvider
    compiler: TopologyCompiler
    reservations: ReservationService
    allocations: AllocationService
    lifecycle: RangeLifecycleService
    workflow_store: InMemoryWorkflowStore
    compute: Any
    resolver: Any
    approvals: ApprovalService
    controller: RunController
    revisions: RevisionService


def build_env(tmp_path: Path) -> Env:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = InMemoryAuditStore()
    sink = RecordingAuditSink()
    components = ComponentCatalog.load_default()
    templates = TemplateCatalog.load_default(components)

    data = sample_inventory("mock").to_data()  # + the access pool the sandbox's access links need
    data["sites"][0]["network"]["ip_pools"].append(
        {
            "name": "access",
            "prefix": "10.82.0.0/16",
            "plane": "access",
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 29,
        }
    )
    inventory = Inventory.parse(data)
    site = inventory.sites[0].name

    # Workflow side: the mock provider adapters.
    provider = MockProvider(site=site, ids=ids)
    wf_registry = AdapterRegistry(clock=clock, ids=ids, audit=sink)
    mock_site = build_mock_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=sink,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    for adapter in mock_site.adapters:
        wf_registry.register(adapter.manifest, adapter, site=site)
    quotas = StaticQuotaLimits(
        {
            TENANT: QuotaRequest(
                vcpu=1000,
                memory_mb=10_000_000,
                storage_gb=1_000_000,
                physical_duts=20,
                generator_ports=20,
                licenses=20,
                access_grants=20,
            )
        }
    )
    store = InMemoryInventoryStore()
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=sink,
        quotas=quotas,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=sink
    )
    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=wf_registry,
        clock=clock,
        ids=ids,
        audit=sink,
    )
    workflow_store = InMemoryWorkflowStore()
    engine = WorkflowEngine(
        store=workflow_store, registry=wf_registry, clock=clock, ids=ids, audit=sink
    )
    lifecycle = RangeLifecycleService(
        poc_guard=AllowAllPocGuardForTests(),
        store=workflow_store,
        engine=engine,
        registry=wf_registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=sink,
    )

    # Run side: the four stimulus adapters on the same provider.
    stimulus = build_stimulus_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    st_registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in stimulus.adapters:
        st_registry.register(adapter.manifest, adapter, site=site)
    policy = PolicyEngine.default()
    approvals = ApprovalService(
        policy.bundle, InMemoryApprovalStore(), clock=clock, ids=ids, audit=audit
    )
    resolver = StimulusResolver(
        catalog=SHIPPED,
        registry=st_registry,
        policy=policy,
        clock=clock,
        ids=ids,
        approvals=components,  # the catalog is the approval lookup for the shipped images
        audit=audit,
    )
    compute = mock_site.compute
    controller = RunController(
        poc_guard=AllowAllPocGuardForTests(),
        store=InMemoryRunStore(),
        adapters=stimulus.adapters,
        catalog=SHIPPED,
        policy=policy,
        approvals=approvals,
        signer=HmacSigner.for_testing(),
        artifacts=InMemoryArtifactStore(clock=clock, ids=ids, audit=audit),
        audit=audit,
        probe=SimulatedRangeProbe(clock=clock, provider=provider, seed=11),
        identities=InMemoryRunIdentityService(),
        isolator=RecordingSourceIsolator(),
        provider=provider,
        clock=clock,
        ids=ids,
        package_root=tmp_path / "packages",
        workflow_store=workflow_store,
        snapshot_stores=(compute.receipt_store,),
        snapshot_inventory=lambda reservation: provider.inventory(reservation),
    )
    revisions = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=components,
        clock=clock,
        ids=ids,
        audit=sink,
    )
    return Env(
        components=components,
        templates=templates,
        clock=clock,
        ids=ids,
        site=site,
        inventory=inventory,
        provider=provider,
        compiler=compiler,
        reservations=reservations,
        allocations=allocations,
        lifecycle=lifecycle,
        workflow_store=workflow_store,
        compute=compute,
        resolver=resolver,
        approvals=approvals,
        controller=controller,
        revisions=revisions,
    )


def approver(role: Role) -> Principal:
    return Principal(id=f"approver-{role.value}", tenant=TENANT, roles=(role,))


def expected_rejection_code(case: ShippedCase, scenario: Scenario, roles: set[str]) -> str:
    """The code the resolver must give a case it does not resolve, predicted from the case's
    data and the instance (used only to check rejections, never to decide compatibility)."""
    if case.control_class.value not in scenario.control_classes:
        return "control_class_mismatch"
    if not {r.value for r in case.required_roles} <= roles:
        return "missing_role"
    return "target_os_mismatch"


def resolve_all(resolver: Any, revision: Any, site: str) -> dict[str, Any]:
    """The resolver's verdict for every shipped case against one approved revision."""
    return {
        rev.test_case_id: resolver.resolve(
            ResolveRequest(test_case_id=rev.test_case_id, topology_revision=revision, site=site)
        )
        for rev in SHIPPED.latest()
    }


def assert_verdicts(scenario: Scenario, roles: set[str], verdicts: dict[str, Any]) -> list[str]:
    """Every case is RESOLVED (plain) or REJECTED with the predicted code; returns the
    resolved ids, sorted."""
    resolved: list[str] = []
    for case_id, resolution in sorted(verdicts.items()):
        case = SHIPPED.get(case_id).test_case
        if resolution.status is ResolutionStatus.RESOLVED:
            plan = resolution.plan
            assert not plan.uses_fallback and not plan.uses_override, case_id
            resolved.append(case_id)
            continue
        assert resolution.status is ResolutionStatus.REJECTED, (scenario.id, case_id, resolution)
        assert resolution.plan is None
        codes = {r.code for r in resolution.rejections}
        wanted = expected_rejection_code(case, scenario, roles)
        accepted = {wanted} | ({"missing_inspection_path"} if wanted == "missing_role" else set())
        assert codes & accepted, (scenario.id, case_id, wanted, sorted(codes))
    return resolved


def run_case(env: Env, revision: Any, plan: Any, case: ShippedCase, range_id: str, key: str):
    """Request, approve and start one run; a snapshot-before technique is given the
    provisioning snapshot receipt of every endpoint (verified by the controller)."""
    snapshots: dict[str, str] = {}
    if any(q.snapshot_required for q in case.requirements):
        wanted = {n.id for n in revision.topology.nodes if n.role.value == "endpoint"}
        for receipt in env.compute.receipt_store.receipts(reservation_id=plan.reservation_id):
            if receipt.operation == "compute.workload.snapshot" and receipt.target in wanted:
                snapshots[receipt.target] = receipt.id
        assert set(snapshots) == wanted, "every endpoint has its provisioning snapshot receipt"
    request = RunRequest(
        idempotency_key=key,
        requested_by=REQUESTER,
        plan=plan.plan,
        topology_revision=revision,
        reservation_id=plan.reservation_id,
        site=env.site,
        seed=7,
        starts_at=env.clock.now(),
        range_id=range_id,
        snapshot_receipts=snapshots,
    )
    record = env.controller.request_run(request)
    decision = env.controller.approval_decision(record.id)
    assert decision is not None
    for role in decision.required_approver_roles:
        env.approvals.approve(
            record.approval_request_id,
            approver=approver(role),
            role=role,
            subject_hash=record.manifest.compute_hash(),
        )
    record = env.controller.refresh_approvals(record.id)
    return env.controller.start(record.id)


@dataclass
class Outcome:
    scenario: Scenario
    compatible: list[str]


@dataclass(frozen=True)
class _Plan:
    plan: Any
    reservation_id: str


def execute(env: Env, scenario: Scenario) -> Outcome:
    """The whole template-to-teardown flow for one scenario; asserts every step."""
    # 1. instantiate and validate the shipped template with the scenario's variables
    topology, report = env.templates.instantiate_validated(
        scenario.template, scenario.variables, tenant=TENANT
    )
    assert not report.errors, [e.code for e in report.errors]

    # 2. submit and approve the revision (T04 validation gates the approval)
    draft = env.revisions.submit(topology, actor="author")
    revision = env.revisions.approve(draft.id, actor="approver")
    assert revision.status is RevisionStatus.APPROVED

    # 3. compile on the mock site: reserve, place, allocate
    start = DEFAULT_EPOCH + timedelta(days=1)
    window = TimeWindow(start=start, end=start + timedelta(hours=4))
    compiled = env.compiler.compile(revision, window=window, actor="operator")
    reservation_id = compiled.plan.reservation_id
    assert compiled.reservation.is_held and compiled.allocations

    # 4. provision through the T13 lifecycle to Active
    provisioned = env.lifecycle.provision(compiled.plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    assert provisioned.workflow.status is WorkflowStatus.SUCCEEDED
    assert env.provider.inventory(reservation_id), "provisioning created resources"
    range_id = provisioned.range.id

    # 5. resolve every shipped case: the resolver alone decides which are compatible; the
    #    rest are rejected with the predicted code (never substituted)
    roles = {n.role.value for n in topology.nodes}
    verdicts = resolve_all(env.resolver, revision, env.site)
    compatible = assert_verdicts(scenario, roles, verdicts)
    plans = {case_id: _Plan(verdicts[case_id].plan, reservation_id) for case_id in compatible}

    # 6. run every compatible case to a CLOSED, VALID, hash-verified package
    for index, case_id in enumerate(compatible):
        case = SHIPPED.get(case_id).test_case
        record = run_case(env, revision, plans[case_id], case, range_id, f"run-{index}")
        assert record.state is RunState.CLOSED, (case_id, record.state, record.failures)
        assert record.end_condition is None and record.failures == (), case_id
        assert record.result.validity is EvidenceValidity.VALID, case_id
        assert record.result.package_verified, case_id
        # the run's engines and the target rows it planted are gone: only the lifecycle's
        # own resources remain, and no range_node row survives its run
        assert env.provider.inventory(reservation_id, kinds=["range_node"]) == (), case_id
        assert not {r.kind for r in env.provider.inventory(reservation_id)} & {"engine"}, case_id

    # 7. tear down: archived, released, nothing left at the provider, no live allocation
    torn = env.lifecycle.teardown(range_id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert torn.workflow.status is WorkflowStatus.SUCCEEDED
    assert torn.reservation_released is True
    assert torn.reconciliation.clean
    assert env.provider.inventory(reservation_id) == ()
    assert env.provider.inventory() == (), "the single shared provider ends empty"
    assert env.allocations.list(reservation_id=reservation_id) == ()
    assert env.reservations.get(reservation_id).state is ReservationState.RELEASED
    return Outcome(scenario, compatible)


# ------------------------------------------------------------------------------ tests


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_template_instantiates_resolves_runs_and_tears_down(
    tmp_path: Path, scenario: Scenario
) -> None:
    """T24 acceptance 2: template -> approved revision -> compile -> provision -> resolve ->
    run to CLOSED/VALID/verified -> teardown to an empty inventory and released allocations."""
    outcome = execute(build_env(tmp_path), scenario)
    if scenario.control_classes:
        assert outcome.compatible, f"{scenario.id}: no compatible case"
    else:
        assert outcome.compatible == []


def test_every_shipped_template_is_exercised() -> None:
    templates = {t.id for t in TemplateCatalog.load_default().templates()}
    assert {s.template for s in SCENARIOS} == templates


def _verdicts(scenario: Scenario) -> tuple[set[str], dict[str, Any]]:
    """Instantiate and approve the scenario's template and ask only the resolver."""
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    components = ComponentCatalog.load_default()
    topology, _ = TemplateCatalog.load_default(components).instantiate_validated(
        scenario.template, scenario.variables, tenant=TENANT
    )
    revisions = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=components,
        clock=clock,
        ids=ids,
        audit=RecordingAuditSink(),
    )
    revision = revisions.approve(revisions.submit(topology, actor="author").id, actor="approver")
    provider = MockProvider(site="mock-site", ids=ids)
    audit = InMemoryAuditStore()
    stimulus = build_stimulus_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in stimulus.adapters:
        registry.register(adapter.manifest, adapter, site="mock-site")
    resolver = StimulusResolver(
        catalog=SHIPPED,
        registry=registry,
        policy=PolicyEngine.default(),
        clock=clock,
        ids=ids,
        approvals=components,
        audit=audit,
    )
    return {n.role.value for n in topology.nodes}, resolve_all(resolver, revision, "mock-site")


def _compatible_cases(scenario: Scenario) -> set[str]:
    roles, verdicts = _verdicts(scenario)
    return set(assert_verdicts(scenario, roles, verdicts))


def test_every_shipped_test_case_is_compatible_with_an_instantiated_shipped_template() -> None:
    """T24 acceptance 1: each shipped case resolves on at least one instantiated shipped
    template, with no fallback or override (T25: decided by the resolver alone)."""
    covered: set[str] = set()
    for scenario in SCENARIOS:
        covered |= _compatible_cases(scenario)
    assert sorted(covered) == ALL_CASES


def test_database_firewall_cases_target_the_database_between_application_and_database() -> None:
    """T24 acceptance 3."""
    topology, _ = TemplateCatalog.load_default().instantiate_validated(
        "database-firewall", {}, tenant=TENANT
    )
    graph = TopologyGraph(topology)
    (app,) = [n for n in topology.nodes if n.role.value == "application"]
    (db,) = [n for n in topology.nodes if n.role.value == "database"]
    (dbfw,) = [n for n in topology.nodes if n.role.value == "inline_dut"]
    assert dbfw.control_class is not None and dbfw.control_class.value == "database_firewall"
    # the application reaches the database, and not once the firewall is removed
    assert db.id in graph.paths_from(app.id)
    assert db.id not in graph.paths_from(app.id, removed={dbfw.id})
    assert db.id not in graph.detour_paths_from(app.id, removed={dbfw.id})
    dbfw_cases = [
        r.test_case for r in SHIPPED.latest() if r.test_case.scenario_family == "database_firewall"
    ]
    assert len(dbfw_cases) >= 3
    for case in dbfw_cases:
        for req in case.requirements:
            assert req.destination_role.value == "database", case.id


EXPECTED_COMPATIBLE = {
    "inline-ips": ["tcs_ipsBaselineHttp", "tcs_ipsMalformedHeader", "tcs_ipsPcapReplay"],
    "inline-ngfw-transparent": ["tcs_ngfwAppidMix", "tcs_ngfwEnforcementBlock"],
    "inline-ips-with-endpoint": [
        "tcs_bundleIpsEdr",
        "tcs_ipsBaselineHttp",
        "tcs_ipsMalformedHeader",
        "tcs_ipsPcapReplay",
    ],
    "passive-ids": [
        "tcs_idsBaselineVisibility",
        "tcs_idsPcapReplayEnterprise",
        "tcs_idsScanDetection",
    ],
    "dbfw-inline": ["tcs_dbfwBaselineSql", "tcs_dbfwHighVolume", "tcs_dbfwInjectionVariation"],
    "dbfw-proxy": ["tcs_dbfwBaselineSql", "tcs_dbfwHighVolume", "tcs_dbfwInjectionVariation"],
    "edr-linux": [
        "tcs_edrAdversary",
        "tcs_edrAdversaryCredentialAccess",
        "tcs_edrDiscovery",
        "tcs_edrEndpointAction",
    ],
    "edr-windows": [
        "tcs_edrAdversary",
        "tcs_edrAdversaryCredentialAccess",
        "tcs_edrDiscovery",
        "tcs_edrEndpointAction",
        "tcs_edrPersistence",
    ],
    "trainee-sandbox": [],
}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
def test_compatible_cases_per_scenario_are_the_documented_table(scenario: Scenario) -> None:
    assert sorted(_compatible_cases(scenario)) == EXPECTED_COMPATIBLE[scenario.id]


def test_incompatible_pairs_are_rejected_with_the_right_codes() -> None:
    """T25 acceptance 1, 2 and 4: the resolver itself refuses wrong-control, missing-role and
    wrong-OS pairs, each with its own stable code, before any run."""
    by_scenario = {s.id: _verdicts(s)[1] for s in SCENARIOS}

    def codes(scenario_id: str, case_id: str) -> set[str]:
        resolution = by_scenario[scenario_id][case_id]
        assert resolution.status is ResolutionStatus.REJECTED, (scenario_id, case_id)
        return {r.code for r in resolution.rejections}

    # IDS and NGFW cases on an IPS range, and an IPS case on IDS and NGFW ranges
    assert "control_class_mismatch" in codes("inline-ips", "tcs_idsBaselineVisibility")
    assert "control_class_mismatch" in codes("inline-ips", "tcs_ngfwAppidMix")
    assert "control_class_mismatch" in codes("inline-ngfw-transparent", "tcs_ipsBaselineHttp")
    assert "control_class_mismatch" in codes("passive-ids", "tcs_ipsBaselineHttp")
    # a case for a control that is absent also lacks the roles its flows need
    dbfw_on_ips = codes("inline-ips", "tcs_dbfwBaselineSql")
    assert {"control_class_mismatch", "missing_role"} <= dbfw_on_ips
    # a Windows-only technique on a Linux-only target set
    assert codes("edr-linux", "tcs_edrPersistence") == {"target_os_mismatch"}
    assert by_scenario["edr-windows"]["tcs_edrPersistence"].status is ResolutionStatus.RESOLVED
