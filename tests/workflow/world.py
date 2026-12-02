"""A full in-memory world for the workflow tests: inventory, mock adapters at a site, the
compiler, and the workflow engine + range lifecycle service wired together.

The mock providers (and their receipt stores) live on the :class:`World`, independent of
the :class:`~cyberrange.workflow.WorkflowEngine`, so a test can discard the engine and
rebuild it from the same sqlite store while the "infrastructure" (the providers) keeps
existing - which is how "kill and resume" is exercised (acceptance 3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, MockSite, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import CompileResult, TopologyCompiler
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
    Inventory,
    InventoryStore,
    NoApprovalRequired,
    ReservationService,
    StaticQuotaLimits,
)
from cyberrange.topology import TopologyRevision
from cyberrange.workflow import (
    RangeLifecycleService,
    WorkflowEngine,
    WorkflowStore,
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


@dataclass
class World:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    inventory: Inventory
    reservations: ReservationService
    allocations: AllocationService
    registry: AdapterRegistry
    compiler: TopologyCompiler
    providers: dict[str, MockProvider]
    sites: dict[str, MockSite]
    wf_store: WorkflowStore
    engine: WorkflowEngine
    lifecycle: RangeLifecycleService

    def provider(self, site: str = "lab-1") -> MockProvider:
        return self.providers[site]

    def compile(
        self, revision: TopologyRevision, *, actor: str = "operator", **kw: Any
    ) -> CompileResult:
        return self.compiler.compile(revision, window=window(), actor=actor, **kw)

    def rebuild_engine(self, wf_store: WorkflowStore) -> None:
        """Replace the engine and lifecycle with fresh objects over ``wf_store`` (the same
        registry/providers), as if the control plane had restarted."""
        self.wf_store = wf_store
        self.engine = WorkflowEngine(
            store=wf_store,
            registry=self.registry,
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
        )
        self.lifecycle = RangeLifecycleService(
            store=wf_store,
            engine=self.engine,
            registry=self.registry,
            reservations=self.reservations,
            allocations=self.allocations,
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
            poc_guard=self.lifecycle._poc_guard,
        )


class AllowAllPocGuardForTests:
    """Test-only guard: no reservation is POC-bound. Production code never has a default; a
    test that is not about the POC guard gets this one explicitly (task T32)."""

    def refuses(self, reservation_id: str) -> bool:
        return False


def build_world(
    wf_store: WorkflowStore,
    inventory_store: InventoryStore,
    *,
    inventory: Inventory | None = None,
    clock: FixedClock | None = None,
    ids: SequentialIdFactory | None = None,
    audit: RecordingAuditSink | None = None,
    **lifecycle_kwargs: Any,
) -> World:
    """Wire a world. ``clock``/``ids``/``audit`` may be supplied so services built outside
    (the access services of T08) share the world's time, IDs and audit trail."""
    clock = clock if clock is not None else FixedClock()
    ids = ids if ids is not None else SequentialIdFactory()
    audit = audit if audit is not None else RecordingAuditSink()
    inventory = inventory if inventory is not None else inventory_of(mock_site("lab-1"))

    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    providers: dict[str, MockProvider] = {}
    sites: dict[str, MockSite] = {}
    for name in sorted(inventory.site_names):
        provider = MockProvider(site=name, ids=ids)
        provider.add_device("mock-ips-01", interfaces=["in0", "out0", "mgmt0"])
        site = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=lambda m: approve_manifest(m, clock, ids),
        )
        for adapter in site.adapters:
            registry.register(adapter.manifest, adapter, site=name)
        providers[name] = provider
        sites[name] = site

    reservations = ReservationService(
        inventory=inventory,
        store=inventory_store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=QUOTAS,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=inventory_store, clock=clock, ids=ids, audit=audit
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
    engine = WorkflowEngine(store=wf_store, registry=registry, clock=clock, ids=ids, audit=audit)
    lifecycle = RangeLifecycleService(
        store=wf_store,
        engine=engine,
        registry=registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=audit,
        **{"poc_guard": AllowAllPocGuardForTests(), **lifecycle_kwargs},
    )
    return World(
        clock=clock,
        ids=ids,
        audit=audit,
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        compiler=compiler,
        providers=providers,
        sites=sites,
        wf_store=wf_store,
        engine=engine,
        lifecycle=lifecycle,
    )
