"""T66 (carried from T57 review item 1 / T56 carry B second half):
the compiler emits ``access.grant.issue`` and ``access.grant.revoke`` steps carrying the
instance's ``vpn_gateway`` connection reference, ordered ahead of workload and network removal,
and executable through ``WireGuardGatewayAdapter``."""

from __future__ import annotations

import pytest

from cyberrange.access.testing import FakeKeyProvider
from cyberrange.access_gateway import (
    SimulatedGateway,
    WireGuardGatewayAdapter,
    gateway_manifest,
)
from cyberrange.adapters import AdapterRegistry, ConnectionRef, ProbeTarget
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import (
    AccessAddressSpace,
    CompilationError,
    PlanStage,
    TeardownStage,
    TopologyCompiler,
)
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    FixedClock,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    RangeState,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
    Topology,
    VpnProtocol,
)
from cyberrange.inventory import (
    AllocationService,
    InventoryStore,
    NoApprovalRequired,
    ReservationService,
)
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    WorkflowEngine,
)

from .conftest import QUOTAS, StoreFactory, inventory_of, mock_site, window
from .topologies import approved

GATEWAY_REF = ConnectionRef(
    connection_id="con_wg0001",
    connection_type="vpn_gateway",
    secret_version=2,
)


def _sandbox_topology() -> Topology:
    return Topology(
        name="vpn-sandbox",
        tenant="tenant-a",
        nodes=(
            Node(
                id="jump-1",
                type="jump_host",
                role="jump_host",
                image=ImageRef(name="jump", version="1.0"),
                placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
                ports=(Port(id="eth0", type=PortType.DATA, address="10.10.0.10/24"),),
            ),
            Node(
                id="seg-1",
                type="network",
                role="forwarding",
                ports=(Port(id="p0", type=PortType.DATA),),
            ),
        ),
        links=(Link(id="l1", type="l2_segment", endpoints=("jump-1:eth0", "seg-1:p0")),),
    )


def _grant(principal: str, *targets: str) -> AccessGrantSpec:
    return AccessGrantSpec(
        principal=principal,
        role=Role.TRAINEE,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=targets or ("seg-1",),
    )


class _AllowAllPocGuard:
    def refuses(self, reservation_id: str) -> bool:
        return False


def _gateway_stack(store: InventoryStore):
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    site_dict = mock_site(
        "lab-wg",
        adapter_families=["compute", "network", "physical_lab", "telemetry", "access"],
    )
    inventory = inventory_of(site_dict)
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=QUOTAS,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=audit
    )
    space = AccessAddressSpace(
        inventory=inventory, allocations=allocations, reservations=reservations
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    provider = MockProvider(site="lab-wg", ids=ids)
    mock_adapters = build_mock_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    for adapter in mock_adapters.adapters:
        registry.register(adapter.manifest, adapter, site="lab-wg")

    gateway = SimulatedGateway(clock=clock)
    keys = FakeKeyProvider()

    def resolve_target(ref: ConnectionRef, tenant: str, new_launch: bool) -> ProbeTarget:
        assert ref == GATEWAY_REF
        assert tenant == "tenant-a"
        return ProbeTarget(
            ref=ref,
            endpoint="wg.lab.internal:8443",
            settings={"interface": "wg0", "client_pool": "10.99.0.0/28"},
            credential=lambda: "wg-agent-token",
        )

    wg_adapter = WireGuardGatewayAdapter(
        provider=MockProvider(site="lab-wg", ids=ids),
        manifest=approve_manifest(gateway_manifest(), clock, ids),
        clock=clock,
        ids=ids,
        audit=audit,
        keys=keys,
        matrix_context=space.matrix_context,
        targets=resolve_target,
        clients=lambda _target: gateway,
        health_gateway=gateway,
        management_prefixes=space.pool_management_prefixes("lab-wg"),
        tenant_prefixes=space.pool_tenant_prefixes("lab-wg"),
    )
    registry.register(wg_adapter.manifest, wg_adapter, site="lab-wg")

    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    wf_store = InMemoryWorkflowStore()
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
    return compiler, lifecycle, gateway, wg_adapter, provider, reservations, allocations


def test_compiler_emits_access_grant_steps_with_vpn_gateway_connection_and_provisions_peers(
    store_factory: StoreFactory,
) -> None:
    compiler, lifecycle, gateway, wg_adapter, provider, reservations, allocations = _gateway_stack(
        store_factory()
    )
    revision = approved(_sandbox_topology())
    compiled = compiler.compile(
        revision,
        window=window(),
        actor="trainer-1",
        access_grants=[_grant("trainee-2", "seg-1"), _grant("trainee-1", "jump-1", "seg-1")],
        vpn_gateway=GATEWAY_REF,
    )
    plan = compiled.plan
    assert dict(plan.connections) == {"vpn_gateway": GATEWAY_REF}

    issue_steps = [s for s in plan.steps if s.operation == "access.grant.issue"]
    assert {s.target for s in issue_steps} == {"trainee-1", "trainee-2"}
    for step in issue_steps:
        assert step.stage is PlanStage.ACCESS_AND_TOOLS
        assert step.compensation == "access.grant.revoke"
        assert dict(step.connections) == {"vpn_gateway": GATEWAY_REF}
        assert step.request.parameters["routes"]

    revoke_steps = [s for s in plan.teardown.steps if s.operation == "access.grant.revoke"]
    assert {s.target for s in revoke_steps} == {"trainee-1", "trainee-2"}
    revoke_ids = {s.id for s in revoke_steps}
    for step in revoke_steps:
        assert step.stage is TeardownStage.REVOKE_ACCESS
        assert dict(step.connections) == {"vpn_gateway": GATEWAY_REF}
    for tstep in plan.teardown.steps:
        if tstep.stage in (TeardownStage.REMOVE_WORKLOADS, TeardownStage.RELEASE_NETWORKS):
            assert revoke_ids <= set(tstep.depends_on)

    # Drive full provision -> active peers on gateway -> teardown -> empty gateway & provider
    provisioned = lifecycle.provision(plan, actor="trainer-1")
    assert provisioned.state is RangeState.ACTIVE
    peers = gateway.list_peers()
    assert len(peers) == 2
    assert {p.label.rsplit(":", 1)[-1] for p in peers} == {"trainee-1", "trainee-2"}

    torn = lifecycle.teardown(provisioned.range.id, actor="trainer-1")
    assert torn.state is RangeState.ARCHIVED
    assert gateway.list_peers() == ()
    assert wg_adapter.provider_inventory() == ()
    assert provider.inventory(owned_only=True) == ()
    assert allocations.list() == ()
    assert reservations.get(compiled.reservation.id).state.value == "released"


def test_vpn_gateway_grants_rejected_before_reservation_when_site_has_no_access_adapter(
    store_factory: StoreFactory,
) -> None:
    from .conftest import make_env

    env = make_env(store_factory())
    revision = approved(_sandbox_topology())
    with pytest.raises(CompilationError) as exc_info:
        env.compiler.compile(
            revision,
            window=window(),
            actor="trainer-1",
            access_grants=[_grant("trainee-1", "seg-1")],
            vpn_gateway=GATEWAY_REF,
        )
    assert exc_info.value.code == "unsupported_operation"
    assert env.reservations.list() == ()
    assert env.allocations.list(include_released=True) == ()


def test_mismatched_vpn_gateway_connection_type_fails_closed(
    store_factory: StoreFactory,
) -> None:
    from .conftest import make_env

    env = make_env(store_factory())
    bad_ref = ConnectionRef(connection_id="con_vc0001", connection_type="vcenter")
    with pytest.raises(CompilationError) as exc_info:
        env.compiler.compile(
            approved(_sandbox_topology()),
            window=window(),
            actor="trainer-1",
            vpn_gateway=bad_ref,
        )
    assert exc_info.value.code == "connection_type_mismatch"
    assert env.reservations.list() == ()
