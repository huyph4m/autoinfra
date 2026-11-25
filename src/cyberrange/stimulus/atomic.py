"""Atomic Red Team: simulated driver and adapter (plan §5, §6.3, §10.3 safeguards).

Atomic Red Team validates endpoint visibility and response with ATT&CK-aligned atomics.
This driver is simulated: it runs no atomic and executes no command. It accepts *vetted
technique IDs from an allowlist* (identifiers only, never executable atomics), runs them
only against named range-owned endpoints, enforces OS prerequisites, the safety tier and
the snapshot-before rule, and records the technique result, timestamps, cleanup state and
endpoint telemetry references.
"""

from __future__ import annotations

from cyberrange.adapters import AdapterRejectedError
from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.stimulus.driver import ResolvedConfig, SimulatedDriver
from cyberrange.stimulus.manifests import stimulus_manifest
from cyberrange.stimulus.records import GroundTruthEvent, GroundTruthRecord, StopReason
from cyberrange.stimulus.safety import (
    TECHNIQUE_NOT_APPROVED,
    enforce_os_prerequisite,
    require_snapshot,
    require_targets,
)


class Technique:
    """Vetted technique metadata (identifiers only). ``requires_snapshot`` enforces the
    snapshot-before rule; ``os`` is the OS prerequisite set."""

    def __init__(self, name: str, os: tuple[str, ...], requires_snapshot: bool = False) -> None:
        self.name = name
        self.os = os
        self.requires_snapshot = requires_snapshot


# A small, vetted allowlist (metadata only). Keys are ATT&CK technique IDs.
APPROVED_TECHNIQUES: dict[str, Technique] = {
    "T1059.001": Technique("PowerShell", ("windows",), requires_snapshot=True),
    "T1059.004": Technique("Unix Shell", ("linux",)),
    "T1082": Technique("System Information Discovery", ("windows", "linux")),
    "T1016": Technique("System Network Configuration Discovery", ("windows", "linux")),
    "T1547.001": Technique("Registry Run Keys", ("windows",), requires_snapshot=True),
}


def atomic_manifest() -> CapabilityManifest:
    return stimulus_manifest(
        name="atomic-red-team",
        provider="atomic-red-team",
        description="Simulated Atomic Red Team ATT&CK endpoint-behaviour validation.",
        capabilities=["attack.technique", "endpoint.action", "snapshot.required"],
        tool={
            "tool_type": "endpoint_emulation",
            "modes": ["technique"],
            "capacity": {"engine": 16},
            "locality": "in_range",
            "os_requirements": ["windows", "linux"],
            "attachment_method": "in_range_runner",
        },
        inputs={
            "accepts": [InputKind.ATTACK_TECHNIQUE, InputKind.ENDPOINT_ACTION],
            "supports_seed": True,
            "duration_seconds": [1, 300],
            "destination_roles": ["endpoint"],
        },
        safety_class="controlled_validation",
        safety_limits={"max_duration_seconds": 300},
        required_approvals=["security_approver", "test_owner"],
        result_schema=[
            {"name": "techniques", "type": "integer", "unit": "count"},
            {"name": "successes", "type": "integer", "unit": "count"},
            {"name": "cleanup_state", "type": "string"},
        ],
        artifact_types=["ground_truth"],
    )


class AtomicRedTeamDriver(SimulatedDriver):
    name = "atomic-red-team"
    input_kinds = (InputKind.ATTACK_TECHNIQUE, InputKind.ENDPOINT_ACTION)

    def validate_config(self, config: ResolvedConfig, targets: list[ProviderResource]) -> None:
        require_targets(targets, "endpoint")
        if not config.technique_ids:
            raise AdapterRejectedError(
                "no technique IDs were requested", code=TECHNIQUE_NOT_APPROVED
            )
        for technique_id in config.technique_ids:
            technique = APPROVED_TECHNIQUES.get(technique_id)
            if technique is None:
                raise AdapterRejectedError(
                    "technique ID is not in the approved allowlist; nothing is substituted",
                    code=TECHNIQUE_NOT_APPROVED,
                    details={"technique_id": technique_id},
                )
            for node in targets:
                enforce_os_prerequisite(node, technique.os)
            if technique.requires_snapshot:
                require_snapshot(config.snapshot_receipt_id)

    def plan(
        self,
        config: ResolvedConfig,
        reservation_id: str,
        engine: str,
        *,
        elapsed_seconds: int,
        planned_seconds: int,
        stop_reason: StopReason,
    ) -> GroundTruthRecord:
        rng = self.rng(config, "atomic")
        # Techniques complete in planned order; a partial run executes a prefix in time.
        completed = len(config.technique_ids)
        if planned_seconds > 0 and elapsed_seconds < planned_seconds:
            completed = max(0, len(config.technique_ids) * elapsed_seconds // planned_seconds)
        events: list[GroundTruthEvent] = []
        successes = 0
        for index, technique_id in enumerate(config.technique_ids):
            if index >= completed:
                status = "not_executed"
            else:
                status = "success" if rng.random() > 0.15 else "blocked"
            if status == "success":
                successes += 1
            technique = APPROVED_TECHNIQUES[technique_id]
            for target in sorted(config.targets):
                events.append(
                    GroundTruthEvent(
                        phase="stimulus",
                        name=f"{technique_id}:{target}",
                        status=status,
                        technique_id=technique_id,
                        detail=technique.name,
                        metrics={"detection_expected": True},
                    )
                )
        if completed == 0:
            cleanup_state = "not_required"  # nothing ran, so nothing to clean up
        elif completed == len(config.technique_ids):
            cleanup_state = "completed"
        else:
            cleanup_state = "partial"
        counters = {
            "techniques": len(config.technique_ids),
            "executed": completed,
            "successes": successes,
            "cleanup_state": cleanup_state,
        }
        return GroundTruthRecord(
            tool=self.name,
            engine=engine,
            reservation_id=reservation_id,
            profile=config.profile,
            profile_version=config.profile_version,
            mode=config.mode,
            seed=config.seed,
            planned_seconds=planned_seconds,
            elapsed_seconds=elapsed_seconds,
            partial=elapsed_seconds < planned_seconds,
            stop_reason=stop_reason,
            counters=counters,
            events=tuple(events),
            attack_mapping=tuple(config.technique_ids),
            cleanup_state=cleanup_state,
            telemetry_references=tuple(f"edr:{t}" for t in sorted(config.targets)),
        )


def atomic_driver() -> AtomicRedTeamDriver:
    return AtomicRedTeamDriver(atomic_manifest())


from cyberrange.stimulus.base import StimulusAdapter  # noqa: E402


class AtomicRedTeamAdapter(StimulusAdapter):
    """Atomic Red Team traffic/attack adapter (simulated driver)."""
