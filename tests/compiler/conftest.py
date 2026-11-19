from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    QuotaRequest,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    InventoryStore,
    NoApprovalRequired,
    ReservationService,
    SqliteInventoryStore,
    StaticQuotaLimits,
)

BASE = DEFAULT_EPOCH + timedelta(days=1)

QUOTAS = StaticQuotaLimits(
    {
        "tenant-a": QuotaRequest(
            vcpu=1000,
            memory_mb=10_000_000,
            storage_gb=1_000_000,
            physical_duts=20,
            generator_ports=20,
            licenses=20,
            access_grants=20,
        ),
    }
)


def mock_site(name: str, **overrides: Any) -> dict[str, Any]:
    site: dict[str, Any] = {
        "name": name,
        "provider": "mock",
        "isolation_tier": 5,
        "adapter_families": ["compute", "network", "physical_lab", "telemetry"],
        "mock": {
            "capacity": {"vcpu": 64, "memory_mb": 262144, "storage_gb": 4000},
            "range_vlans": [{"first": 100, "last": 199}],
        },
        "duts": [
            {
                "id": "mock-ips-01",
                "vendor": "mock",
                "model": "Mock IPS",
                "control_classes": ["ips"],
                "interfaces": ["in0", "out0", "mgmt0"],
                "max_throughput_mbps": 10000,
            }
        ],
        "appliance_interfaces": [
            {"id": "mock-ips-01-in0", "dut": "mock-ips-01", "interface": "in0"},
            {"id": "mock-ips-01-out0", "dut": "mock-ips-01", "interface": "out0"},
        ],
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
                {
                    "name": "evidence",
                    "prefix": "10.30.0.0/20",
                    "plane": "evidence",
                    "shared": True,
                    "min_prefix_length": 24,
                    "max_prefix_length": 28,
                },
            ],
            "vxlan_vnis": [{"first": 10000, "last": 10999}],
            "vrf_limit": 32,
            "dns_zone": f"range.{name}.internal",
        },
    }
    site.update(overrides)
    return site


def inventory_of(*sites: dict[str, Any]) -> Inventory:
    return Inventory.parse({"sites": list(sites)})


def window(start_h: float = 0, end_h: float = 4) -> TimeWindow:
    return TimeWindow(start=BASE + timedelta(hours=start_h), end=BASE + timedelta(hours=end_h))


def build_registry(
    site_names: list[str],
    *,
    clock: FixedClock,
    ids: SequentialIdFactory,
    audit: RecordingAuditSink,
) -> AdapterRegistry:
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for name in sorted(site_names):
        provider = MockProvider(site=name, ids=ids)
        site = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=lambda m: approve_manifest(m, clock, ids),
        )
        for adapter in site.adapters:
            registry.register(adapter.manifest, adapter, site=name)
    return registry


@dataclass
class Env:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    store: InventoryStore
    inventory: Inventory
    reservations: ReservationService
    allocations: AllocationService
    registry: AdapterRegistry
    compiler: TopologyCompiler


def make_env(
    store: InventoryStore,
    *,
    inventory: Inventory | None = None,
    registry_sites: list[str] | None = None,
) -> Env:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    inventory = inventory if inventory is not None else inventory_of(mock_site("lab-1"))
    registry = build_registry(
        registry_sites if registry_sites is not None else list(inventory.site_names),
        clock=clock,
        ids=ids,
        audit=audit,
    )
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
    return Env(
        clock=clock,
        ids=ids,
        audit=audit,
        store=store,
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        compiler=compiler,
    )


StoreFactory = Callable[[], InventoryStore]


@pytest.fixture(params=["memory", "sqlite"])
def store_factory(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[StoreFactory]:
    opened: list[SqliteInventoryStore] = []
    counter = {"n": 0}

    def make() -> InventoryStore:
        if request.param == "memory":
            return InMemoryInventoryStore()
        counter["n"] += 1
        store = SqliteInventoryStore(tmp_path / f"inv-{counter['n']}.db")
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


@pytest.fixture
def env(store_factory: StoreFactory) -> Env:
    return make_env(store_factory())
