"""Capability manifests of the mock adapters (sealed; approval is the caller's act)."""

from __future__ import annotations

from typing import Any

from cyberrange.adapters.connection_types import SIMULATED
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.mock.network import ACL_DEFAULT_ALLOW_FORBIDDEN, DEFAULT_ROUTE_FORBIDDEN
from cyberrange.adapters.mock.physical import CABLING_MISMATCH
from cyberrange.adapters.operations import operations_for
from cyberrange.domain import AdapterFamily

MOCK_VERSION = "1.0.0"

_COMMON_RUNTIME = {
    "lifecycle_callbacks": [
        "discover",
        "validate_placement",
        "reserve",
        "configure",
        "start",
        "observe",
        "pause",
        "stop",
        "export_artifacts",
        "release",
        "cleanup",
    ],
    "retry": {
        "max_attempts": 3,
        "backoff_seconds": 1,
        "retryable_error_codes": [
            "provider_error",
            "provider_timeout",
            "partial_create",
            "cleanup_failed",
        ],
    },
}

_SPECS: dict[AdapterFamily, dict[str, Any]] = {
    AdapterFamily.COMPUTE: {
        "name": "mock-compute",
        "description": "In-memory VMs and containers for tests and development.",
        "capabilities": ["vm.create", "vm.clone", "container", "snapshot", "power"],
        "tool": {
            "tool_type": "hypervisor",
            "modes": ["vm", "container"],
            "capacity": {"vm": 256, "container": 512},
            "locality": "site",
            "attachment_method": "provider_api",
        },
        "errors": ["provider_error"],
    },
    AdapterFamily.NETWORK: {
        "name": "mock-network",
        "description": "In-memory segments, bindings, routes, ACLs, NAT and mirrors.",
        "capabilities": [
            "segment",
            "vlan",
            "port.bind",
            "route",
            "acl",
            "nat",
            "mirror.session",
            "mirror.promiscuous",
        ],
        "tool": {
            "tool_type": "virtual_switch",
            "protocols": ["ethernet", "ipv4", "ipv6"],
            "capacity": {"segment": 512},
            "locality": "site",
            "attachment_method": "provider_api",
        },
        "errors": [DEFAULT_ROUTE_FORBIDDEN, ACL_DEFAULT_ALLOW_FORBIDDEN],
    },
    AdapterFamily.PHYSICAL_LAB: {
        "name": "mock-physical-lab",
        "description": "Simulated DUT inventory with leases, interface maps and PDU.",
        "capabilities": ["device.reserve", "cabling.validate", "pdu"],
        "tool": {
            "tool_type": "lab_manager",
            "locality": "physical",
            "attachment_method": "lab_api",
        },
        "errors": [CABLING_MISMATCH],
    },
    AdapterFamily.TELEMETRY: {
        "name": "mock-telemetry",
        "description": "Simulated collectors for syslog, endpoint, flow and pcap evidence.",
        "capabilities": ["syslog", "endpoint", "flow", "pcap"],
        "tool": {
            "tool_type": "collector",
            "capacity": {"collector": 64},
            "locality": "site",
            "attachment_method": "evidence_plane",
        },
        "artifact_types": ["syslog", "endpoint", "flow", "pcap"],
        "errors": ["provider_error"],
    },
}

MOCK_FAMILIES: tuple[AdapterFamily, ...] = tuple(_SPECS)


def mock_manifest(family: AdapterFamily, *, version: str = MOCK_VERSION) -> CapabilityManifest:
    """The sealed (checksummed) but not yet approved manifest of a mock adapter."""
    spec = _SPECS.get(family)
    if spec is None:
        raise KeyError(f"no mock adapter for family {family.value}")
    data = {
        "name": spec["name"],
        "version": version,
        "family": family,
        "provider": "mock",
        "description": spec["description"],
        "operations": list(operations_for(family, include_universal=True)),
        "capabilities": spec["capabilities"],
        "tool": spec["tool"],
        "connection": SIMULATED.to_data(),
        "policy": {
            "safety_class": "standard_training",
            "safety_limits": {"max_duration_seconds": 86400},
            "stop_semantics": "immediate",
            "max_stop_seconds": 30,
            "cleanup_method": "delete_owned",
        },
        "runtime": {
            **_COMMON_RUNTIME,
            "health_checks": ["provider_api"],
            "artifact_types": spec.get("artifact_types", []),
            "error_codes": spec["errors"],
        },
    }
    return CapabilityManifest.parse(data).sealed()
