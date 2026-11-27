"""T23 part 2: external enclaves and site-to-site links compile to access-adapter steps.

Acceptance 2: a topology with an external enclave and site-to-site link compiles against a
site with the access adapter registered, and is still rejected with ``unsupported_operation``
on a site without it. The T20 operation-support check keeps passing.
"""

from __future__ import annotations

import ipaddress

import pytest

from cyberrange.access import RouteMatrix
from cyberrange.adapters import OPERATIONS
from cyberrange.compiler import (
    CompilationError,
    PlanStage,
    RouteMatrixRequest,
    TeardownStage,
    unsupported_operations,
)
from cyberrange.domain import AdapterFamily
from cyberrange.inventory import ReservationState

from .conftest import StoreFactory, inventory_of, mock_site, window
from .s2s import (
    ALL_FAMILIES,
    FunctionSource,
    make_s2s_env,
    matrix_from_request,
    s2s_topology,
)
from .topologies import approved

REMOVAL_STAGES = {TeardownStage.REMOVE_WORKLOADS, TeardownStage.RELEASE_NETWORKS}


def _compile(env, topology=None):  # type: ignore[no-untyped-def]
    return env.compiler.compile(
        approved(topology or s2s_topology()), window=window(), actor="alice"
    )


def _nothing_held(env) -> bool:  # type: ignore[no-untyped-def]
    return env.reservations.list(state=ReservationState.HELD) == () and env.allocations.list() == ()


# -- compiles with the access adapter ------------------------------------------------


def test_enclave_and_tunnel_compile_to_access_steps(store_factory: StoreFactory) -> None:
    env = make_s2s_env(store_factory())
    plan = _compile(env).plan

    (tunnel,) = [s for s in plan.steps if s.operation == "access.tunnel.create"]
    routes = [s for s in plan.steps if s.operation == "access.route.assign"]
    assert tunnel.adapter.family is AdapterFamily.ACCESS
    assert tunnel.stage is PlanStage.ACCESS_AND_TOOLS
    assert tunnel.target == "l-s2s"
    assert tunnel.compensation == "access.tunnel.delete"
    # The matrix, expiry, VRF and MTU travel as parameters, exactly as the adapter checks.
    matrix = RouteMatrix.parse(tunnel.request.parameters["route_matrix"])
    assert tunnel.request.parameters["expires_at"] == matrix.expires_at.isoformat()
    assert tunnel.request.parameters["vrf"] == f"vrf-{matrix.poc_id}"
    assert tunnel.request.parameters["mtu"] == matrix.mtu
    # One route per exact destination prefix, each depending on the tunnel, never broader.
    assert [r.request.parameters["prefix"] for r in routes] == list(matrix.destination_prefixes)
    assert all(r.compensation == "access.route.withdraw" for r in routes)
    assert all(tunnel.id in r.depends_on for r in routes)
    assert all(r.request.parameters["grant"] == "l-s2s" for r in routes)
    # The tunnel waits for the gateway workload that terminates it.
    gateway = next(s for s in plan.steps if s.operation == "compute.vm.clone" and s.target == "vpn")
    assert gateway.id in tunnel.depends_on
    # No step stands in for the enclave itself: it is the remote end.
    assert not [s for s in plan.steps if s.target == "vendor"]
    assert AdapterFamily.ACCESS in {p.family for p in plan.adapters}
    # Destination lies inside the subnet actually allocated to the reservation.
    allocated = {
        a.value for a in env.allocations.list(reservation_id=plan.reservation_id) if a.value
    }
    destination = ipaddress.ip_network(matrix.destination_prefixes[0])
    assert any(destination.subnet_of(ipaddress.ip_network(v)) for v in allocated if "/" in v)


def test_teardown_revokes_access_before_any_removal(store_factory: StoreFactory) -> None:
    env = make_s2s_env(store_factory())
    plan = _compile(env).plan
    steps = plan.teardown.steps

    revoke = [s for s in steps if s.stage is TeardownStage.REVOKE_ACCESS]
    assert {s.operation for s in revoke} == {"access.route.withdraw", "access.tunnel.delete"}
    removals = [s for s in steps if s.stage in REMOVAL_STAGES]
    assert removals
    last_revoke = max(i for i, s in enumerate(steps) if s.stage is TeardownStage.REVOKE_ACCESS)
    first_removal = min(i for i, s in enumerate(steps) if s.stage in REMOVAL_STAGES)
    assert last_revoke < first_removal, "stored order: revoke before any removal"
    revoke_ids = {s.id for s in revoke}
    assert all(revoke_ids <= set(s.depends_on) for s in removals), "and by dependency"
    # Routes are withdrawn before the tunnel and its credentials go (invariant 7).
    tunnel_delete = next(s for s in revoke if s.operation == "access.tunnel.delete")
    withdraws = {s.id for s in revoke if s.operation == "access.route.withdraw"}
    assert withdraws and withdraws <= set(tunnel_delete.depends_on)
    # Revoke stage comes right after stop: nothing but stops precedes it.
    first_revoke = min(i for i, s in enumerate(steps) if s.stage is TeardownStage.REVOKE_ACCESS)
    assert all(s.stage is TeardownStage.STOP_STIMULI for s in steps[:first_revoke])


def test_every_operation_is_declared_by_its_bound_adapter(store_factory: StoreFactory) -> None:
    """The T20 check keeps passing: every step, compensation and teardown step of a plan with
    access steps is in its bound adapter's manifest, and the pure check agrees."""
    env = make_s2s_env(store_factory())
    plan = _compile(env).plan
    bound = {
        pin.family: env.registry.find(family=pin.family, site="lab-1")[0] for pin in plan.adapters
    }
    assert AdapterFamily.ACCESS in bound
    for step in [*plan.steps, *plan.teardown.steps]:
        manifest = bound[step.adapter.family].manifest
        assert manifest.supports(step.operation), step.operation
        compensation = OPERATIONS[step.operation].compensation
        if compensation is not None:
            assert manifest.supports(compensation), compensation
    site = env.inventory.site("lab-1")
    assert unsupported_operations(s2s_topology(), site, plan.placement, bound) == []


def test_compile_is_deterministic(store_factory: StoreFactory) -> None:
    env = make_s2s_env(store_factory())
    first = env.compiler.compile(
        approved(s2s_topology()), window=window(), actor="alice", idempotency_key="k-1"
    )
    again = env.compiler.compile(
        approved(s2s_topology()), window=window(), actor="alice", idempotency_key="k-1"
    )
    assert first.plan.compute_hash() == again.plan.compute_hash()
    assert first.plan.teardown == again.plan.teardown


# -- sites without the access adapter ------------------------------------------------


def test_site_without_a_registered_access_adapter_is_rejected_unsupported_operation(
    store_factory: StoreFactory,
) -> None:
    # The site declares the access family but no adapter is registered for it.
    env = make_s2s_env(store_factory(), access_sites=())
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "unsupported_operation"
    unsupported = err.value.details["unsupported"]
    assert {u["family"] for u in unsupported} == {"access"}
    assert {u["operation"] for u in unsupported} >= {"access.tunnel.create", "access.route.assign"}
    assert all(u["adapter"] == "<unbound>" for u in unsupported)
    assert _nothing_held(env), "rejected before any reservation or allocation"


def test_site_that_does_not_offer_access_is_rejected_unsupported_operation(
    store_factory: StoreFactory,
) -> None:
    inventory = inventory_of(mock_site("lab-1"))  # compute/network/physical_lab/telemetry only
    env = make_s2s_env(store_factory(), inventory=inventory, access_sites=("lab-1",))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "unsupported_operation"
    assert _nothing_held(env)


def test_an_access_capable_site_is_preferred(store_factory: StoreFactory) -> None:
    inventory = inventory_of(
        mock_site("lab-1"),  # sorts first but has no access family
        mock_site("lab-2", adapter_families=ALL_FAMILIES),
    )
    env = make_s2s_env(store_factory(), inventory=inventory, access_sites=("lab-2",))
    result = _compile(env)
    assert result.plan.site == "lab-2"


def test_the_pre_existing_unsupported_element_rejection_is_gone(
    store_factory: StoreFactory,
) -> None:
    env = make_s2s_env(store_factory())
    plan = _compile(env).plan  # compiles; no `unsupported_element`
    assert plan.steps


# -- the route matrix: fail closed, never invented ----------------------------------


def test_without_a_route_matrix_source_the_compile_fails_closed(
    store_factory: StoreFactory,
) -> None:
    from cyberrange.compiler import MissingRouteMatrixSource

    env = make_s2s_env(store_factory(), source=MissingRouteMatrixSource())
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_unavailable"
    assert err.value.details["link"] == "l-s2s"
    assert "no default is invented" in str(err.value)
    assert _nothing_held(env), "the reservation and allocations were rolled back"
    assert env.audit.find(action="compiler.compile")[-1].outcome.value == "failure"


def test_a_source_error_propagates_and_rolls_back(store_factory: StoreFactory) -> None:
    def refuse(request: RouteMatrixRequest) -> RouteMatrix:
        raise CompilationError("charter not approved", code="poc_not_approved")

    env = make_s2s_env(store_factory(), source=FunctionSource(refuse))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "poc_not_approved"
    assert _nothing_held(env)


def test_the_source_sees_the_reservation_and_the_allocated_range(
    store_factory: StoreFactory,
) -> None:
    source = FunctionSource()
    env = make_s2s_env(store_factory(), source=source)
    result = _compile(env)
    (request,) = source.requests
    assert request.link.id == "l-s2s"
    assert request.enclave.id == "vendor" and request.peer.id == "vpn"
    assert request.reservation.id == result.plan.reservation_id
    assert request.window == window()
    allocated = {a.value for a in result.allocations if a.plane and a.plane.value == "lab_data"}
    assert set(request.range_prefixes) == allocated and allocated


@pytest.mark.parametrize(
    ("changes", "finding"),
    [
        ({"stop_authority": ()}, "matrix.stop_authority_missing"),
        ({"mtu": 1000}, "matrix.mtu_invalid"),
        ({"expires_at": None}, "matrix.expiry_missing"),
    ],
)
def test_an_invalid_matrix_is_rejected_with_every_finding(
    store_factory: StoreFactory, changes: dict[str, object], finding: str
) -> None:
    env = make_s2s_env(
        store_factory(),
        source=FunctionSource(lambda r: matrix_from_request(r, **changes)),
    )
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_invalid"
    codes = {f["code"] for f in err.value.details["findings"]}
    assert finding in codes
    assert _nothing_held(env)


def test_a_destination_outside_the_allocated_range_is_rejected(
    store_factory: StoreFactory,
) -> None:
    from cyberrange.access import RouteEntry
    from cyberrange.domain import TransportProtocol

    def outside(request: RouteMatrixRequest) -> RouteMatrix:
        entry = RouteEntry(
            source_prefix="198.51.100.0/28",
            destination_prefix="10.77.0.0/28",
            protocol=TransportProtocol.TCP,
            ports=(443,),
            bandwidth_mbps=10,
            rate_limit_pps=1000,
        )
        return matrix_from_request(request, entries=(entry,))

    env = make_s2s_env(store_factory(), source=FunctionSource(outside))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_invalid"
    assert "matrix.destination_outside_range" in {f["code"] for f in err.value.details["findings"]}
    assert _nothing_held(env)


def test_a_default_route_in_the_matrix_is_rejected(store_factory: StoreFactory) -> None:
    from cyberrange.access import RouteEntry
    from cyberrange.domain import TransportProtocol

    def wide(request: RouteMatrixRequest) -> RouteMatrix:
        inside = request.range_prefixes[0]
        entry = RouteEntry(
            source_prefix="0.0.0.0/0",
            destination_prefix=inside,
            protocol=TransportProtocol.TCP,
            ports=(443,),
            bandwidth_mbps=10,
            rate_limit_pps=1000,
        )
        return matrix_from_request(request, entries=(entry,))

    env = make_s2s_env(store_factory(), source=FunctionSource(wide))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_invalid"
    assert "matrix.default_route" in {f["code"] for f in err.value.details["findings"]}


def test_a_matrix_may_not_widen_what_the_topology_declared(store_factory: StoreFactory) -> None:
    from cyberrange.access import RouteEntry
    from cyberrange.domain import TransportProtocol

    def other_remote(request: RouteMatrixRequest) -> RouteMatrix:
        inside = request.range_prefixes[0]
        entry = RouteEntry(
            source_prefix="203.0.113.0/28",  # valid, but the topology declared 198.51.100.0/24
            destination_prefix=str(next(ipaddress.ip_network(inside).subnets(new_prefix=28))),
            protocol=TransportProtocol.TCP,
            ports=(443,),
            bandwidth_mbps=10,
            rate_limit_pps=1000,
        )
        return matrix_from_request(request, entries=(entry,))

    env = make_s2s_env(store_factory(), source=FunctionSource(other_remote))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_outside_declaration"
    assert err.value.details["prefixes"] == ["203.0.113.0/28"]
    assert _nothing_held(env)


def test_a_topology_that_declares_no_remote_prefix_cannot_take_a_matrix(
    store_factory: StoreFactory,
) -> None:
    env = make_s2s_env(store_factory())
    topology = s2s_topology(link_routes=(), egress=False)
    with pytest.raises(CompilationError) as err:
        _compile(env, topology)
    assert err.value.code == "route_matrix_outside_declaration"
    assert _nothing_held(env)


# -- authoritative address space -----------------------------------------------------


def test_access_scope_prefixes_come_from_inventory_and_allocations(
    store_factory: StoreFactory,
) -> None:
    env = make_s2s_env(store_factory())
    first = _compile(env)
    second = env.compiler.compile(
        approved(s2s_topology(), revision_id="rev_t23b"), window=window(6, 10), actor="alice"
    )
    topology = s2s_topology()
    scope = env.space.scope(first.plan.reservation_id, topology, client_pool="10.250.0.0/28")

    # Management and control pools of the site (the compiler conftest site has a mgmt pool).
    assert "10.20.0.0/20" in scope.management_prefixes
    # Range space is this reservation's own lab subnets only.
    own = {a.value for a in first.allocations if a.plane and a.plane.value == "lab_data"}
    other = {a.value for a in second.allocations if a.plane and a.plane.value == "lab_data"}
    assert set(scope.range_prefixes) == own and own.isdisjoint(other)
    # Tenant space covers every live subnet of the tenant at the site, both reservations.
    assert (own | other) <= set(scope.tenant_prefixes["tenant-a"])
    # The segment's allocated subnet is a target of the scope.
    lan_prefixes = {t.prefix for t in scope.targets["lan"]}
    assert lan_prefixes & own
    assert scope.reservation_id == first.plan.reservation_id
    assert scope.window == first.reservation.reservation.window


def test_matrix_context_is_what_the_adapter_validates_against(
    store_factory: StoreFactory,
) -> None:
    env = make_s2s_env(store_factory())
    result = _compile(env)
    context = env.space.matrix_context_for(result.plan.reservation_id)
    assert context.tenant == "tenant-a"
    assert "10.20.0.0/20" in context.management_prefixes
    assert context.range_prefixes
    assert context.reservation_window == window()


def test_registered_access_adapter_decides_placement(store_factory: StoreFactory) -> None:
    """Both sites declare the family but only the later one has an adapter registered."""
    inventory = inventory_of(
        mock_site("a-site", adapter_families=ALL_FAMILIES),
        mock_site("b-site", adapter_families=ALL_FAMILIES),
    )
    env = make_s2s_env(store_factory(), inventory=inventory, access_sites=("b-site",))
    assert _compile(env).plan.site == "b-site"


def test_address_space_includes_another_tenants_live_subnets(
    store_factory: StoreFactory,
) -> None:
    from cyberrange.domain import QuotaRequest
    from cyberrange.inventory import StaticQuotaLimits

    big = QuotaRequest(vcpu=100, memory_mb=1_000_000, storage_gb=10_000, access_grants=5)
    env = make_s2s_env(
        store_factory(), quotas=StaticQuotaLimits({"tenant-a": big, "tenant-b": big})
    )
    mine = _compile(env)
    theirs = env.compiler.compile(
        approved(s2s_topology(tenant="tenant-b"), revision_id="rev_t23tb"),
        window=window(),
        actor="bob",
    )
    other = {a.value for a in theirs.allocations if a.plane and a.plane.value == "lab_data"}
    own = {a.value for a in mine.allocations if a.plane and a.plane.value == "lab_data"}
    assert other and own.isdisjoint(other)

    scope = env.space.scope(mine.plan.reservation_id, s2s_topology(), client_pool="10.250.0.0/28")
    assert other <= set(scope.tenant_prefixes["tenant-b"])
    assert own <= set(scope.tenant_prefixes["tenant-a"])
    assert set(scope.range_prefixes) == own, "another tenant's space is never in our range"
    context = env.space.matrix_context_for(mine.plan.reservation_id)
    assert other <= set(context.tenant_prefixes["tenant-b"])


@pytest.mark.parametrize(
    ("ports", "protocol"),
    [((22,), "tcp"), ((443, 8443), "tcp"), ((443,), "udp")],
)
def test_matrix_protocol_and_ports_stay_inside_the_declared_egress(
    store_factory: StoreFactory, ports: tuple[int, ...], protocol: str
) -> None:
    from cyberrange.access import RouteEntry
    from cyberrange.domain import TransportProtocol

    def widened(request: RouteMatrixRequest) -> RouteMatrix:
        inside = next(ipaddress.ip_network(request.range_prefixes[0]).subnets(new_prefix=28))
        entry = RouteEntry(
            source_prefix="198.51.100.0/28",
            destination_prefix=str(inside),
            protocol=TransportProtocol(protocol),
            ports=ports,
            bandwidth_mbps=10,
            rate_limit_pps=1000,
        )
        return matrix_from_request(request, entries=(entry,))

    env = make_s2s_env(store_factory(), source=FunctionSource(widened))
    with pytest.raises(CompilationError) as err:
        _compile(env)
    assert err.value.code == "route_matrix_outside_declaration"
    assert err.value.details["entries"][0]["protocol"] == protocol
    assert _nothing_held(env)


def test_only_link_routes_declare_no_protocol_or_ports(store_factory: StoreFactory) -> None:
    """With no egress allowance covering the remote prefix there is nothing further to
    bound the matrix by; the matrix validation alone applies."""
    env = make_s2s_env(store_factory())
    plan = _compile(env, s2s_topology(egress=False)).plan
    assert [s for s in plan.steps if s.operation == "access.tunnel.create"]
