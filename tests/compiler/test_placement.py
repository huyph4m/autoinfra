"""AC4 (first half): site selection, per-site reasons, and no-suitable-site failure."""

from __future__ import annotations

import pytest

from cyberrange.compiler import CompilationError, select_site
from cyberrange.compiler.placement import total_compute
from cyberrange.domain import ImageRef, Node, PlacementConstraints, Port, PortType, Topology
from cyberrange.inventory import InMemoryInventoryStore, Inventory
from cyberrange.inventory.accounting import availability

from .conftest import Env, inventory_of, make_env, mock_site, window
from .esxi import esxi_site_dict
from .topologies import approved, inline_topology, simple_topology


def _availabilities(inventory: Inventory) -> dict:
    return {s.name: availability(s, window(), []) for s in inventory.sites}


def test_selection_is_deterministic_and_prefers_the_smallest_accepted_site() -> None:
    inventory = inventory_of(mock_site("lab-b"), mock_site("lab-a"))
    placement = select_site(simple_topology(), inventory, _availabilities(inventory))
    assert placement.site == "lab-a"
    assert all(c.accepted for c in placement.candidates)


def test_rejects_sites_without_capacity_and_explains_each() -> None:
    big = _vm_topology(vcpu=40)
    small = mock_site(
        "lab-small",
        mock={
            "capacity": {"vcpu": 8, "memory_mb": 65536, "storage_gb": 2000},
            "range_vlans": [{"first": 100, "last": 199}],
        },
    )
    large = mock_site("lab-large")
    inventory = inventory_of(small, large)
    placement = select_site(big, inventory, _availabilities(inventory))
    assert placement.site == "lab-large"
    rejected = next(c for c in placement.candidates if c.site == "lab-small")
    assert not rejected.accepted
    assert any("capacity" in r for r in rejected.reasons)


def test_isolation_tier_below_requirement_is_rejected() -> None:
    topology = _vm_topology(vcpu=2, min_isolation_tier=7)
    low = mock_site("lab-low", isolation_tier=3)
    high = mock_site("lab-high", isolation_tier=9)
    inventory = inventory_of(low, high)
    placement = select_site(topology, inventory, _availabilities(inventory))
    assert placement.site == "lab-high"
    assert any(
        "isolation tier" in r
        for c in placement.candidates
        if c.site == "lab-low"
        for r in c.reasons
    )


def test_no_suitable_site_raises_with_per_site_reasons() -> None:
    topology = _vm_topology(vcpu=2, min_isolation_tier=8)
    inventory = inventory_of(mock_site("lab-1", isolation_tier=2))
    with pytest.raises(CompilationError) as err:
        select_site(topology, inventory, _availabilities(inventory))
    assert err.value.code == "no_suitable_site"
    reasons = err.value.details["candidates"][0]["reasons"]
    assert any("isolation tier" in r for r in reasons)


def test_missing_device_is_a_per_site_rejection() -> None:
    # inline topology needs a physical IPS; a site without it is rejected.
    no_dut = mock_site("lab-nodut", duts=[], appliance_interfaces=[])
    inventory = inventory_of(no_dut)
    with pytest.raises(CompilationError) as err:
        select_site(inline_topology(), inventory, _availabilities(inventory))
    assert err.value.code == "no_suitable_site"
    assert any("device" in r for r in err.value.details["candidates"][0]["reasons"])


def test_compile_fails_closed_when_no_site_qualifies() -> None:
    topology = _vm_topology(vcpu=2, min_isolation_tier=9)
    inventory = inventory_of(mock_site("lab-1", isolation_tier=1))
    env = make_env(InMemoryInventoryStore(), inventory=inventory)
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(topology), window=window(), actor="alice")
    assert err.value.code == "no_suitable_site"
    assert env.reservations.list() == ()  # nothing allocated


# ------------------------------------------------- per-cluster/datastore fit (T05 nit 8)


def test_vm_must_fit_a_single_cluster_and_datastore() -> None:
    # Site total capacity is 256+128 vCPU, but a 200-vCPU VM fits only one cluster.
    inventory = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    topology = _vm_topology(vcpu=200, memory_mb=4096, storage_gb=100)
    placement = select_site(topology, inventory, _availabilities(inventory))
    workload = placement.workloads[0]
    assert workload.cluster == "range-cluster-a"  # the only cluster with >= 200 vCPU
    assert workload.datastore in {"ds-01", "ds-02"}


def test_vm_that_fits_no_single_cluster_is_rejected() -> None:
    # 300 vCPU fits the site total (384) but no single cluster (256 or 128).
    inventory = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    topology = _vm_topology(vcpu=300, memory_mb=4096, storage_gb=100)
    with pytest.raises(CompilationError) as err:
        select_site(topology, inventory, _availabilities(inventory))
    assert err.value.code == "no_suitable_site"
    reasons = err.value.details["candidates"][0]["reasons"]
    assert any("single cluster and datastore" in r for r in reasons)


def test_total_compute_sums_declared_workloads() -> None:
    topology = _vm_topology(vcpu=3, memory_mb=1024, storage_gb=15)
    assert total_compute(topology).vcpu == 3


def _vm_topology(
    *, vcpu: int, memory_mb: int = 2048, storage_gb: int = 20, min_isolation_tier: int | None = None
) -> Topology:
    placement = PlacementConstraints(
        vcpu=vcpu, memory_mb=memory_mb, storage_gb=storage_gb, min_isolation_tier=min_isolation_tier
    )
    return Topology(
        name="one-vm",
        tenant="tenant-a",
        nodes=(
            Node(
                id="vm1",
                type="vm",
                role="application",
                image=ImageRef(name="base", version="1"),
                placement=placement,
                ports=(Port(id="p0", type=PortType.DATA),),
            ),
        ),
    )


def test_env_compile_against_inline_uses_lab_1(env: Env) -> None:
    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert result.plan.site == "lab-1"
    assert result.plan.placement.site == "lab-1"
