"""Building the run manifest from an approved stimulus plan (plan §6.2 step 5, §9).

The manifest pins everything that determines the run: the topology and test-case revisions,
the adapters (name, version, capability-manifest hash), the profiles, the seed, the limits,
the policy bundle version, the schedule and the correlation ID. Approvals are bound to
:meth:`RunManifest.compute_hash`; the signature covers approvals too
(:meth:`RunManifest.signing_hash`). The controller's monitor thresholds are pinned into the
manifest ``parameters`` so a signed run cannot be loosened afterwards.

Two runs built from the same plan, seed and request differ only in run ID, correlation ID
and timestamps: every other field is derived deterministically from the plan.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from cyberrange.domain import (
    PhasePlan,
    PolicyRef,
    ProfilePin,
    RevisionRef,
    Role,
    RunManifest,
    RunPhase,
    RunSchedule,
    SafetyClass,
    TimeWindow,
)
from cyberrange.policy import PolicyEngine
from cyberrange.runs.errors import RunPreconditionError
from cyberrange.runs.models import PROFILE_VERSION, RunRequest
from cyberrange.testcases import StimulusPlan


def required_approver_roles(policy: PolicyEngine, plan: StimulusPlan) -> tuple[Role, ...]:
    """The approver roles a run of ``plan`` needs: the safety class's roles plus any the
    resolver's approval requirement names. Empty only if policy requires none."""
    roles: set[Role] = set(policy.required_approver_roles(plan.safety_class))
    if plan.approval_requirement is not None:
        roles |= set(plan.approval_requirement.required_approver_roles)
    return tuple(sorted(roles))


def total_phase_seconds(manifest: RunManifest) -> int:
    return sum(p.duration_seconds for p in manifest.schedule.phases)


def build_manifest(
    request: RunRequest,
    *,
    run_id: str,
    correlation_id: str,
    policy: PolicyRef,
    test_case_ref: RevisionRef,
    now: datetime,
) -> RunManifest:
    """The unsigned, unapproved manifest for ``request`` (a ``Draft`` run)."""
    plan = request.plan
    thresholds = request.thresholds
    profiles: list[ProfilePin] = []
    for binding in plan.bindings:
        if binding.profile is None:
            raise RunPreconditionError(
                f"requirement {binding.requirement_id} names no profile; a run pins every profile",
                code="profile_required",
                details={"requirement": binding.requirement_id},
            )
        profiles.append(
            ProfilePin(adapter=binding.adapter.name, name=binding.profile, version=PROFILE_VERSION)
        )
    targets = sorted({node for b in plan.bindings for node in b.destination_nodes})
    phases = (
        PhasePlan(phase=RunPhase.HEALTH_CHECK, duration_seconds=thresholds.health_check_seconds),
        *(PhasePlan(phase=p.phase, duration_seconds=p.duration_seconds) for p in plan.phases),
    )
    total = sum(p.duration_seconds for p in phases)
    window = TimeWindow(
        start=request.starts_at,
        end=request.starts_at + timedelta(seconds=total + thresholds.schedule_margin_seconds),
    )
    parameters: dict[str, object] = {
        "enforcement_mode": plan.enforcement_mode.value,
        "bundle_size": len(plan.bindings),
        **thresholds.to_parameters(),
    }
    overrides = tuple(
        f"{k}={'true' if v else 'false'}" for k, v in sorted(request.expect_detect.items())
    )
    if overrides:
        parameters["expect_detect_overrides"] = overrides
    # Everything that changes what runs is pinned in the signed manifest, not only in the
    # (unsigned) stored request: the Active range and the snapshot receipts per target.
    if request.range_id is not None:
        parameters["range_id"] = request.range_id
    if request.snapshot_receipts:
        parameters["snapshot_receipts"] = tuple(
            f"{node}={receipt}" for node, receipt in sorted(request.snapshot_receipts.items())
        )
    stop_authority = (
        request.requested_by.id if plan.safety_class is SafetyClass.LIVE_FIRE_POC else None
    )
    return RunManifest.parse(
        {
            "run_id": run_id,
            "tenant": request.tenant,
            "reservation_id": request.reservation_id,
            "correlation_id": correlation_id,
            "safety_class": plan.safety_class,
            "control_class": plan.control_class,
            "topology": plan.topology_revision,
            "test_case": test_case_ref,
            "test_case_variant": plan.test_case.variant_id,
            "stimulus_plan_hash": plan.compute_hash(),
            "targets": tuple(targets),
            "adapters": plan.adapters,
            "profiles": tuple(profiles),
            "seed": request.seed,
            "parameters": parameters,
            "limits": plan.limits,
            "policy": policy,
            "schedule": RunSchedule(window=window, phases=phases),
            "stop_authority": stop_authority,
            "created_at": now,
        }
    )
