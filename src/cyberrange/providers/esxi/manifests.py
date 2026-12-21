"""Capability manifests for the ESXi compute and network adapters (sealed, unapproved).

Each lists only the normalized operations amendment A1's vCenter + VDS environment
supports: the compute adapter clones from an approved template, reconfigures, snapshots,
reverts, powers and deletes VMs (no bare ``vm.create`` — there is no image path without a
template — and no container primitive); the network adapter creates one VLAN-tagged
distributed port group per segment, binds NICs, and sets up TAP mirrors. Neither offers
any route/ACL/NAT operation (those are L3 appliance concerns, not a VDS port group) or any
operation that could touch the distributed switch itself.

The telemetry adapter (T21) configures *simulated* collection on a collector VM the compute
adapter cloned: it records collection state and artifact references and never contacts a
collector or enters a guest. It offers the whole telemetry family and nothing that could
reach the vSphere inventory beyond reading it.
"""

from __future__ import annotations

from cyberrange.adapters import CapabilityManifest
from cyberrange.adapters.operations import UNIVERSAL_OPERATIONS
from cyberrange.domain import AdapterFamily

ESXI_PROVIDER = "esxi"
ESXI_VERSION = "1.0.0"

TEMPLATE_NOT_FOUND = "template_not_found"
VLAN_OUT_OF_RANGE = "vlan_out_of_range"
MIRRORING_NOT_PERMITTED = "mirroring_sessions_not_permitted"
NOT_A_COLLECTOR = "not_a_collector_vm"

#: A VM is a collector VM when it was cloned from the approved ``evidence-collector``
#: template (the catalog component of that name, or an image ``evidence-collector:<ver>``).
COLLECTOR_TEMPLATE = "evidence-collector"

COMPUTE_OPERATIONS: tuple[str, ...] = (
    *UNIVERSAL_OPERATIONS,
    "compute.vm.clone",
    "compute.workload.configure",
    "compute.workload.snapshot",
    "compute.workload.revert",
    "compute.snapshot.delete",
    "compute.workload.power_on",
    "compute.workload.power_cycle",
    "compute.workload.power_off",
    "compute.workload.delete",
)

#: Declared only by a site composed with ``suspend=True`` (the vCenter IaC path, T57): the
#: default manifest stays exactly what it was, so a site that does not opt in is refused
#: suspend/resume by the lifecycle layer, never silently served.
SUSPEND_OPERATIONS: tuple[str, ...] = ("compute.workload.suspend", "compute.workload.resume")
CUSTOMIZE_OS_OPERATIONS: tuple[str, ...] = ("compute.workload.customize_os",)

NETWORK_OPERATIONS: tuple[str, ...] = (
    *UNIVERSAL_OPERATIONS,
    "network.segment.create",
    "network.segment.delete",
    "network.port.bind",
    "network.port.unbind",
    "network.mirror.create",
    "network.mirror.delete",
)

TELEMETRY_OPERATIONS: tuple[str, ...] = (
    *UNIVERSAL_OPERATIONS,
    "telemetry.collector.attach",
    "telemetry.source.configure",
    "telemetry.collection.start",
    "telemetry.collection.pause",
    "telemetry.collection.stop",
    "telemetry.artifacts.export",
    "telemetry.source.remove",
    "telemetry.collector.detach",
)

SOURCE_KINDS: tuple[str, ...] = ("syslog", "endpoint", "flow", "pcap")

_COMMON_RUNTIME = {
    "lifecycle_callbacks": [
        "discover",
        "validate_placement",
        "reserve",
        "configure",
        "start",
        "observe",
        "stop",
        "export_artifacts",
        "release",
        "cleanup",
    ],
    "retry": {
        "max_attempts": 3,
        "backoff_seconds": 5,
        "retryable_error_codes": [
            "provider_error",
            "provider_timeout",
            "partial_create",
            "cleanup_failed",
        ],
    },
    "health_checks": ["vcenter_api"],
}

_COMMON_POLICY = {
    "safety_class": "standard_training",
    "safety_limits": {"max_duration_seconds": 86400},
    "secret_references": ["vcenter"],
    "stop_semantics": "immediate",
    "max_stop_seconds": 120,
    "cleanup_method": "delete_owned",
}


def esxi_compute_manifest(
    *, version: str = ESXI_VERSION, suspend: bool = False, customize_os: bool = False
) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the ESXi compute adapter. ``suspend`` also
    declares suspend and resume (T57); ``customize_os`` declares custom-node guest OS
    customization; the default manifest is unchanged."""
    return CapabilityManifest.parse(
        {
            "name": "esxi-compute",
            "version": version,
            "family": AdapterFamily.COMPUTE,
            "provider": ESXI_PROVIDER,
            "description": "Clones range VMs from approved vCenter templates onto a cluster, "
            "resource pool and datastore; snapshot/revert for range reset.",
            "operations": [
                *COMPUTE_OPERATIONS,
                *(SUSPEND_OPERATIONS if suspend else ()),
                *(CUSTOMIZE_OS_OPERATIONS if customize_os else ()),
            ],
            "capabilities": [
                "vm.clone",
                "snapshot",
                "revert",
                "power",
                *(["suspend"] if suspend else []),
                "reconfigure",
            ],
            "tool": {
                "tool_type": "hypervisor",
                "modes": ["vm"],
                "interfaces": ["vsphere_api"],
                "capacity": {"vm": 128},
                "locality": "site",
                "attachment_method": "vsphere_api",
            },
            "policy": _COMMON_POLICY,
            "runtime": {**_COMMON_RUNTIME, "error_codes": [TEMPLATE_NOT_FOUND]},
        }
    ).sealed()


def esxi_network_manifest(*, version: str = ESXI_VERSION) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the ESXi network adapter."""
    return CapabilityManifest.parse(
        {
            "name": "esxi-network",
            "version": version,
            "family": AdapterFamily.NETWORK,
            "provider": ESXI_PROVIDER,
            "description": "Creates one VLAN-tagged distributed port group per segment on the "
            "inventory-named VDS, binds NICs, and configures TAP mirror sessions or "
            "promiscuous port groups. Never touches the distributed switch itself.",
            "operations": list(NETWORK_OPERATIONS),
            "capabilities": [
                "segment",
                "vlan",
                "port.bind",
                "mirror.session",
                "mirror.promiscuous",
            ],
            "tool": {
                "tool_type": "virtual_switch",
                "protocols": ["ethernet", "ieee8021q"],
                "capacity": {"portgroup": 256},
                "locality": "site",
                "attachment_method": "vsphere_api",
            },
            "policy": _COMMON_POLICY,
            "runtime": {
                **_COMMON_RUNTIME,
                "error_codes": [VLAN_OUT_OF_RANGE, MIRRORING_NOT_PERMITTED],
            },
        }
    ).sealed()


def esxi_telemetry_manifest(*, version: str = ESXI_VERSION) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the ESXi telemetry adapter."""
    return CapabilityManifest.parse(
        {
            "name": "esxi-telemetry",
            "version": version,
            "family": AdapterFamily.TELEMETRY,
            "provider": ESXI_PROVIDER,
            "description": "Configures simulated syslog, endpoint, flow and pcap collection on "
            "collector VMs the compute adapter cloned for the same reservation (ownership "
            "proven against the vSphere inventory). Collection state and artifact references "
            "are provider-neutral and simulated: no guest operation, no collector protocol.",
            "operations": list(TELEMETRY_OPERATIONS),
            "capabilities": list(SOURCE_KINDS),
            "tool": {
                "tool_type": "collector",
                "modes": ["simulated"],
                "interfaces": ["vsphere_inventory"],
                "capacity": {"collector": 64, "telemetry_source": 512},
                "locality": "site",
                "attachment_method": "evidence_plane",
            },
            "policy": _COMMON_POLICY,
            "runtime": {
                **_COMMON_RUNTIME,
                "artifact_types": list(SOURCE_KINDS),
                "error_codes": [NOT_A_COLLECTOR],
            },
        }
    ).sealed()
