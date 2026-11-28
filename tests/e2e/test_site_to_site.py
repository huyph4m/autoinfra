"""T23 end to end: a live-fire POC topology with an external enclave.

It is validated by the real T04 validator, compiled against a mock site with the T08 access
adapter registered, provisioned through the T13 lifecycle (tunnel and routes created by the
plan's ``access.*`` steps), its tunnel validated by the T08 site-to-site service, and torn
down in the mandated order, leaving no access, tunnel, route or allocation.

Acceptance 3: the site-to-site e2e test passes, and the teardown record from T08 verifies.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.access import (
    TEARDOWN_ORDER,
    AccessService,
    DnsMode,
    DnsPolicy,
    GatewaySettings,
    GrantStatus,
    InMemoryAccessStore,
    InMemoryTunnelBackend,
    ReservationAccessRevoker,
    RouteEntry,
    RouteMatrix,
    SimulatedAccessAdapter,
    SiteToSiteService,
    TunnelState,
    access_manifest,
)
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import (
    AccessAddressSpace,
    CompileResult,
    PlanStage,
    RouteMatrixRequest,
    TeardownStage,
    TopologyCompiler,
)
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessGrantSpec,
    AccessKind,
    FixedClock,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    QuotaRequest,
    RangeState,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
    TimeWindow,
    Topology,
    TransportProtocol,
    VpnProtocol,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    NoApprovalRequired,
    ReservationService,
    ReservationState,
    SqliteInventoryStore,
    StaticQuotaLimits,
)
from cyberrange.topology import (
    RevisionStatus,
    StaticApprovalLookup,
    TopologyRevision,
    validate_topology,
)
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    SqliteWorkflowStore,
    WorkflowEngine,
    WorkflowStatus,
)

from .poc_guard_stub import AllowAllPocGuardForTests

BASE = DEFAULT_EPOCH + timedelta(days=1)
WINDOW = TimeWindow(start=BASE, end=BASE + timedelta(hours=4))
TENANT = "tenant-a"
SITE = "poc-lab"
GATEWAY = GatewaySettings(
    endpoint="vpn.lab.example:51820",
    server_public_key="FAKE-SERVER-PUBLIC-KEY",
    ca_ref="secret://fake/ca",
    tls_crypt_ref="secret://fake/tls-crypt",
)
REMOVAL_SUFFIXES = (".delete", ".release", ".detach", ".power_off", ".stop", ".unbind")


def poc_topology() -> Topology:
    """A vendor enclave reaching one application through a VPN gateway over a site-to-site
    link, with a declared remote prefix and an explicit egress allowance."""

    def vm(node_id: str, role: str, ports: tuple[Port, ...], type: str = "vm") -> Node:
        return Node(
            id=node_id,
            type=type,
            role=role,
            plane="lab_data",  # the gateway terminates the tunnel on the lab segment
            image=ImageRef(name="base", version="1.0"),
            placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
            ports=ports,
        )

    return Topology(
        name="live-fire-poc",
        tenant=TENANT,
        nodes=(
            vm(
                "vpn",
                "access_gateway",
                (Port(id="d0"), Port(id="t0", type=PortType.TUNNEL)),
                type="access_gateway",
            ),
            vm("app", "application", (Port(id="p0"),)),
            Node(id="lan", type="network", role="forwarding", ports=(Port(id="a"), Port(id="b"))),
            Node(
                id="vendor",
                type="external_enclave",
                role="external_enclave",
                ports=(Port(id="t0", type=PortType.TUNNEL),),
            ),
        ),
        links=(
            Link(id="l-vpn", type="l2_segment", endpoints=("lan:a", "vpn:d0")),
            Link(id="l-app", type="l2_segment", endpoints=("lan:b", "app:p0")),
            Link(
                id="l-s2s",
                type="encrypted_site_to_site",
                endpoints=("vpn:t0", "vendor:t0"),
                routes=({"destination": "198.51.100.0/24"},),
            ),
        ),
        egress={  # type: ignore[arg-type]
            "allow": [
                {
                    "id": "vendor-console",
                    "destination": "198.51.100.0/24",
                    "protocol": "tcp",
                    "ports": [443],
                    "source_node": "vpn",
                    "justification": "vendor console over the POC tunnel",
                }
            ]
        },
    )


def site_config() -> dict[str, Any]:
    return {
        "name": SITE,
        "provider": "mock",
        "isolation_tier": 5,
        "adapter_families": ["compute", "network", "physical_lab", "telemetry", "access"],
        "mock": {
            "capacity": {"vcpu": 64, "memory_mb": 262144, "storage_gb": 4000},
            "range_vlans": [{"first": 100, "last": 199}],
        },
        "network": {
            "ip_pools": [
                {
                    "name": "lab",
                    "prefix": "10.10.0.0/16",
                    "plane": "lab_data",
                    "shared": True,
                    "min_prefix_length": 24,
                    "max_prefix_length": 30,
                },
                {
                    "name": "mgmt",
                    "prefix": "10.20.0.0/20",
                    "plane": "management",
                    "shared": True,
                    "min_prefix_length": 24,
                    "max_prefix_length": 28,
                },
            ],
            "vxlan_vnis": [{"first": 10000, "last": 10999}],
            "vrf_limit": 32,
            "dns_zone": f"range.{SITE}.internal",
        },
    }


class EnclaveCharter:
    """The route-matrix source: stands in for an approved POC charter. The matrix names a
    /28 inside the subnet allocated to the lab segment."""

    def matrix_for(self, request: RouteMatrixRequest) -> RouteMatrix:
        inside = next(ipaddress.ip_network(request.range_prefixes[0]).subnets(new_prefix=28))
        return RouteMatrix(
            poc_id="poc_000001",
            tenant=request.topology.tenant,
            protocol=VpnProtocol.WIREGUARD,
            entries=(
                RouteEntry(
                    source_prefix="198.51.100.0/28",
                    destination_prefix=str(inside),
                    protocol=TransportProtocol.TCP,
                    ports=(443,),
                    bandwidth_mbps=50,
                    rate_limit_pps=10_000,
                ),
            ),
            dns=DnsPolicy(mode=DnsMode.NONE),
            mtu=1380,
            owner="range-team",
            remote_owner="partner-team",
            window=TimeWindow(
                start=request.window.start + timedelta(minutes=10),
                end=request.window.start + timedelta(hours=3),
            ),
            expires_at=request.window.start + timedelta(hours=3),
            stop_authority=("poc-owner",),
        )


@dataclass
class Poc:
    clock: FixedClock
    audit: RecordingAuditSink
    provider: MockProvider
    reservations: ReservationService
    allocations: AllocationService
    compiler: TopologyCompiler
    lifecycle: RangeLifecycleService
    space: AccessAddressSpace
    keys: FakeKeyProvider
    backend: InMemoryTunnelBackend
    access: AccessService
    s2s: SiteToSiteService
    revoker_calls: list[int]


class _RecordingRevoker:
    """The real :class:`ReservationAccessRevoker`, noting how many provider operations had
    run when it was called."""

    def __init__(self, inner: ReservationAccessRevoker, provider: MockProvider, log: list[int]):
        self._inner, self._provider, self._log = inner, provider, log

    def revoke(self, *, reservation_id: str, correlation_id: str, actor: str):  # type: ignore[no-untyped-def]
        self._log.append(len(self._provider.calls))
        return self._inner.revoke(
            reservation_id=reservation_id, correlation_id=correlation_id, actor=actor
        )


@pytest.fixture(params=["memory", "sqlite"])
def poc(request: pytest.FixtureRequest, tmp_path: Path) -> Poc:
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    inventory = Inventory.parse({"sites": [site_config()]})
    if request.param == "memory":
        inv_store: Any = InMemoryInventoryStore()
        wf_store: Any = InMemoryWorkflowStore()
    else:
        inv_store = SqliteInventoryStore(tmp_path / "inv.db")
        wf_store = SqliteWorkflowStore(tmp_path / "wf.db")
        request.addfinalizer(inv_store.close)
        request.addfinalizer(wf_store.close)
    quotas = StaticQuotaLimits(
        {
            TENANT: QuotaRequest(
                vcpu=1000, memory_mb=10_000_000, storage_gb=1_000_000, access_grants=20
            )
        }
    )
    reservations = ReservationService(
        inventory=inventory,
        store=inv_store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=quotas,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=inv_store, clock=clock, ids=ids, audit=audit
    )
    space = AccessAddressSpace(
        inventory=inventory, allocations=allocations, reservations=reservations
    )

    provider = MockProvider(site=SITE, ids=ids)
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    mock_site = build_mock_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    for adapter in mock_site.adapters:
        registry.register(adapter.manifest, adapter, site=SITE)
    log: list[str] = []
    keys = FakeKeyProvider(log)
    backend = InMemoryTunnelBackend(log)
    access_adapter = SimulatedAccessAdapter(
        provider=provider,
        manifest=approve_manifest(access_manifest(), clock, ids),
        clock=clock,
        ids=ids,
        audit=audit,
        keys=keys,
        matrix_context=space.matrix_context,
        management_prefixes=space.pool_management_prefixes(SITE),
        tenant_prefixes=space.pool_tenant_prefixes(SITE),
    )
    registry.register(access_adapter.manifest, access_adapter, site=SITE)

    store = InMemoryAccessStore()
    access = AccessService(
        store=store, keys=keys, gateway=GATEWAY, clock=clock, ids=ids, audit=audit
    )
    s2s = SiteToSiteService(
        store=store, keys=keys, backend=backend, clock=clock, ids=ids, audit=audit
    )
    revoker_calls: list[int] = []
    revoker = _RecordingRevoker(ReservationAccessRevoker(access, s2s), provider, revoker_calls)

    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
        route_matrices=EnclaveCharter(),
    )
    engine = WorkflowEngine(store=wf_store, registry=registry, clock=clock, ids=ids, audit=audit)
    lifecycle = RangeLifecycleService(
        poc_guard=AllowAllPocGuardForTests(),
        store=wf_store,
        engine=engine,
        registry=registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=audit,
        access_revoker=revoker,
        access_sweepers=(access, s2s),
    )
    return Poc(
        clock=clock,
        audit=audit,
        provider=provider,
        reservations=reservations,
        allocations=allocations,
        compiler=compiler,
        lifecycle=lifecycle,
        space=space,
        keys=keys,
        backend=backend,
        access=access,
        s2s=s2s,
        revoker_calls=revoker_calls,
    )


def approved_revision(topology: Topology) -> TopologyRevision:
    """Validate with the real T04 validator; the revision carries that report."""
    report = validate_topology(topology, StaticApprovalLookup(images=[("base", "1.0")]))
    assert report.ok, report.render()
    at = DEFAULT_EPOCH
    return TopologyRevision(
        id="rev_t23poc",
        topology_id="top_t23poc",
        tenant=topology.tenant,
        status=RevisionStatus.APPROVED,
        number=1,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=at,
        updated_at=at,
        decided_by="approver",
        decided_at=at,
        validation=report,
    )


def _is_removal(operation: str) -> bool:
    return operation.endswith(REMOVAL_SUFFIXES)


def test_live_fire_poc_provisions_validates_and_tears_down_in_order(poc: Poc) -> None:
    topology = poc_topology()
    compiled: CompileResult = poc.compiler.compile(
        approved_revision(topology), window=WINDOW, actor="alice"
    )
    plan = compiled.plan
    reservation_id = plan.reservation_id

    # -- compile: access steps and a teardown that revokes before removing -----------
    ops = [s.operation for s in plan.steps]
    assert "access.tunnel.create" in ops and "access.route.assign" in ops
    assert all(
        s.stage is PlanStage.ACCESS_AND_TOOLS
        for s in plan.steps
        if s.operation.startswith("access.")
    )
    revoke_ops = [
        s.operation for s in plan.teardown.steps if s.stage is TeardownStage.REVOKE_ACCESS
    ]
    assert revoke_ops == ["access.route.withdraw", "access.tunnel.delete"]

    # -- provision: the plan creates the tunnel and its exact route on the gateway ---
    provisioned = poc.lifecycle.provision(plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    assert provisioned.workflow.status is WorkflowStatus.SUCCEEDED
    assert provisioned.readiness is not None and provisioned.readiness.passed
    owned = poc.provider.inventory(reservation_id)
    kinds = {r.kind for r in owned}
    assert {"tunnel", "route", "vm", "segment"} <= kinds
    (adapter_tunnel,) = [r for r in owned if r.kind == "tunnel"]
    assert adapter_tunnel.attributes["default_action"] == "deny"
    assert adapter_tunnel.attributes["vrf"] == "vrf-poc_000001"
    adapter_key_id = str(adapter_tunnel.attributes["key_id"])
    assert poc.keys.exists(adapter_key_id)

    # -- the access services hold the same approved tunnel and a trainee grant -------
    poc.clock.set(BASE + timedelta(minutes=15))
    spec = AccessGrantSpec(
        principal="alice",
        role=Role.TRAINEE,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=("lan",),
    )
    scope = poc.space.scope(reservation_id, topology, client_pool="10.250.0.0/28").model_copy(
        update={"requested_grants": (spec,)}
    )
    grant = poc.access.issue_grant(scope, spec, actor="operator")
    tunnel_step = next(s for s in plan.steps if s.operation == "access.tunnel.create")
    matrix = RouteMatrix.parse(tunnel_step.request.parameters["route_matrix"])
    tunnel = poc.s2s.create_tunnel(scope, matrix, actor="poc-owner")
    report = poc.s2s.validate_tunnel(tunnel.id, actor="poc-owner")
    assert report.activated, report
    assert poc.s2s.get_tunnel(tunnel.id).state is TunnelState.ACTIVE
    assert poc.backend.advertised_routes(tunnel.id), "approved routes are advertised"
    assert poc.access.active_grants(reservation_id)

    # -- teardown: access first, then workloads and networks -------------------------
    calls_before = len(poc.provider.calls)
    torn = poc.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert torn.workflow.status is WorkflowStatus.SUCCEEDED
    assert torn.reservation_released is True

    # (a) the lifecycle revoked the access services' grants and tunnels before the plan ran
    assert poc.revoker_calls == [calls_before]
    # (b) inside the plan, route withdraw and tunnel delete precede every removal
    ops_after = [c.operation for c in poc.provider.calls[calls_before:]]
    assert ops_after.index("access.route.withdraw") < ops_after.index("access.tunnel.delete")
    assert "compute.workload.delete" in ops_after and "network.segment.delete" in ops_after
    assert ops_after.index("access.tunnel.delete") < ops_after.index("compute.workload.delete")
    assert ops_after.index("access.tunnel.delete") < ops_after.index("network.segment.delete")

    # -- nothing is left: no access, tunnel, route, key or allocation -----------------
    assert poc.access.get_grant(grant.id).status is GrantStatus.REVOKED
    assert poc.access.active_grants(reservation_id) == ()
    assert poc.s2s.get_tunnel(tunnel.id).state is TunnelState.CLOSED
    assert poc.backend.remaining_paths(tunnel.id) == ()
    assert poc.provider.inventory(reservation_id) == (), "no tunnel, route or workload remains"
    assert not poc.keys.exists(adapter_key_id)
    assert not poc.keys.exists(str(poc.s2s.get_tunnel(tunnel.id).key_id))
    assert poc.allocations.list(reservation_id=reservation_id) == ()
    assert poc.reservations.get(reservation_id).state is ReservationState.RELEASED
    assert torn.reconciliation.clean

    # -- the T08 teardown record verifies and shows the mandated order ----------------
    (record,) = poc.s2s.teardown_records(tunnel.id)
    assert record.complete and record.verify()
    assert [s.name for s in record.steps] == list(TEARDOWN_ORDER)
    assert record.residual_paths == ()
    actions = [e.action for e in poc.audit.events]
    assert actions.index("range.access.revoke") < actions.index("reservation.release")


def test_poc_without_a_matrix_source_does_not_compile(poc: Poc) -> None:
    """Fail closed end to end: the default compiler has no route-matrix source, and nothing
    is left reserved."""
    from cyberrange.compiler import CompilationError, MissingRouteMatrixSource

    compiler = TopologyCompiler(
        inventory=poc.compiler._inventory,
        reservations=poc.reservations,
        allocations=poc.allocations,
        registry=poc.compiler._registry,
        clock=poc.clock,
        ids=SequentialIdFactory(),
        audit=poc.audit,
        route_matrices=MissingRouteMatrixSource(),
    )
    with pytest.raises(CompilationError) as err:
        compiler.compile(approved_revision(poc_topology()), window=WINDOW, actor="alice")
    assert err.value.code == "route_matrix_unavailable"
    assert poc.reservations.list(state=ReservationState.HELD) == ()
    assert poc.allocations.list() == ()


# -- the plan-created tunnel alone (no hand-made service tunnel) ----------------------


def _provision_plan_tunnel_only(poc: Poc) -> tuple[Any, Any]:
    compiled = poc.compiler.compile(approved_revision(poc_topology()), window=WINDOW, actor="alice")
    provisioned = poc.lifecycle.provision(compiled.plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    kinds = {r.kind for r in poc.provider.inventory(compiled.plan.reservation_id)}
    assert {"tunnel", "route"} <= kinds
    return compiled.plan, provisioned.range


def _access_kinds(poc: Poc, reservation_id: str) -> set[str]:
    return {r.kind for r in poc.provider.inventory(reservation_id)} & {"tunnel", "route"}


def test_teardown_withdraws_the_plan_tunnel_before_any_removal(poc: Poc) -> None:
    plan, rng = _provision_plan_tunnel_only(poc)
    before = len(poc.provider.calls)

    torn = poc.lifecycle.teardown(rng.id, actor="operator")

    assert torn.state is RangeState.ARCHIVED
    ops = [c.operation for c in poc.provider.calls[before:]]
    first_removal = min(
        i for i, o in enumerate(ops) if _is_removal(o) and not o.startswith("access.")
    )
    assert ops.index("access.route.withdraw") < ops.index("access.tunnel.delete") < first_removal
    assert poc.provider.inventory(plan.reservation_id) == ()
    assert poc.allocations.list(reservation_id=plan.reservation_id) == ()


def test_expiry_withdraws_the_plan_tunnel_before_the_reservation_expires(
    poc: Poc, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan, _ = _provision_plan_tunnel_only(poc)
    seen: list[tuple[set[str], int]] = []
    real = poc.reservations.expire_due

    def spy(**kwargs: Any):  # type: ignore[no-untyped-def]
        seen.append(
            (
                _access_kinds(poc, plan.reservation_id),
                len(poc.allocations.list(reservation_id=plan.reservation_id)),
            )
        )
        return real(**kwargs)

    monkeypatch.setattr(poc.reservations, "expire_due", spy)
    poc.clock.set(BASE + timedelta(hours=5))

    results = poc.lifecycle.expire_due(actor="system")

    assert [r.state for r in results] == [RangeState.ARCHIVED]
    (kinds, allocations) = seen[0]
    assert kinds == set(), "no tunnel or route exists when the addresses are freed"
    assert allocations > 0, "the addresses were still held when access was withdrawn"
    assert poc.provider.inventory(plan.reservation_id) == ()
    assert poc.reservations.get(plan.reservation_id).state is ReservationState.EXPIRED


@pytest.mark.parametrize("path", ["teardown", "expiry"])
def test_a_failing_plan_tunnel_delete_blocks_everything_and_retries(poc: Poc, path: str) -> None:
    from cyberrange.adapters.mock import FaultMode
    from cyberrange.workflow import WorkflowStateError

    plan, rng = _provision_plan_tunnel_only(poc)
    poc.provider.faults.inject(
        FaultMode.FAIL,
        operation="access.tunnel.delete",
        times=99,
        reservation_id=plan.reservation_id,
    )
    snapshot = poc.provider.snapshot()
    poc.clock.set(BASE + timedelta(hours=5))

    def run() -> Any:
        if path == "teardown":
            return poc.lifecycle.teardown(rng.id, actor="operator")
        return poc.lifecycle.expire_due(actor="system")

    with pytest.raises(WorkflowStateError) as err:
        run()

    assert err.value.code == "access_revocation_failed"
    assert poc.lifecycle.range_state(rng.id) is RangeState.TEARDOWN
    assert poc.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert poc.allocations.list(reservation_id=plan.reservation_id), "addresses still held"
    removed = [r for r in snapshot.values() if r.id not in poc.provider.snapshot()]
    assert {r.kind for r in removed} <= {"route"}, "only the withdrawn route went; no workload"
    assert "tunnel" in {r.kind for r in poc.provider.inventory(plan.reservation_id)}

    poc.provider.faults.clear()
    result = run()
    done = result if path == "teardown" else result[0]
    assert done.state is RangeState.ARCHIVED
    assert poc.provider.inventory(plan.reservation_id) == ()
    assert poc.allocations.list(reservation_id=plan.reservation_id) == ()
