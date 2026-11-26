"""Sealed capability manifests for the four stimulus adapters (plan §5.2).

Each adapter ships one sealed :class:`CapabilityManifest`. They share the traffic/attack
operation set and the stimulus error codes; they differ in tool profile, accepted input
kinds, safety class, budgets and required approvals. Sealing sets the checksum; approval
(at least one ``security_approver``) is the registry's / caller's act, not the adapter's.
"""

from __future__ import annotations

from typing import Any

from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.operations import operations_for
from cyberrange.domain import AdapterFamily
from cyberrange.stimulus.safety import STIMULUS_ERROR_CODES

STIMULUS_VERSION = "1.0.0"

_LIFECYCLE_CALLBACKS = [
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
]

_RETRY = {
    "max_attempts": 3,
    "backoff_seconds": 1,
    "retryable_error_codes": ["provider_error", "provider_timeout"],
}

_COMPLETENESS = [
    {
        "name": "ground_truth_present",
        "description": "A scored run must have an exported ground-truth record with a digest.",
    },
    {
        "name": "timing_recorded",
        "description": "Start, elapsed and planned durations must be recorded for every run.",
    },
]


def stimulus_manifest(
    *,
    name: str,
    provider: str,
    description: str,
    capabilities: list[str],
    tool: dict[str, Any],
    inputs: dict[str, Any],
    safety_class: str,
    safety_limits: dict[str, Any],
    required_approvals: list[str],
    result_schema: list[dict[str, Any]],
    artifact_types: list[str],
    version: str = STIMULUS_VERSION,
) -> CapabilityManifest:
    """Build and seal the manifest of one stimulus adapter."""
    data = {
        "name": name,
        "version": version,
        "family": AdapterFamily.TRAFFIC_ATTACK,
        "provider": provider,
        "description": description,
        "operations": list(operations_for(AdapterFamily.TRAFFIC_ATTACK, include_universal=True)),
        "capabilities": capabilities,
        "tool": tool,
        "inputs": inputs,
        "policy": {
            "safety_class": safety_class,
            "required_approvals": required_approvals,
            "safety_limits": safety_limits,
            "secret_references": ["engine_control"],
            "egress": {"mode": "range_only"},
            "stop_semantics": "immediate",
            "max_stop_seconds": 30,
            "cleanup_method": "tool_cleanup",
        },
        "runtime": {
            "health_checks": ["engine_api"],
            "lifecycle_callbacks": _LIFECYCLE_CALLBACKS,
            "result_schema": result_schema,
            "artifact_types": artifact_types,
            "completeness_rules": _COMPLETENESS,
            "retry": _RETRY,
            "error_codes": list(STIMULUS_ERROR_CODES),
        },
    }
    return CapabilityManifest.parse(data).sealed()
