"""MITRE Caldera: simulated driver and adapter (plan §5, §6.3, §10.3 safeguards).

Caldera runs coordinated, time-sequenced adversary emulation inside the range. This driver
is simulated: it deploys no controller and no agent and runs no ability. Its controller and
agents are modelled as range-owned targets only (no uncontrolled external route). It
accepts an *approved adversary profile and planner reference* (identifiers only), and
records operation status, the ATT&CK mapping, per-agent evidence, and a stop and cleanup
receipt.
"""

from __future__ import annotations

from cyberrange.adapters import AdapterRejectedError
from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.stimulus.driver import ResolvedConfig, SimulatedDriver
from cyberrange.stimulus.manifests import stimulus_manifest
from cyberrange.stimulus.records import GroundTruthEvent, GroundTruthRecord, StopReason
from cyberrange.stimulus.safety import (
    ADVERSARY_NOT_APPROVED,
    PLANNER_NOT_APPROVED,
    require_targets,
)

APPROVED_PLANNERS = frozenset({"atomic", "batch", "sequential"})


class Adversary:
    """Vetted adversary-profile metadata (identifiers only)."""

    def __init__(self, name: str, technique_ids: tuple[str, ...], planners: frozenset[str]) -> None:
        self.name = name
        self.technique_ids = technique_ids
        self.planners = planners


APPROVED_ADVERSARIES: dict[str, Adversary] = {
    "discovery-baseline": Adversary(
        "Discovery baseline",
        ("T1082", "T1016", "T1057"),
        frozenset({"sequential", "batch"}),
    ),
    "credential-access-lite": Adversary(
        "Credential access (lite)",
        ("T1003.001", "T1552.001"),
        frozenset({"sequential"}),
    ),
    "lateral-movement-demo": Adversary(
        "Lateral movement demo",
        ("T1021.001", "T1021.002", "T1570"),
        frozenset({"atomic", "sequential"}),
    ),
}


def caldera_manifest() -> CapabilityManifest:
    return stimulus_manifest(
        name="caldera",
        provider="caldera",
        description="Simulated MITRE Caldera multi-step adversary emulation (in-range only).",
        capabilities=["adversary.profile", "planner", "multi_step", "agent.evidence"],
        tool={
            "tool_type": "adversary_emulation",
            "modes": ["operation"],
            "capacity": {"engine": 8},
            "locality": "in_range",
            "os_requirements": ["windows", "linux"],
            "attachment_method": "in_range_controller",
        },
        inputs={
            "accepts": [InputKind.ADVERSARY_PROFILE],
            "supports_seed": True,
            "duration_seconds": [1, 1800],
            "destination_roles": ["endpoint"],
        },
        safety_class="controlled_validation",
        safety_limits={"max_duration_seconds": 1800},
        required_approvals=["security_approver", "test_owner"],
        result_schema=[
            {"name": "operation_status", "type": "string"},
            {"name": "steps", "type": "integer", "unit": "count"},
            {"name": "agents", "type": "integer", "unit": "count"},
        ],
        artifact_types=["ground_truth"],
    )


class CalderaDriver(SimulatedDriver):
    name = "caldera"
    input_kinds = (InputKind.ADVERSARY_PROFILE,)

    def validate_config(self, config: ResolvedConfig, targets: list[ProviderResource]) -> None:
        require_targets(targets, "adversary-emulation")
        adversary = APPROVED_ADVERSARIES.get(config.adversary_profile or "")
        if adversary is None:
            raise AdapterRejectedError(
                "adversary profile is not in the approved allowlist; nothing is substituted",
                code=ADVERSARY_NOT_APPROVED,
                details={"adversary_profile": config.adversary_profile},
            )
        planner = config.planner or "sequential"
        if planner not in APPROVED_PLANNERS or planner not in adversary.planners:
            raise AdapterRejectedError(
                "planner is not approved for this adversary profile",
                code=PLANNER_NOT_APPROVED,
                details={"planner": planner},
            )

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
        rng = self.rng(config, "caldera")
        adversary = APPROVED_ADVERSARIES[config.adversary_profile or ""]
        steps = adversary.technique_ids
        completed = len(steps)
        if planned_seconds > 0 and elapsed_seconds < planned_seconds:
            completed = max(0, len(steps) * elapsed_seconds // planned_seconds)
        events: list[GroundTruthEvent] = []
        agents = sorted(config.targets)
        for index, technique_id in enumerate(steps):
            agent = agents[index % len(agents)] if agents else "agent"
            if index >= completed:
                status = "pending"
            else:
                status = "success" if rng.random() > 0.1 else "failed"
            events.append(
                GroundTruthEvent(
                    phase="stimulus",
                    name=f"step-{index}:{technique_id}",
                    status=status,
                    technique_id=technique_id,
                    detail=f"agent={agent}",
                    metrics={"agent": agent},
                )
            )
        operation_status = "finished" if completed == len(steps) else "stopped"
        if completed == 0:
            cleanup_state = "not_required"  # nothing ran, so nothing to clean up
        else:
            cleanup_state = "completed" if operation_status == "finished" else "partial"
        counters = {
            "operation_status": operation_status,
            "steps": len(steps),
            "executed": completed,
            "agents": len(agents),
            "planner": config.planner or "sequential",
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
            attack_mapping=tuple(steps),
            cleanup_state=cleanup_state,
            telemetry_references=tuple(f"agent-log:{a}" for a in agents),
        )


def caldera_driver() -> CalderaDriver:
    return CalderaDriver(caldera_manifest())


from cyberrange.stimulus.base import StimulusAdapter  # noqa: E402


class CalderaAdapter(StimulusAdapter):
    """Caldera traffic/attack adapter (simulated driver)."""
