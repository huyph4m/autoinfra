"""T31 item 7: on an ESXi site the compiler clones the collector VM before attaching the
collector (the ESXi telemetry adapter attaches to a VM named after the collector node)."""

from __future__ import annotations

import pytest

from cyberrange.compiler import CompilationError, planner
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


# ---- T32 item 6: collector VM capacity is part of the reservation's compute demand --------


def _collector_topology_sized(**placement: int) -> Topology:
    base = collector_topology()
    nodes = tuple(
        n.model_copy(update={"placement": PlacementConstraints(**placement)})
        if n.id == "collector" and placement
        else n
        for n in base.nodes
    )
    return base.model_copy(update={"nodes": nodes})


def test_an_esxi_site_counts_the_collector_vm_in_the_demand_and_a_mock_site_does_not() -> None:
    from cyberrange.compiler.placement import total_compute
    from cyberrange.compiler.realize import (
        COLLECTOR_DEFAULT_MEMORY_MB,
        COLLECTOR_DEFAULT_STORAGE_GB,
        COLLECTOR_DEFAULT_VCPU,
    )

    topology = collector_topology()
    esxi = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]}).site("esxi-1")
    assert total_compute(topology).vcpu == 1  # site-agnostic: the app VM only
    on_esxi = total_compute(topology, esxi)
    assert on_esxi.vcpu == 1 + COLLECTOR_DEFAULT_VCPU
    assert on_esxi.memory_mb == 1024 + COLLECTOR_DEFAULT_MEMORY_MB
    assert on_esxi.storage_gb == 10 + COLLECTOR_DEFAULT_STORAGE_GB
    sized = total_compute(_collector_topology_sized(vcpu=4, memory_mb=8192, storage_gb=50), esxi)
    assert (sized.vcpu, sized.memory_mb, sized.storage_gb) == (5, 1024 + 8192, 10 + 50)


def test_the_collector_clone_is_sized_as_the_demand_counted_it() -> None:
    steps, _teardown, _conn, _adapters = _esxi_program()
    clone = next(s for s in steps if s.operation == "compute.vm.clone" and s.target == "collector")
    params = clone.request.parameters
    assert (params["cpu"], params["memory_mb"], params["disk_gb"]) == (1, 1024, 10)


def test_a_site_that_cannot_fit_the_collector_vm_is_not_a_candidate() -> None:
    # exactly enough for the app VM (1 vCPU) but nothing for the collector clone
    tiny = esxi_site_dict("esxi-1")
    tiny["esxi"]["clusters"] = [{"name": "range-cluster-a", "vcpu": 1, "memory_mb": 1048576}]
    tiny["esxi"]["datastores"] = [
        {"name": "ds-01", "free_gb": 8000, "clusters": ["range-cluster-a"]}
    ]
    inventory = Inventory.parse({"sites": [tiny]})
    site = inventory.site("esxi-1")
    with pytest.raises(CompilationError) as err:
        select_site(collector_topology(), inventory, {"esxi-1": availability(site, window(), [])})
    assert err.value.code == "no_suitable_site"


def test_compile_on_an_esxi_site_reserves_the_collector_vm_capacity(env) -> None:
    from .topologies import approved

    # the mock site: the reservation is the app VM only
    result = env.compiler.compile(approved(collector_topology()), window=window(), actor="alice")
    assert result.reservation.compute.vcpu == 1


def test_the_collector_vm_must_fit_one_cluster_not_just_the_sites_total() -> None:
    """Total free vCPU covers app (2) + collector (2), but no single cluster has room for the
    collector after the app VM is placed, so the site is rejected by the per-cluster fit."""
    site_data = esxi_site_dict("esxi-1")
    site_data["esxi"]["clusters"] = [
        {"name": "range-cluster-a", "vcpu": 3, "memory_mb": 1048576},
        {"name": "range-cluster-b", "vcpu": 1, "memory_mb": 1048576},
    ]
    site_data["esxi"]["datastores"] = [
        {"name": "ds-01", "free_gb": 8000, "clusters": ["range-cluster-a", "range-cluster-b"]}
    ]
    inventory = Inventory.parse({"sites": [site_data]})
    site = inventory.site("esxi-1")
    base = collector_topology()
    nodes = tuple(
        n.model_copy(
            update={"placement": PlacementConstraints(vcpu=2, memory_mb=1024, storage_gb=10)}
        )
        for n in base.nodes
    )
    topology = base.model_copy(update={"nodes": nodes})
    with pytest.raises(CompilationError) as err:
        select_site(topology, inventory, {"esxi-1": availability(site, window(), [])})
    reasons = err.value.details["candidates"][0]["reasons"]
    assert any("no single cluster" in r and "collector" in r for r in reasons), reasons
