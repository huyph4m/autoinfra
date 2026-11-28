"""T31 item 7: on an ESXi site the compiler clones the collector VM before attaching the
collector (the ESXi telemetry adapter attaches to a VM named after the collector node)."""

from __future__ import annotations

from cyberrange.compiler import planner
from cyberrange.compiler.placement import select_site
from cyberrange.domain import (
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    Topology,
)
from cyberrange.inventory import Inventory
from cyberrange.inventory.accounting import availability

from .conftest import window
from .esxi import build_esxi_registry, esxi_site_dict
from .topologies import inline_topology


def collector_topology() -> Topology:
    return Topology(
        name="collect",
        tenant="tenant-a",
        nodes=(
            Node(
                id="app",
                type="vm",
                role="application",
                image=ImageRef(name="base", version="1.0"),
                placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
                ports=(Port(id="tel", type=PortType.TELEMETRY),),
            ),
            Node(
                id="collector",
                type="collector",
                role="collector",
                plane="evidence",
                component="evidence-collector",
                ports=(Port(id="t1", type=PortType.TELEMETRY),),
            ),
        ),
        links=(
            Link(
                id="t-app",
                type="l2_segment",
                plane="evidence",
                endpoints=("app:tel", "collector:t1"),
            ),
        ),
    )


def _esxi_program():
    inventory = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    site = inventory.site("esxi-1")
    topology = collector_topology()
    placement = select_site(topology, inventory, {"esxi-1": availability(site, window(), [])})
    return planner.build_program(
        topology,
        site,
        placement,
        build_esxi_registry("esxi-1"),
        allocations=(),
        revision_hash="sha256:" + "0" * 64,
        reservation_id="res_000001",
    )


def test_an_esxi_site_clones_the_collector_vm_before_attaching_it() -> None:
    steps, teardown, _conn, _adapters = _esxi_program()
    order = [s.id for s in steps]
    clone = next(s for s in steps if s.operation == "compute.vm.clone" and s.target == "collector")
    attach = next(s for s in steps if s.operation == "telemetry.collector.attach")
    assert clone.request.parameters["template"] == "evidence-collector"
    assert clone.id in attach.depends_on and order.index(clone.id) < order.index(attach.id)
    # the clone is compensated like every other clone: teardown deletes it, after the detach
    assert clone.compensation is not None
    removal = next(
        t
        for t in teardown.steps
        if t.operation == "compute.workload.delete" and t.target == "collector"
    )
    detach = next(t for t in teardown.steps if t.operation == "telemetry.collector.detach")
    assert detach.id in removal.depends_on


def test_the_collector_vm_is_not_planned_on_the_mock_provider(env) -> None:
    from .topologies import approved

    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert not [
        s
        for s in result.plan.steps
        if s.operation == "compute.vm.clone" and s.target == "collector"
    ]
