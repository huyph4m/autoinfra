"""ESXi site shapes for placement and container-realisation tests.

The compiler stays provider-neutral, so the planner (which only needs adapter *pins*) can
be driven on an ESXi-shaped site with the mock adapters bound to it. Full compilation on a
real ESXi provider path is T19's job and not exercised here.
"""

from __future__ import annotations

from typing import Any

from cyberrange.adapters import AdapterRegistry, RegisteredAdapter
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.domain import (
    AdapterFamily,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)


def esxi_site_dict(name: str, **overrides: Any) -> dict[str, Any]:
    site: dict[str, Any] = {
        "name": name,
        "provider": "esxi",
        "isolation_tier": 5,
        "adapter_families": ["compute", "network", "physical_lab", "telemetry"],
        "esxi": {
            "vcenter": {
                "endpoint": f"vc.{name}.internal",
                "credentials": {"ref": f"secret://sites/{name}/vcenter"},
            },
            "datacenter": "dc1",
            "clusters": [
                {"name": "range-cluster-a", "vcpu": 256, "memory_mb": 1048576},
                {"name": "range-cluster-b", "vcpu": 128, "memory_mb": 524288},
            ],
            "datastores": [
                {"name": "ds-01", "free_gb": 8000, "clusters": ["range-cluster-a"]},
                {
                    "name": "ds-02",
                    "free_gb": 4000,
                    "clusters": ["range-cluster-a", "range-cluster-b"],
                },
            ],
            "template_locations": [{"name": "tpl", "folder": "/dc1/vm/templates"}],
            "range_folder": "/dc1/vm/range",
            "range_resource_pool": "/dc1/host/range-cluster-a/Resources/range",
            "distributed_switch": {"name": "vds1", "range_vlans": [{"first": 2000, "last": 2999}]},
        },
        "network": {
            "ip_pools": [
                {
                    "name": "lab",
                    "prefix": "10.64.0.0/14",
                    "plane": "lab_data",
                    "shared": True,
                    "min_prefix_length": 22,
                    "max_prefix_length": 29,
                },
            ],
        },
    }
    site.update(overrides)
    return site


def build_esxi_registry(name: str) -> dict[AdapterFamily, RegisteredAdapter]:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    provider = MockProvider(site=name, ids=ids)
    site = build_mock_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve_manifest(m, clock, ids),
    )
    bound: dict[AdapterFamily, RegisteredAdapter] = {}
    for adapter in site.adapters:
        entry = registry.register(adapter.manifest, adapter, site=name)
        bound[adapter.family] = entry
    return bound
