"""T66 (carried from T57 review item 2):
the workflow populates ``WorkloadContext.connections`` from the instance's scenario/plan,
replacing reliance on ``IacRealiser.default_connection`` across provision, day-two operations,
compensation and teardown (both in-memory and sqlite workflow stores)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.adapters import AdapterRegistry, ConnectionRef, ProbeTarget, WorkloadContext
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.catalog import DefinitionRegistry, InMemoryDefinitionStore
from cyberrange.catalog.vsphere_starters import (
    VSPHERE_VERSION,
    install_vsphere_starters,
    vsphere_starter_packages,
)
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    QuotaRequest,
    RangeState,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
    Topology,
)
from cyberrange.iac import InMemoryStateStore
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    NoApprovalRequired,
    ReservationService,
    StaticQuotaLimits,
    sample_inventory,
)
from cyberrange.policy.bundle import EgressSettings
from cyberrange.providers.esxi import FakeVSphereClient, build_esxi_adapters
from cyberrange.providers.esxi.compose import VcenterIac, compose_vcenter_iac
from cyberrange.topology import InMemoryRevisionStore, RevisionService
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    SqliteWorkflowStore,
    WorkflowEngine,
    WorkflowKind,
    WorkflowStore,
)

TENANT = "tenant-a"
SITE = "lab-east"
VCENTER_REF = ConnectionRef(
    connection_id="con_vc7777",
    connection_type="vcenter",
    secret_version=3,
)
QUOTAS = StaticQuotaLimits(
    {
        TENANT: QuotaRequest(
            vcpu=100,
            memory_mb=512_000,
            storage_gb=10_000,
            physical_duts=5,
            generator_ports=5,
            licenses=5,
            access_grants=10,
        )
    }
)


class _AllowAllPocGuard:
    def refuses(self, reservation_id: str) -> bool:
        return False


@pytest.fixture(params=["memory", "sqlite"])
def wf_store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[WorkflowStore]:
    if request.param == "memory":
        yield InMemoryWorkflowStore()
        return
    store = SqliteWorkflowStore(tmp_path / "wf.db")
    try:
        yield store
    finally:
        store.close()


def test_workflow_populates_context_connections_replacing_realiser_default_connection(
    wf_store: WorkflowStore,
) -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    inventory = sample_inventory("esxi")
    site_cfg = inventory.site(SITE).esxi
    assert site_cfg is not None

    client = FakeVSphereClient(site_cfg, site=SITE, ids=ids, templates=("app-server:2.1",))
    client.connect()
    esxi = build_esxi_adapters(
        client,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
        suspend=True,
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in esxi.adapters:
        registry.register(adapter.manifest, adapter, site=SITE)

    packages = vsphere_starter_packages("simulated")
    def_store = InMemoryDefinitionStore()
    def_registry = DefinitionRegistry(store=def_store, clock=clock, ids=ids, audit=audit)
    install_vsphere_starters(def_registry, "simulated")
    lookup = def_registry.lookup(tenant=TENANT)

    inv_store = InMemoryInventoryStore()
    reservations = ReservationService(
        inventory=inventory,
        store=inv_store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=QUOTAS,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=inv_store, clock=clock, ids=ids, audit=audit
    )

    seen_targets: list[tuple[ConnectionRef, str, bool]] = []

    def resolve_target(ref: ConnectionRef, tenant: str, new_launch: bool) -> ProbeTarget:
        seen_targets.append((ref, tenant, new_launch))
        return ProbeTarget(
            ref=ref,
            endpoint="vcenter-east.lab.internal",
            settings={"username": "svc-vcenter"},
            credential=lambda: "resolved-vcenter-secret",
        )

    states = InMemoryStateStore()
    # Explicitly leave VcenterIac.connection=None (so IacRealiser.default_connection is None!)
    wiring = VcenterIac(connection=None, states=states)

    def plan_of(reservation_id: str):
        found = wf_store.find_workflow(reservation_id=reservation_id, kind=WorkflowKind.PROVISION)
        return None if found is None else wf_store.load_plan(found.id)

    realiser = compose_vcenter_iac(
        wiring,
        site_adapters=esxi.adapters,
        client=client,
        definitions=def_store,
        plan_of=plan_of,
        approved_egress=lambda _rid: (),
        egress_settings=EgressSettings(),
        targets=resolve_target,
        clock=clock,
        ids=ids,
        audit=audit,
        states=states,
    )
    assert realiser._default is None  # no fallback default_connection configured

    # Compiler resolves the scenario/instance connection ID into VCENTER_REF on ExecutionPlan
    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
        definitions=def_registry.lookup,
        connection_resolver=lambda tenant, cid: (
            VCENTER_REF if (tenant, cid) == (TENANT, VCENTER_REF.connection_id) else None  # type: ignore[return-value]
        ),
    )

    pins = {p.manifest.id: p.manifest.pin() for p in packages}
    assert pins["vm"].version == VSPHERE_VERSION
    topo = Topology.parse(
        {
            "schema_version": 1,
            "name": "ctx-connections",
            "tenant": TENANT,
            "nodes": [
                {
                    "id": "box",
                    "type": "vm",
                    "role": "endpoint",
                    "definition": pins["vm"].to_data(),
                    "image": {"name": "app-server", "version": "2.1"},
                    "config": {"hostname": "box", "template": "app-server:2.1"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
                {
                    "id": "sw",
                    "type": "switch",
                    "role": "forwarding",
                    "definition": pins["switch"].to_data(),
                    "config": {"hostname": "sw"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
            ],
            "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["box:eth0", "sw:eth0"]}],
        }
    )
    from cyberrange.catalog import ChainedApprovalLookup, ComponentCatalog

    rev_service = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=ChainedApprovalLookup(ComponentCatalog.load_default(), lookup),
        definitions=def_registry.lookup,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    revision = rev_service.approve(rev_service.submit(topo, actor="author").id, actor="approver")

    start = clock.now() + timedelta(minutes=5)
    compiled = compiler.compile(
        revision,
        window=TimeWindow(start=start, end=start + timedelta(hours=2)),
        actor="operator",
        connection=VCENTER_REF.connection_id,
    )
    assert dict(compiled.plan.connections) == {"vcenter": VCENTER_REF}

    # Capture every WorkloadContext handed to adapters during provision, redeploy, and teardown
    observed_contexts: list[WorkloadContext] = []
    orig_execute = esxi.compute.execute

    def spy_execute(context: WorkloadContext, request):
        observed_contexts.append(context)
        return orig_execute(context, request)

    esxi.compute.execute = spy_execute  # type: ignore[method-assign]

    engine = WorkflowEngine(store=wf_store, registry=registry, clock=clock, ids=ids, audit=audit)
    lifecycle = RangeLifecycleService(
        store=wf_store,
        engine=engine,
        registry=registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=audit,
        poc_guard=_AllowAllPocGuard(),
    )

    provisioned = lifecycle.provision(compiled.plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    assert observed_contexts
    assert all(dict(ctx.connections) == {"vcenter": VCENTER_REF} for ctx in observed_contexts)
    # IacRealiser resolved VCENTER_REF with new_launch=True on apply (sw + box)
    assert (VCENTER_REF, TENANT, True) in seen_targets

    # Day-two operation (redeploy_node) runs via OperationRecord and still populates connections!
    observed_contexts.clear()
    seen_targets.clear()
    redeployed = lifecycle.redeploy_node(provisioned.range.id, "box", actor="operator")
    assert redeployed.state is RangeState.ACTIVE
    assert observed_contexts
    assert all(dict(ctx.connections) == {"vcenter": VCENTER_REF} for ctx in observed_contexts)
    assert (VCENTER_REF, TENANT, False) in seen_targets  # destroy old box
    assert (VCENTER_REF, TENANT, True) in seen_targets  # create new box

    # Teardown resolves VCENTER_REF with new_launch=False and leaves zero state
    observed_contexts.clear()
    seen_targets.clear()
    torn = lifecycle.teardown(provisioned.range.id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert all(dict(ctx.connections) == {"vcenter": VCENTER_REF} for ctx in observed_contexts)
    assert (VCENTER_REF, TENANT, False) in seen_targets
    assert states.keys(TENANT) == ()
