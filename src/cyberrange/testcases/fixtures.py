"""Stand-in capability manifests for the four stimulus tools (T11 not yet merged).

T11 ships the real TRex / Ostinato / Atomic Red Team / Caldera adapters and their signed
manifests. Until then, development and cross-package tests (and this package's own tests)
need approved traffic/attack manifests to resolve against. These are sealed, security-
approved **stub** manifests built from the real :class:`CapabilityManifest` model: metadata
only (operations, capability tags, input kinds, role and OS support, budgets) — no adapter
logic, no payloads. The resolver always resolves against whatever manifests are in the
registry, never against the names here, so swapping in the real T11 manifests needs no
resolver change.

Use :func:`stimulus_manifests` for the sealed-but-unapproved manifests, and
:func:`build_stimulus_registry` for a registry with them approved and registered as
site-independent catalogue entries.
"""

from __future__ import annotations

from typing import Any

from cyberrange.adapters import AdapterRegistry, CapabilityManifest
from cyberrange.adapters.operations import operations_for
from cyberrange.domain import (
    AdapterFamily,
    ApprovalRecord,
    AuditSink,
    Clock,
    IdFactory,
    IdPrefix,
    NullAuditSink,
    Role,
)

STUB_VERSION = "0.1.0-stub"

_SPECS: tuple[dict[str, Any], ...] = (
    {
        "name": "trex-traffic",
        "provider": "trex",
        "description": "TRex high-rate stateful/stateless traffic (stub manifest for T11).",
        "capabilities": [
            "high_rate",
            "pcap",
            "replay",
            "stateful",
            "stateless",
            "traffic_profile",
        ],
        "accepts": ["pcap", "traffic_profile"],
        "source_roles": ["generator"],
        "destination_roles": ["application", "database", "endpoint", "inline_dut", "traffic_sink"],
        "rate_pps": [1000, 40_000_000],
        "duration_seconds": [1, 86400],
        "capacity": {"port": 16, "rate_pps": 40_000_000},
        "safety_class": "standard_training",
        "artifact_types": ["throughput", "loss", "latency", "flow_counters"],
        "errors": ["profile_rejected", "rate_budget_exceeded"],
    },
    {
        "name": "ostinato",
        "provider": "ostinato",
        "description": "Ostinato protocol-aware packet crafting and replay (stub manifest).",
        "capabilities": [
            "crafted_stream",
            "packet_craft",
            "pcap",
            "protocol_variation",
            "replay",
            "traffic_profile",
        ],
        "accepts": ["crafted_stream", "pcap", "traffic_profile"],
        "source_roles": ["generator"],
        "destination_roles": ["application", "database", "inline_dut", "traffic_sink"],
        "rate_pps": [1, 5_000_000],
        "duration_seconds": [1, 86400],
        "capacity": {"port": 8, "rate_pps": 5_000_000},
        "safety_class": "standard_training",
        "artifact_types": ["stream_counters", "capture_refs"],
        "errors": ["stream_rejected"],
    },
    {
        "name": "atomic-red-team",
        "provider": "atomic_red_team",
        "description": "Atomic Red Team vetted endpoint techniques (stub manifest).",
        "capabilities": ["att_ck", "attack_technique", "endpoint_behavior"],
        "accepts": ["attack_technique", "endpoint_action"],
        "source_roles": [],
        "destination_roles": ["application", "database", "endpoint"],
        "os_requirements": ["linux", "macos", "windows"],
        "duration_seconds": [1, 7200],
        "capacity": {"endpoint": 64},
        "safety_class": "controlled_validation",
        "artifact_types": ["technique_result", "cleanup_state"],
        "errors": ["technique_not_allowed", "snapshot_required"],
    },
    {
        "name": "caldera",
        "provider": "caldera",
        "description": "MITRE Caldera coordinated adversary emulation (stub manifest).",
        "capabilities": ["adversary_emulation", "att_ck", "attack_technique", "multi_step"],
        "accepts": ["adversary_profile", "attack_technique", "endpoint_action"],
        "source_roles": [],
        "destination_roles": ["application", "endpoint"],
        "os_requirements": ["linux", "windows"],
        "duration_seconds": [1, 14400],
        "capacity": {"agent": 32},
        "safety_class": "controlled_validation",
        "artifact_types": ["operation_status", "attack_mapping", "agent_evidence"],
        "errors": ["profile_not_allowed", "agent_outside_range"],
    },
)


def _manifest(spec: dict[str, Any], *, version: str) -> CapabilityManifest:
    data = {
        "name": spec["name"],
        "version": version,
        "family": AdapterFamily.TRAFFIC_ATTACK,
        "provider": spec["provider"],
        "description": spec["description"],
        "operations": list(operations_for(AdapterFamily.TRAFFIC_ATTACK, include_universal=True)),
        "capabilities": spec["capabilities"],
        "tool": {
            "tool_type": spec["name"].replace("-", "_"),
            "capacity": spec.get("capacity", {}),
            "locality": "in_range",
            "licenses": spec.get("licenses", []),
            "os_requirements": spec.get("os_requirements", []),
            "attachment_method": "range_worker",
        },
        "inputs": {
            "accepts": spec["accepts"],
            "supports_seed": True,
            "source_roles": spec["source_roles"],
            "destination_roles": spec["destination_roles"],
            **({"rate_pps": spec["rate_pps"]} if "rate_pps" in spec else {}),
            **(
                {"duration_seconds": spec["duration_seconds"]} if "duration_seconds" in spec else {}
            ),
        },
        "policy": {
            "safety_class": spec["safety_class"],
            "safety_limits": {"max_duration_seconds": 86400, "max_rate_pps": 40_000_000},
            "egress": {"mode": "range_only"},
            "stop_semantics": "immediate",
            "max_stop_seconds": 30,
            "cleanup_method": "tool_cleanup",
        },
        "runtime": {
            "health_checks": ["engine_health"],
            "artifact_types": spec.get("artifact_types", []),
            "error_codes": spec["errors"],
        },
    }
    return CapabilityManifest.parse(data).sealed()


def stimulus_manifests(*, version: str = STUB_VERSION) -> tuple[CapabilityManifest, ...]:
    """The four sealed-but-unapproved stub manifests, sorted by name."""
    return tuple(_manifest(spec, version=version) for spec in _SPECS)


def approve(manifest: CapabilityManifest, *, clock: Clock, ids: IdFactory) -> CapabilityManifest:
    """Seal and approve ``manifest`` as a stand-in security approver (test/dev only)."""
    record = ApprovalRecord(
        approval_id=ids.new_id(IdPrefix.APPROVAL),
        approver="stimulus-security-approver",
        approver_role=Role.SECURITY_APPROVER,
        decided_at=clock.now(),
        subject_hash=manifest.content_hash(),
    )
    return manifest.approved_by(record)


def build_stimulus_registry(
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink | None = None,
    site: str | None = None,
    version: str = STUB_VERSION,
    include: tuple[str, ...] | None = None,
) -> AdapterRegistry:
    """A registry with the stub stimulus manifests approved and registered.

    ``include`` limits registration to those adapter names (for tests that remove an
    adapter); ``None`` registers all four. ``site=None`` registers site-independent
    catalogue entries (no adapter instance), which is what the resolver looks up by default.
    """
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit or NullAuditSink())
    for manifest in stimulus_manifests(version=version):
        if include is not None and manifest.name not in include:
            continue
        registry.register(approve(manifest, clock=clock, ids=ids), site=site)
    return registry
