"""AC1 (determinism) and AC5 (compensations and full coverage)."""

from __future__ import annotations

from cyberrange.adapters import Effect
from cyberrange.compiler.realize import device_of, is_physical, is_segment_node

from .conftest import Env, StoreFactory, make_env, window
from .topologies import approved, inline_topology, two_segment_topology

CREATING = {Effect.CREATE}


def _primary_target(node) -> str:
    return device_of(node) if is_physical(node) else node.id


def _assert_full_coverage(plan, topology) -> None:
    targets = {s.target for s in plan.steps if s.target is not None}
    segment_nodes = {n.id for n in topology.nodes if is_segment_node(n)}
    for node in topology.nodes:
        assert _primary_target(node) in targets, f"node {node.id} has no realising step"
    for link in topology.links:
        incident_segment = any(ep.node in segment_nodes for ep in link.endpoints)
        covered = link.id in targets or incident_segment
        assert covered, f"link {link.id} is not covered"


# ---------------------------------------------------------------- AC1: determinism


def test_same_revision_same_inventory_gives_identical_plans(store_factory: StoreFactory) -> None:
    revision = approved(inline_topology())
    first = make_env(store_factory()).compiler.compile(revision, window=window(), actor="alice")
    second = make_env(store_factory()).compiler.compile(revision, window=window(), actor="alice")
    assert first.plan.compute_hash() == second.plan.compute_hash()
    assert first.plan.idempotency_keys == second.plan.idempotency_keys
    assert [s.id for s in first.plan.steps] == [s.id for s in second.plan.steps]
    assert first.plan.teardown.compute_hash() == second.plan.teardown.compute_hash()


def test_recompiling_with_the_same_key_is_idempotent(env: Env) -> None:
    revision = approved(inline_topology())
    key = "compile-run-001"
    first = env.compiler.compile(revision, window=window(), actor="alice", idempotency_key=key)
    second = env.compiler.compile(revision, window=window(), actor="alice", idempotency_key=key)
    # The reservation is replayed (same idempotency key), so the plan is identical.
    assert first.reservation.id == second.reservation.id
    assert first.plan.compute_hash() == second.plan.compute_hash()
    assert first.plan.idempotency_keys == second.plan.idempotency_keys
    # No second reservation and no duplicate allocations were made (safety invariant 4).
    assert len(env.reservations.list()) == 1
    assert len({a.id for a in env.allocations.list()}) == len(first.allocations)


def test_compiling_without_a_key_creates_a_fresh_reservation_each_time(env: Env) -> None:
    # Use a DUT-free topology so two ranges can coexist.
    revision = approved(two_segment_topology())
    first = env.compiler.compile(revision, window=window(), actor="alice")
    second = env.compiler.compile(revision, window=window(), actor="alice")
    assert first.reservation.id != second.reservation.id
    assert len(env.reservations.list()) == 2


def test_plan_hash_excludes_volatile_identifiers(env: Env) -> None:
    revision = approved(inline_topology())
    result = env.compiler.compile(revision, window=window(), actor="alice")
    plan = result.plan
    # The reservation/correlation/plan ids and the compile time are not in the content hash.
    rebound = plan.evolve(
        id="pln_000999",
        reservation_id="res_999999",
        correlation_id="cor_999999",
        compiled_at=env.clock.now(),
    )
    assert rebound.compute_hash() == plan.compute_hash()


# ---------------------------------------------------------- AC5: compensation + coverage


def test_every_creating_step_has_a_compensation(env: Env) -> None:
    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    creating = [s for s in result.plan.steps if s.effect in CREATING]
    assert creating
    for step in creating:
        assert step.compensation is not None, f"{step.operation} creates but has no compensation"


def test_every_node_and_link_is_covered(env: Env) -> None:
    topology = inline_topology()
    result = env.compiler.compile(approved(topology), window=window(), actor="alice")
    _assert_full_coverage(result.plan, topology)


def test_plan_binds_all_four_mock_families(env: Env) -> None:
    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    families = {p.family.value for p in result.plan.adapters}
    assert families == {"compute", "network", "physical_lab", "telemetry"}
    # Every step's adapter is one the plan lists.
    listed = {p.manifest_hash for p in result.plan.adapters}
    assert all(s.adapter.manifest_hash in listed for s in result.plan.steps)


def test_steps_carry_timeout_and_retry_budget(env: Env) -> None:
    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    for step in result.plan.steps:
        assert step.timeout_seconds is not None and step.timeout_seconds > 0
        assert step.retry_max_attempts >= 1
    # The mock manifest's retry budget (3 attempts) is carried onto the steps.
    assert any(s.retry_max_attempts == 3 for s in result.plan.steps)


def test_container_on_esxi_site_compiles_to_host_plus_container() -> None:
    """Amendment A1: a container node on an ESXi site compiles to a container-host VM step
    plus a container step bound to that host."""
    from cyberrange.compiler import planner
    from cyberrange.compiler.placement import select_site
    from cyberrange.domain import ImageRef, Node, PlacementConstraints, Port, PortType, Topology
    from cyberrange.inventory import Inventory
    from cyberrange.inventory.accounting import availability

    from .esxi import build_esxi_registry, esxi_site_dict

    inventory = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    site = inventory.site("esxi-1")
    topology = Topology(
        name="ctr",
        tenant="tenant-a",
        nodes=(
            Node(
                id="app",
                type="container",
                role="application",
                image=ImageRef(name="nginx", version="1.27"),
                placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
                ports=(Port(id="p0", type=PortType.DATA),),
            ),
        ),
    )
    availabilities = {"esxi-1": availability(site, window(), [])}
    site_placement = select_site(topology, inventory, availabilities)
    assert site_placement.workloads[0].cluster == "range-cluster-a"
    assert site_placement.workloads[0].datastore

    bound = build_esxi_registry("esxi-1")
    steps, _teardown, _conn, _adapters = planner.build_program(
        topology,
        site,
        site_placement,
        bound,
        allocations=(),
        revision_hash="sha256:" + "0" * 64,
        reservation_id="res_000001",
    )
    ops = [(s.operation, s.target) for s in steps if s.operation.startswith("compute")]
    assert ("compute.vm.clone", "app-host") in ops
    assert ("compute.container.create", "app") in ops
    host = next(s for s in steps if s.target == "app-host")
    assert host.request.parameters.get("hints", {}).get("cluster") == "range-cluster-a"
    container = next(s for s in steps if s.target == "app")
    assert container.request.parameters.get("host") == "app-host"
