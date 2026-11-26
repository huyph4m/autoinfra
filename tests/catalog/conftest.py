from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
import yaml

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    QuotaRequest,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
    Topology,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    NoApprovalRequired,
    ReservationService,
    StaticQuotaLimits,
    sample_inventory,
)
from cyberrange.providers.esxi import FakeVSphereClient, build_esxi_adapters
from cyberrange.topology import RevisionStatus, TopologyRevision, ValidationReport

TENANT = "tenant-a"


@pytest.fixture(scope="session")
def components() -> ComponentCatalog:
    return ComponentCatalog.load_default()


@pytest.fixture(scope="session")
def templates(components: ComponentCatalog) -> TemplateCatalog:
    return TemplateCatalog.load_default(components)


def template_ids() -> list[str]:
    return [t.id for t in TemplateCatalog.load_default().templates()]


def boundary_params() -> list[tuple[str, str]]:
    """``(template id, case id)`` for the defaults and every boundary value."""
    params = []
    for template in TemplateCatalog.load_default().templates():
        for case in template.boundary_cases():
            params.append(
                (template.id, ",".join(f"{k}={v}" for k, v in case.items()) or "defaults")
            )
    return params


def boundary_case(template_id: str, case_id: str) -> dict[str, Any]:
    if case_id == "defaults":
        return {}
    template = TemplateCatalog.load_default().template(template_id)
    for case in template.boundary_cases():
        if ",".join(f"{k}={v}" for k, v in case.items()) == case_id:
            return case
    raise AssertionError(case_id)


# --------------------------------------------------------- small custom catalogs


def component_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "test-vm",
        "display_name": "Test VM",
        "category": "endpoints",
        "icon": "vm",
        "description": "A test VM.",
        "node_type": "vm",
        "role": "endpoint",
        "status": "approved",
        "images": [{"name": "img", "version": "1", "status": "approved", "default": True}],
        "port_types": ["data"],
    }
    data.update(overrides)
    return data


def components_yaml(*components: dict[str, Any]) -> str:
    return yaml.safe_dump({"schema_version": 1, "components": list(components)})


def template_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": 1,
        "id": "mini",
        "version": 1,
        "display_name": "Mini",
        "category": "trainee_sandbox",
        "icon": "sandbox",
        "description": "Minimal template.",
        "safety_class": "standard_training",
        "variables": {
            "count": {"type": "integer", "min": 1, "max": 3, "default": 1},
            "flavour": {"type": "enum", "allowed": ["a", "b"], "default": "a"},
        },
        "topology": {
            "name": "Mini",
            "nodes": [
                {
                    "item": {"id": "vm-{{i}}", "component": "generic-vm", "ports": [{"id": "p0"}]},
                    "repeat": {"var": "i", "count": "count"},
                }
            ],
        },
    }
    data.update(overrides)
    return copy.deepcopy(data)


def template_yaml(**overrides: Any) -> str:
    return yaml.safe_dump(template_data(**overrides))


# ------------------------------------------------------------------- compile env

QUOTAS = StaticQuotaLimits(
    {
        TENANT: QuotaRequest(
            vcpu=1000,
            memory_mb=10_000_000,
            storage_gb=1_000_000,
            physical_duts=20,
            generator_ports=20,
            licenses=20,
            access_grants=20,
        )
    }
)


def compile_env(kind: str) -> TopologyCompiler:
    """A compiler over a sample inventory (``mock`` or ``esxi``).

    The sample mock inventory has no access IP pool, which the trainee sandbox's access
    links need, so one is added here (the ESXi sample already has one). The ESXi provider
    ships no telemetry adapter, so the mock telemetry adapter is registered at the ESXi
    site for the collector node.
    """
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    inventory = sample_inventory(kind)
    if kind == "mock":
        data = inventory.to_data()
        data["sites"][0]["network"]["ip_pools"].append(
            {
                "name": "access",
                "prefix": "10.82.0.0/16",
                "plane": "access",
                "shared": True,
                "min_prefix_length": 24,
                "max_prefix_length": 29,
            }
        )
        inventory = Inventory.parse(data)
    site = inventory.sites[0].name

    def approve(manifest: Any) -> Any:
        return approve_manifest(manifest, clock, ids)

    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    mock = build_mock_adapters(
        MockProvider(site=site, ids=ids), clock=clock, ids=ids, audit=audit, approve=approve
    )
    if kind == "esxi":
        config = inventory.site(site).esxi
        assert config is not None
        client = FakeVSphereClient(config, site=site, ids=ids)
        client.connect()
        esxi = build_esxi_adapters(client, clock=clock, ids=ids, audit=audit, approve=approve)
        adapters = list(esxi.adapters) + [a for a in mock.adapters if a.family.value == "telemetry"]
    else:
        adapters = list(mock.adapters)
    for adapter in adapters:
        registry.register(adapter.manifest, adapter, site=site)
    store = InMemoryInventoryStore()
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
    return TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
    )


def approved_revision(topology: Topology, report: ValidationReport) -> TopologyRevision:
    at = DEFAULT_EPOCH
    return TopologyRevision(
        id="rev_t09main",
        topology_id="top_t09main",
        tenant=topology.tenant,
        status=RevisionStatus.APPROVED,
        number=1,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=at,
        updated_at=at,
        decided_by="approver",
        decided_at=at,
        validation=report,
    )


def window() -> TimeWindow:
    start = DEFAULT_EPOCH + timedelta(days=1)
    return TimeWindow(start=start, end=start + timedelta(hours=4))


Compile = Callable[[str], TopologyCompiler]
