"""T20 - the compiler rejects, before any reservation, a plan that would ask a bound
adapter for an operation its manifest does not declare (``unsupported_operation``).

Acceptance:
1. A container node or routed link on an ESXi site with the *real* T19 adapters registered
   fails ``unsupported_operation`` before any reservation or allocation (inventory
   unchanged), naming the offending elements.
2. The same topologies compile against a mock site whose adapters declare those operations.
3. Every step, compensation and teardown step in a successful plan is declared by its bound
   adapter's manifest (property test over the existing compiler fixtures).
"""

from __future__ import annotations

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import CompilationError, TopologyCompiler, unsupported_operations
from cyberrange.domain import (
    FixedClock,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    RecordingAuditSink,
    SequentialIdFactory,
    Topology,
)
from cyberrange.inventory import (
    AllocationService,
    Inventory,
    InventoryStore,
    NoApprovalRequired,
    ReservationService,
    sample_inventory,
)
from cyberrange.providers.esxi import FakeVSphereClient, build_esxi_adapters

from .conftest import QUOTAS, StoreFactory, inventory_of, make_env, mock_site, window
from .topologies import (
    approved,
    inline_topology,
    oob_collector_topology,
    simple_topology,
    two_segment_topology,
)

ESXI_SITE = "lab-east"
TENANT = "tenant-a"


# -- topologies that need operations ESXi does not offer ----------------------------


def container_topology() -> Topology:
    """A container node with a NIC on a segment. On an ESXi site this compiles to a
    container-host VM plus a ``compute.container.create`` step - and ESXi has no container
    primitive. (The segment gives the topology a link so the network family is bound.)"""
    nodes = (
        Node(
            id="app",
            type="container",
            role="application",
            image=ImageRef(name="nginx", version="1.27"),
            placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
            ports=(Port(id="p0", type=PortType.DATA),),
        ),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(Port(id="a", type=PortType.DATA),),
        ),
    )
    links = (Link(id="l-app", type="l2_segment", endpoints=("lan:a", "app:p0")),)
    return Topology(name="ctr", tenant=TENANT, nodes=nodes, links=links)


def routed_topology() -> Topology:
    """Two VMs joined by a routed link carrying a static route. The route becomes a
    ``network.route.add`` step - an L3 concern the ESXi VDS network adapter does not offer."""
    nodes = (
        Node(
            id="a",
            type="vm",
            role="endpoint",
            image=ImageRef(name="base", version="1.0"),
            placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
            ports=(Port(id="p0", type=PortType.DATA),),
        ),
        Node(
            id="b",
            type="vm",
            role="endpoint",
            image=ImageRef(name="base", version="1.0"),
            placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
            ports=(Port(id="p0", type=PortType.DATA),),
        ),
    )
    links = (
        Link(
            id="rt",
            type="routed",
            endpoints=("a:p0", "b:p0"),
            subnet="10.9.0.0/24",
            routes=({"destination": "10.9.9.0/24", "next_hop": "10.9.0.1"},),
        ),
    )
    return Topology(name="routed", tenant=TENANT, nodes=nodes, links=links)


# -- an ESXi compiler env with the real T19 adapters --------------------------------


def _esxi_env(store: InventoryStore) -> TopologyCompiler:
    """A compiler over the sample ESXi inventory with the real T19 ESXi adapters (over an
    in-repo fake vSphere client) registered at the site."""
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    inventory = sample_inventory("esxi")
    config = inventory.site(ESXI_SITE).esxi
    assert config is not None

    client = FakeVSphereClient(config, site=ESXI_SITE, ids=ids)
    client.connect()
    esxi = build_esxi_adapters(
        client, clock=clock, ids=ids, audit=audit, approve=lambda m: approve_manifest(m, clock, ids)
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in esxi.adapters:
        registry.register(adapter.manifest, adapter, site=ESXI_SITE)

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
    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    # Expose the services for the inventory-unchanged assertions.
    compiler._t20_reservations = reservations  # type: ignore[attr-defined]
    compiler._t20_allocations = allocations  # type: ignore[attr-defined]
    compiler._t20_audit = audit  # type: ignore[attr-defined]
    return compiler


# -- AC1: rejected before any reservation on the ESXi site --------------------------


def test_container_on_esxi_is_rejected_before_any_side_effect(store_factory: StoreFactory) -> None:
    compiler = _esxi_env(store_factory())
    reservations = compiler._t20_reservations  # type: ignore[attr-defined]
    allocations = compiler._t20_allocations  # type: ignore[attr-defined]

    with pytest.raises(CompilationError) as err:
        compiler.compile(approved(container_topology()), window=window(), actor="alice")

    assert err.value.code == "unsupported_operation"
    assert err.value.details["site"] == ESXI_SITE
    offenders = err.value.details["unsupported"]
    ops = {(o["element"], o["operation"]) for o in offenders}
    assert ("app", "compute.container.create") in ops
    # The offending adapter and family are named.
    entry = next(o for o in offenders if o["operation"] == "compute.container.create")
    assert entry["family"] == "compute"
    assert entry["adapter"].startswith("esxi-compute@")

    # No reservation and no allocation were made: inventory is exactly as before.
    assert reservations.list() == ()
    assert allocations.list(include_released=True) == ()


def test_routed_link_on_esxi_is_rejected_naming_the_route_operations(
    store_factory: StoreFactory,
) -> None:
    compiler = _esxi_env(store_factory())
    reservations = compiler._t20_reservations  # type: ignore[attr-defined]
    allocations = compiler._t20_allocations  # type: ignore[attr-defined]

    with pytest.raises(CompilationError) as err:
        compiler.compile(approved(routed_topology()), window=window(), actor="alice")

    assert err.value.code == "unsupported_operation"
    offenders = err.value.details["unsupported"]
    operations = {o["operation"] for o in offenders}
    # Both the creating step and its compensation/teardown are flagged.
    assert "network.route.add" in operations
    assert "network.route.remove" in operations
    assert all(o["family"] == "network" for o in offenders)
    assert all(o["adapter"].startswith("esxi-network@") for o in offenders)
    # The supported segment/bind operations are not listed.
    assert "network.segment.create" not in operations
    assert "network.port.bind" not in operations

    assert reservations.list() == ()
    assert allocations.list(include_released=True) == ()


def test_rejection_is_audited_and_names_the_revision(store_factory: StoreFactory) -> None:
    compiler = _esxi_env(store_factory())
    audit = compiler._t20_audit  # type: ignore[attr-defined]
    with pytest.raises(CompilationError):
        compiler.compile(
            approved(container_topology(), revision_id="rev_ctr"), window=window(), actor="bob"
        )
    failures = audit.find(action="compiler.compile")
    assert failures
    last = failures[-1]
    assert last.outcome.value == "failure"
    assert last.details["error"] == "unsupported_operation"
    assert last.details["revision_id"] == "rev_ctr"
    # Audited before any reservation (no reservation id on the event).
    assert "reservation_id" not in last.details


def test_offenders_are_sorted_and_deterministic(store_factory: StoreFactory) -> None:
    compiler = _esxi_env(store_factory())
    with pytest.raises(CompilationError) as err:
        compiler.compile(approved(routed_topology()), window=window(), actor="alice")
    offenders = err.value.details["unsupported"]
    keys = [(o["element"], o["operation"], o["family"], o["adapter"]) for o in offenders]
    assert keys == sorted(keys)


# -- AC2: the same topologies compile on a mock site --------------------------------


def test_container_compiles_on_a_mock_site(store_factory: StoreFactory) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    result = env.compiler.compile(approved(container_topology()), window=window(), actor="alice")
    ops = {s.operation for s in result.plan.steps}
    assert "compute.container.create" in ops
    assert result.reservation.is_held


def test_routed_link_compiles_on_a_mock_site(store_factory: StoreFactory) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    result = env.compiler.compile(approved(routed_topology()), window=window(), actor="alice")
    ops = {s.operation for s in result.plan.steps}
    assert "network.route.add" in ops
    # A subnet and VLAN were allocated for the routed segment (the compile fully succeeded).
    assert result.allocations


def test_unsupported_operations_is_empty_for_mock_and_nonempty_for_esxi() -> None:
    """The pure check returns offenders for ESXi and none for the mock, on one topology."""
    from cyberrange.compiler.placement import select_site
    from cyberrange.inventory.accounting import availability

    from .esxi import build_esxi_registry, esxi_site_dict

    topology = container_topology()

    # Mock adapters bound to an ESXi-shaped site declare the container op -> no offenders.
    mock_inv = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    mock_site_obj = mock_inv.site("esxi-1")
    mock_bound = build_esxi_registry("esxi-1")
    avail = {"esxi-1": availability(mock_site_obj, window(), [])}
    placement = select_site(topology, mock_inv, avail)
    assert unsupported_operations(topology, mock_site_obj, placement, mock_bound) == []

    # The real ESXi adapters do not -> the container op is reported.
    esxi_inv = sample_inventory("esxi")
    esxi_site = esxi_inv.site(ESXI_SITE)
    config = esxi_site.esxi
    assert config is not None
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    client = FakeVSphereClient(config, site=ESXI_SITE, ids=ids)
    client.connect()
    built = build_esxi_adapters(
        client, clock=clock, ids=ids, audit=audit, approve=lambda m: approve_manifest(m, clock, ids)
    )
    esxi_bound = {a.family: _registered(a, clock, ids, audit) for a in built.adapters}
    esxi_placement = select_site(
        topology, esxi_inv, {ESXI_SITE: availability(esxi_site, window(), [])}
    )
    offenders = unsupported_operations(topology, esxi_site, esxi_placement, esxi_bound)
    assert [o.operation for o in offenders if o.element == "app"] == ["compute.container.create"]


def _registered(adapter, clock, ids, audit):  # type: ignore[no-untyped-def]
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    return registry.register(adapter.manifest, adapter, site=ESXI_SITE)


# -- AC3: every op in a successful plan is declared by its bound adapter -------------


@pytest.mark.parametrize(
    "factory",
    [simple_topology, two_segment_topology, inline_topology, oob_collector_topology],
    ids=["simple", "two_segment", "inline", "oob_collector"],
)
def test_every_plan_operation_is_declared_by_its_bound_adapter(
    store_factory: StoreFactory, factory
) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    result = env.compiler.compile(approved(factory()), window=window(), actor="alice")
    site = result.plan.site

    def manifest_for(pin):  # type: ignore[no-untyped-def]
        return env.registry.resolve(pin, site=site).manifest

    checked = 0
    for step in result.plan.steps:
        manifest = manifest_for(step.adapter)
        assert manifest.supports(step.operation), f"step {step.operation} not declared"
        if step.compensation is not None:
            assert manifest.supports(step.compensation), (
                f"compensation {step.compensation} of {step.operation} not declared"
            )
        checked += 1
    for step in result.plan.teardown.steps:
        manifest = manifest_for(step.adapter)
        assert manifest.supports(step.operation), f"teardown {step.operation} not declared"
        checked += 1
    assert checked > 0

    # And the pure check agrees there is nothing unsupported.
    bound = {pin.family: env.registry.resolve(pin, site=site) for pin in result.plan.adapters}
    site_obj = env.inventory.site(site)
    assert unsupported_operations(factory(), site_obj, result.plan.placement, bound) == []
