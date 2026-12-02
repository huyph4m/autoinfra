"""Scenario 5 (plan 10.5): site-to-site VPN for a live-fire POC, fail-closed.

Built on the T23 composition (mock provider with the simulated access adapter, the site-to-site
service and the real compiler/lifecycle) because the API composition root does not register
the access adapter or a route-matrix source for ad-hoc topologies. The audit trail is a real
hash-chained store, so every test ends with ``assert_poc_clean`` (T18 acceptance 2).

Asserted from the scenario: the route matrix is exact (default routes, broad or management
prefixes and foreign space are refused and nothing is created), the remote reaches only the
approved ingress, an unexpected route or unapproved reachable path withdraws the routes
before anything else and pauses the tunnel, an emergency stop needs a named authority, and
teardown withdraws routes before revoking credentials, failing closed (firewall kept,
record incomplete, retry) when withdrawal fails.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.access import (
    TEARDOWN_ORDER,
    AccessService,
    GrantStatus,
    InMemoryAccessStore,
    InMemoryTunnelBackend,
    ReservationAccessRevoker,
    RouteMatrix,
    SimulatedAccessAdapter,
    SiteToSiteService,
    TunnelState,
    access_manifest,
)
from cyberrange.access.errors import (
    STOP_NOT_AUTHORISED,
    AccessDeniedError,
    TeardownIncompleteError,
)
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import FaultMode, MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.audit import InMemoryAuditStore
from cyberrange.compiler import AccessAddressSpace, TopologyCompiler
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    FixedClock,
    QuotaRequest,
    RangeState,
    Role,
    SequentialIdFactory,
    VpnProtocol,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    NoApprovalRequired,
    ReservationService,
    ReservationState,
    StaticQuotaLimits,
)
from cyberrange.topology import StaticApprovalLookup, validate_topology
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    WorkflowEngine,
    WorkflowStatus,
)

from .poc_guard_stub import AllowAllPocGuardForTests
from .test_site_to_site import (
    BASE,
    GATEWAY,
    SITE,
    TENANT,
    WINDOW,
    EnclaveCharter,
    approved_revision,
    poc_topology,
    site_config,
)

STOP_AUTHORITY = "poc-owner"


@dataclass
class Poc5:
    clock: FixedClock
    audit: InMemoryAuditStore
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


@pytest.fixture
def poc() -> Poc5:
    clock, ids, audit = FixedClock(), SequentialIdFactory(), InMemoryAuditStore()
    inventory = Inventory.parse({"sites": [site_config()]})
    store, wf_store = InMemoryInventoryStore(), InMemoryWorkflowStore()
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=StaticQuotaLimits(
            {
                TENANT: QuotaRequest(
                    vcpu=1000, memory_mb=10_000_000, storage_gb=1_000_000, access_grants=20
                )
            }
        ),
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=audit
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
    keys, backend = FakeKeyProvider(log), InMemoryTunnelBackend(log)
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
    access_store = InMemoryAccessStore()
    access = AccessService(
        store=access_store, keys=keys, gateway=GATEWAY, clock=clock, ids=ids, audit=audit
    )
    s2s = SiteToSiteService(
        store=access_store, keys=keys, backend=backend, clock=clock, ids=ids, audit=audit
    )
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
    lifecycle = RangeLifecycleService(
        poc_guard=AllowAllPocGuardForTests(),
        store=wf_store,
        engine=WorkflowEngine(store=wf_store, registry=registry, clock=clock, ids=ids, audit=audit),
        registry=registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=audit,
        access_revoker=ReservationAccessRevoker(access, s2s),
        access_sweepers=(access, s2s),
    )
    return Poc5(
        clock, audit, provider, reservations, allocations, compiler, lifecycle, space, keys,
        backend, access, s2s,
    )  # fmt: skip


def assert_poc_clean(poc: Poc5, reservation_id: str, *tunnel_ids: str) -> None:
    """Nothing left: no provider resource, allocation, grant, tunnel path or key; and the
    audit chain verifies."""
    assert poc.provider.inventory() == (), "provider inventory is not empty"
    assert poc.allocations.list() == (), "live allocations remain"
    assert poc.reservations.get(reservation_id).state is not ReservationState.HELD
    assert poc.access.active_grants(reservation_id) == ()
    assert poc.access.active_sessions(reservation_id) == ()
    for tunnel_id in tunnel_ids:
        assert poc.s2s.get_tunnel(tunnel_id).state is TunnelState.CLOSED
        assert poc.backend.remaining_paths(tunnel_id) == ()
    verification = poc.audit.verify_chain()
    assert verification.ok and verification.checked > 0, verification


@dataclass
class Live:
    reservation_id: str
    range_id: str
    scope: Any
    tunnel_id: str
    matrix: RouteMatrix
    approved: str  # the one approved destination prefix


def provision_only(poc: Poc5) -> tuple[Any, Any, Any]:
    """Step 2: compile with the charter's route matrix and provision the range (the plan's
    own access steps create the gateway-side tunnel, default-deny, in its own VRF)."""
    topology = poc_topology()
    compiled = poc.compiler.compile(approved_revision(topology), window=WINDOW, actor="alice")
    provisioned = poc.lifecycle.provision(compiled.plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    assert provisioned.workflow.status is WorkflowStatus.SUCCEEDED
    return topology, compiled, provisioned


def open_poc(poc: Poc5, *, activate: bool = True) -> Live:
    """Steps 2-4: provision, create the service tunnel from the plan's matrix, validate it,
    and (if asked) leave it active."""
    topology, compiled, provisioned = provision_only(poc)
    rid = compiled.plan.reservation_id
    poc.clock.set(BASE + timedelta(minutes=15))  # inside the matrix window
    spec = AccessGrantSpec(
        principal="alice",
        role=Role.TRAINEE,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=("lan",),
    )
    scope = poc.space.scope(rid, topology, client_pool="10.250.0.0/28").model_copy(
        update={"requested_grants": (spec,)}
    )
    step = next(s for s in compiled.plan.steps if s.operation == "access.tunnel.create")
    matrix = RouteMatrix.parse(step.request.parameters["route_matrix"])
    tunnel = poc.s2s.create_tunnel(scope, matrix, actor=STOP_AUTHORITY)
    if activate:
        report = poc.s2s.validate_tunnel(tunnel.id, actor=STOP_AUTHORITY)
        assert report.activated, report
    return Live(rid, provisioned.range.id, scope, tunnel.id, matrix, matrix.destination_prefixes[0])


# ---------------------------------------------------------------- step 1-2: the matrix


def test_a_broad_or_unsafe_matrix_is_refused_and_creates_nothing(poc: Poc5) -> None:
    topology, compiled, provisioned = provision_only(poc)
    rid = compiled.plan.reservation_id
    poc.clock.set(BASE + timedelta(minutes=15))
    scope = poc.space.scope(rid, topology, client_pool="10.250.0.0/28")
    step = next(s for s in compiled.plan.steps if s.operation == "access.tunnel.create")
    good = RouteMatrix.parse(step.request.parameters["route_matrix"])
    management = scope.management_prefixes[0]

    def with_entry(**changes: Any) -> RouteMatrix:
        data = good.to_data()
        data["entries"] = [{**data["entries"][0], **changes}]
        return RouteMatrix.parse(data)

    refusals = {
        "default route": with_entry(destination_prefix="0.0.0.0/0"),
        "default source": with_entry(source_prefix="0.0.0.0/0"),
        "broad range": with_entry(destination_prefix="10.0.0.0/8"),
        "management plane": with_entry(destination_prefix=management),
        "no ports": with_entry(ports=[]),
    }
    for label, matrix in refusals.items():
        with pytest.raises(Exception) as refused:
            poc.s2s.create_tunnel(scope, matrix, actor=STOP_AUTHORITY)
        assert getattr(refused.value, "code", None), label
    other_tenant = RouteMatrix.parse({**good.to_data(), "tenant": "tenant-b"})
    with pytest.raises(Exception) as foreign:
        poc.s2s.create_tunnel(scope, other_tenant, actor=STOP_AUTHORITY)
    assert getattr(foreign.value, "code", None)
    assert not [c for c in poc.backend.calls if c.startswith("dataplane.")], (
        "no dataplane operation ran for a refused matrix"
    )
    assert "access.violation" in {r.event.action for r in poc.audit.query()}
    assert poc.lifecycle.teardown(provisioned.range.id, actor="operator").state is (
        RangeState.ARCHIVED
    )
    assert_poc_clean(poc, rid)


def test_the_topology_policy_rejects_a_default_route_on_the_site_to_site_link() -> None:
    lookup = StaticApprovalLookup(images=[("base", "1.0")])
    for destination in ("0.0.0.0/0", "::/0"):  # broad prefixes are refused in the matrix
        data = poc_topology().to_data()
        for link in data["links"]:
            if link["type"] == "encrypted_site_to_site":
                link["routes"] = [{"destination": destination}]
        from cyberrange.domain import Topology

        report = validate_topology(Topology.parse(data), lookup)
        assert not report.ok, destination
        assert report.errors, destination


# ---------------------------------------------------------------- steps 3-6: the happy path


def test_the_remote_reaches_only_the_approved_ingress_and_teardown_withdraws_first(
    poc: Poc5,
) -> None:
    live = open_poc(poc)
    rid, tid = live.reservation_id, live.tunnel_id

    # step 2/3: its own VRF, default-deny firewall, validated before any route
    tunnel = poc.s2s.get_tunnel(tid)
    assert tunnel.state is TunnelState.ACTIVE and tunnel.vrf == "vrf-poc_000001"
    rules = poc.backend.firewall_rules(tid)
    assert (rules and rules[-1].action in ("deny", "drop")) or rules[-1].id.endswith("deny")
    # step 4: the remote reaches only the approved prefix: no management, tenant or default
    reachable = poc.backend.reachable_prefixes(tid)
    assert reachable == (live.approved,)
    management = [ipaddress.ip_network(p) for p in live.scope.management_prefixes]
    for prefix in reachable:
        net = ipaddress.ip_network(prefix)
        assert net.prefixlen > 0 and not any(net.overlaps(m) for m in management)
    # evidence collection stays out of band: no evidence-plane prefix is reachable
    for prefixes in live.scope.tenant_prefixes.values():
        for prefix in prefixes:
            assert prefix not in reachable or prefix == live.approved

    # a trainee grant exists alongside, and both are gone after teardown
    tunnel = poc.s2s.get_tunnel(tid)
    grant = poc.access.issue_grant(live.scope, live.scope.requested_grants[0], actor="operator")
    calls_before = len(poc.provider.calls)
    mark = len(poc.keys.calls)

    torn = poc.lifecycle.teardown(live.range_id, actor="operator")
    assert torn.state is RangeState.ARCHIVED and torn.reconciliation.clean

    # step 6: routes are withdrawn before credentials are revoked, in the mandated order
    log = poc.keys.calls[mark:]
    withdraw = next(i for i, c in enumerate(log) if c.startswith("dataplane.withdraw_route"))
    revoke = log.index(f"keys.revoke:{tunnel.key_id}")
    assert withdraw < revoke
    (record,) = poc.s2s.teardown_records(tid)
    assert record.complete and record.verify()
    assert [s.name for s in record.steps] == list(TEARDOWN_ORDER)
    ops = [c.operation for c in poc.provider.calls[calls_before:]]
    assert ops.index("access.route.withdraw") < ops.index("access.tunnel.delete")
    assert ops.index("access.tunnel.delete") < ops.index("compute.workload.delete")
    assert poc.access.get_grant(grant.id).status is GrantStatus.REVOKED
    actions = [r.event.action for r in poc.audit.query()]
    assert actions.index("range.access.revoke") < actions.index("reservation.release")
    assert_poc_clean(poc, rid, tid)


# ---------------------------------------------------------------- fail closed


def test_an_unapproved_reachable_path_withdraws_the_routes_and_blocks_activation(
    poc: Poc5,
) -> None:
    live = open_poc(poc, activate=False)
    poc.backend.leaks[live.tunnel_id] = [live.scope.management_prefixes[0]]
    report = poc.s2s.validate_tunnel(live.tunnel_id, actor=STOP_AUTHORITY)
    assert report.activated is False
    assert any(c.name == "only_approved_paths" and not c.passed for c in report.checks)
    tunnel = poc.s2s.get_tunnel(live.tunnel_id)
    assert tunnel.state is TunnelState.SUSPENDED and tunnel.advertised_routes == ()
    assert poc.backend.advertised_routes(live.tunnel_id) == (), "routes were withdrawn"
    assert "access.violation" in {r.event.action for r in poc.audit.query()}
    poc.backend.leaks.clear()
    assert poc.lifecycle.teardown(live.range_id, actor="operator").state is RangeState.ARCHIVED
    assert_poc_clean(poc, live.reservation_id, live.tunnel_id)


def test_an_unexpected_advertisement_mid_run_pauses_the_tunnel_before_investigation(
    poc: Poc5,
) -> None:
    live = open_poc(poc)
    tid = live.tunnel_id
    assert poc.backend.advertised_routes(tid) == (live.approved,)
    paused = poc.s2s.report_violation(tid, kind="unexpected_route_advertisement", actor="monitor")
    assert paused.state is TunnelState.SUSPENDED and paused.advertised_routes == ()
    assert poc.backend.advertised_routes(tid) == () and poc.backend.reachable_prefixes(tid) == ()
    # credentials were not yet revoked (investigation can continue), but nothing is routed
    assert poc.keys.exists(str(paused.key_id))
    # only a named stop authority may stop the POC; the stop tears the tunnel down
    with pytest.raises(AccessDeniedError) as stranger:
        poc.s2s.request_stop(tid, actor="mallory", reason="stop")
    assert stranger.value.code == STOP_NOT_AUTHORISED
    assert poc.s2s.get_tunnel(tid).state is TunnelState.SUSPENDED
    record = poc.s2s.request_stop(tid, actor=STOP_AUTHORITY, reason="boundary breach")
    assert record.complete and record.verify()
    assert poc.lifecycle.teardown(live.range_id, actor="operator").state is RangeState.ARCHIVED
    assert_poc_clean(poc, live.reservation_id, tid)


def test_expiry_tears_the_tunnel_down_with_no_path_left(poc: Poc5) -> None:
    live = open_poc(poc)
    poc.clock.set(BASE + timedelta(hours=3, minutes=1))  # past the matrix expiry
    swept = poc.s2s.sweep_expired()
    assert [r.complete for r in swept] == [True]
    assert poc.s2s.get_tunnel(live.tunnel_id).state is TunnelState.CLOSED
    assert poc.backend.remaining_paths(live.tunnel_id) == ()
    poc.clock.set(BASE + timedelta(hours=5))  # past the reservation window
    results = poc.lifecycle.expire_due(actor="system")
    assert [r.state for r in results] == [RangeState.ARCHIVED]
    assert_poc_clean(poc, live.reservation_id, live.tunnel_id)


def test_a_failed_route_withdrawal_keeps_the_firewall_and_blocks_the_release(poc: Poc5) -> None:
    live = open_poc(poc)
    tid, rid = live.tunnel_id, live.reservation_id
    poc.backend.fail("withdraw_route", times=99)

    # the lifecycle refuses to release addresses behind a possibly live route (invariant 7)
    with pytest.raises(TeardownIncompleteError) as stuck:
        poc.lifecycle.teardown(live.range_id, actor="operator")
    assert stuck.value.details["tunnel_ids"] == [tid]
    assert poc.lifecycle.range_state(live.range_id) is RangeState.TEARDOWN
    assert poc.reservations.get(rid).state is ReservationState.HELD
    assert poc.allocations.list(reservation_id=rid), "addresses are still held"
    tunnel = poc.s2s.get_tunnel(tid)
    assert tunnel.state is TunnelState.TEARDOWN_INCOMPLETE
    (first,) = poc.s2s.teardown_records(tid)
    assert first.complete is False and first.operator_action and first.record_hash
    # credentials were still cut, but the firewall rules stay as the remaining protection
    assert not poc.keys.exists(str(tunnel.key_id))
    assert poc.backend.firewall_rules(tid), "firewall rules are kept while a route may remain"
    assert poc.provider.inventory(rid), "no workload was removed behind a live path"

    # the fault clears; the retry finishes everything and releases the reservation
    poc.backend.fail("withdraw_route", times=0)
    done = poc.lifecycle.teardown(live.range_id, actor="operator")
    assert done.state is RangeState.ARCHIVED and done.reservation_released is True
    records = poc.s2s.teardown_records(tid)
    assert [r.complete for r in records] == [False, True] and records[-1].verify()
    assert_poc_clean(poc, rid, tid)


def test_a_provision_fault_after_the_tunnel_exists_still_withdraws_it(poc: Poc5) -> None:
    topology = poc_topology()
    compiled = poc.compiler.compile(approved_revision(topology), window=WINDOW, actor="alice")
    rid = compiled.plan.reservation_id
    poc.provider.faults.inject(
        FaultMode.FAIL, operation="compute.vm.clone", nth=1, times=50, reservation_id=rid
    )
    provisioned = poc.lifecycle.provision(compiled.plan, actor="operator")
    assert provisioned.state is not RangeState.ACTIVE
    poc.provider.faults.clear()
    torn = poc.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert_poc_clean(poc, rid)
