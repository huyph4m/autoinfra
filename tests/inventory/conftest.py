from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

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
    ApprovalGate,
    InMemoryInventoryStore,
    Inventory,
    InventoryStore,
    NoApprovalRequired,
    ReservationRequest,
    ReservationService,
    SqliteInventoryStore,
    StaticQuotaLimits,
)

BASE = DEFAULT_EPOCH + timedelta(days=1)

SITE_A: dict[str, Any] = {
    "name": "site-a",
    "provider": "mock",
    "isolation_tier": 2,
    "adapter_families": ["compute", "network", "physical_lab"],
    "adapters": ["trex"],
    "mock": {
        "capacity": {"vcpu": 16, "memory_mb": 65536, "storage_gb": 500},
        "range_vlans": [{"first": 100, "last": 103}],
    },
    "duts": [
        {
            "id": "dut-1",
            "vendor": "acme",
            "model": "IPS 1",
            "control_classes": ["ips"],
            "interfaces": ["e1", "e2"],
        },
        {"id": "dut-2", "vendor": "acme", "model": "IDS 1", "interfaces": ["m0"]},
    ],
    "appliance_interfaces": [{"id": "dut-1-e1", "dut": "dut-1", "interface": "e1"}],
    "generator_ports": [
        {
            "id": "gp-1",
            "generator": "trex-1",
            "engine": "trex",
            "interface": "p0",
            "speed_mbps": 10000,
        },
        {
            "id": "gp-2",
            "generator": "trex-1",
            "engine": "trex",
            "interface": "p1",
            "speed_mbps": 1000,
        },
    ],
    "licenses": [
        {"id": "lic-1", "product": "ngfw", "seats": 1},
        {"id": "lic-2", "product": "caldera", "seats": 2},
    ],
    "maintenance": [
        {
            "window": {
                "start": (BASE + timedelta(days=10)).isoformat(),
                "end": (BASE + timedelta(days=11)).isoformat(),
            },
            "reason": "patching",
        }
    ],
    "network": {
        "ip_pools": [
            {
                "name": "lab",
                "prefix": "10.0.0.0/22",
                "plane": "lab_data",
                "shared": True,
                "min_prefix_length": 23,
                "max_prefix_length": 30,
            },
            {
                "name": "mgmt-a",
                "prefix": "10.9.0.0/24",
                "plane": "management",
                "tenants": ["tenant-a"],
                "max_prefix_length": 28,
            },
        ],
        "vxlan_vnis": [{"first": 5000, "last": 5001}],
        "vrf_limit": 3,
        "dns_zone": "range.test.internal",
    },
}

SITE_B: dict[str, Any] = {
    "name": "site-b",
    "provider": "esxi",
    "isolation_tier": 3,
    "adapter_families": ["compute", "network"],
    "esxi": {
        "vcenter": {
            "endpoint": "vc.site-b.test.internal",
            "credentials": {"ref": "secret://sites/site-b/vcenter"},
        },
        "datacenter": "dc1",
        "clusters": [{"name": "c1", "vcpu": 8, "memory_mb": 32768}],
        "datastores": [{"name": "ds1", "free_gb": 100, "clusters": ["c1"]}],
        "template_locations": [{"name": "tpl", "folder": "/dc1/vm/templates"}],
        "range_folder": "/dc1/vm/range",
        "range_resource_pool": "/dc1/host/c1/Resources/range",
        "distributed_switch": {"name": "vds1", "range_vlans": [{"first": 100, "last": 103}]},
    },
    "duts": [{"id": "dut-1", "vendor": "acme", "model": "IPS 1", "interfaces": ["e1"]}],
    "network": {
        "ip_pools": [
            {"name": "lab", "prefix": "10.0.0.0/22", "plane": "lab_data", "shared": True},
        ],
        "vrf_limit": 2,
    },
}

INVENTORY_DATA: dict[str, Any] = {"sites": [SITE_A, SITE_B]}

QUOTAS = StaticQuotaLimits(
    {
        "tenant-a": QuotaRequest(
            vcpu=1000,
            memory_mb=10_000_000,
            storage_gb=100_000,
            physical_duts=10,
            generator_ports=10,
            licenses=10,
            access_grants=10,
        ),
        "tenant-b": QuotaRequest(
            vcpu=1000,
            memory_mb=10_000_000,
            storage_gb=100_000,
            physical_duts=10,
            generator_ports=10,
            licenses=10,
            access_grants=10,
        ),
        "tenant-small": QuotaRequest(vcpu=4, memory_mb=8192, storage_gb=50, physical_duts=1),
    },
    projects={("tenant-a", "proj-tight"): QuotaRequest(vcpu=2, memory_mb=4096, storage_gb=10)},
)


def inventory_data() -> dict[str, Any]:
    return copy.deepcopy(INVENTORY_DATA)


def window(start_h: float, end_h: float) -> TimeWindow:
    return TimeWindow(start=BASE + timedelta(hours=start_h), end=BASE + timedelta(hours=end_h))


def request(**overrides: Any) -> ReservationRequest:
    data: dict[str, Any] = {
        "tenant": "tenant-a",
        "owner": "alice",
        "site": "site-a",
        "window": window(0, 4),
    }
    data.update(overrides)
    return ReservationRequest.parse(data)


@dataclass
class Env:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    store: InventoryStore
    inventory: Inventory
    reservations: ReservationService
    allocations: AllocationService


StoreFactory = Callable[[], InventoryStore]


@pytest.fixture(params=["memory", "sqlite"])
def store_factory(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[StoreFactory]:
    opened: list[SqliteInventoryStore] = []

    def make() -> InventoryStore:
        if request.param == "memory":
            return InMemoryInventoryStore()
        store = SqliteInventoryStore(tmp_path / "inventory.db")
        opened.append(store)
        return store

    yield make
    for store in opened:
        store.close()


def build_env(
    store: InventoryStore,
    *,
    approvals: ApprovalGate | None = None,
    clock: FixedClock | None = None,
    ids: SequentialIdFactory | None = None,
) -> Env:
    clock = clock or FixedClock()
    ids = ids or SequentialIdFactory()
    audit = RecordingAuditSink()
    inventory = Inventory.parse(inventory_data())
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=QUOTAS,
        approvals=approvals if approvals is not None else NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=audit
    )
    return Env(clock, ids, audit, store, inventory, reservations, allocations)


@pytest.fixture
def env(store_factory: StoreFactory) -> Env:
    return build_env(store_factory())
