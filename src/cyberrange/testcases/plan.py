"""The resolver's output: an explainable stimulus plan, or an explained non-result.

:func:`StimulusResolver.resolve` returns a :class:`Resolution` with one of three statuses:

* ``RESOLVED`` - a frozen :class:`StimulusPlan` (selected tools, role → node mapping,
  timing phases, rate ceilings, expected telemetry, the per-choice rationale, the rejected
  candidates, the fallback used, and the safety/approval and egress decisions).
* ``NEEDS_AUTHORING`` - one or more requirements have no eligible approved binding; each
  :class:`UnmetRequirement` names the gap and the rejected candidates. No plan (no silent
  fallback, plan §6.3).
* ``REJECTED`` - the test case cannot run against this topology for a structural or policy
  reason (a missing role or inspection path, a denied egress allowance, a denied safety
  class). Each :class:`Rejection` carries the reason and any policy decision. No plan.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar

from pydantic import Field, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.adapters import InputKind
from cyberrange.domain import (
    AdapterPin,
    ControlClass,
    CorrelationId,
    CyberRangeError,
    DomainModel,
    FrozenMap,
    IdPrefix,
    Name,
    NodeRole,
    RevisionRef,
    RunLimits,
    RunPhase,
    SafetyClass,
    UtcDatetime,
    prefixed_id,
)
from cyberrange.policy import PolicyDecision
from cyberrange.testcases.models import EnforcementMode, Tag
from cyberrange.testcases.revisions import TestCaseRef

StimulusPlanId = prefixed_id(IdPrefix.STIMULUS_PLAN)

Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
"""A stable snake_case code (a rejection reason, a candidate rejection code)."""

Reason = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class ResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    NEEDS_AUTHORING = "needs_authoring"
    REJECTED = "rejected"


class RejectedCandidate(DomainModel):
    """An adapter that was considered for a requirement but not chosen, and why."""

    adapter: Name
    version: str | None = None
    code: Code
    reason: Reason


class RequirementBinding(DomainModel):
    """How one requirement was bound to an adapter, with the full rationale."""

    requirement_id: Name
    input_kind: InputKind
    binding_rule: Name
    adapter: AdapterPin
    preferred: Name
    """The binding rule's preferred engine (may differ from the selected adapter)."""
    fallback_used: bool = False
    override_used: bool = False
    source_role: NodeRole | None = None
    destination_role: NodeRole | None = None
    source_nodes: tuple[Name, ...] = ()
    destination_nodes: tuple[Name, ...] = ()
    inspection_node: Name | None = None
    profile: Name | None = None
    rate_ceiling_pps: PositiveInt | None = None
    duration_seconds: PositiveInt | None = None
    volume_bytes: PositiveInt | None = None
    expected_telemetry: tuple[Tag, ...] = ()
    rationale: tuple[Reason, ...] = Field(min_length=1)
    rejected: tuple[RejectedCandidate, ...] = ()


class PhaseWindow(DomainModel):
    """One timing phase of the run the plan drives (plan §6.2 step 5)."""

    phase: RunPhase
    duration_seconds: PositiveInt


class StimulusPlan(DomainModel):
    """A frozen, explainable stimulus bundle for one test case against one topology.

    Two resolutions of the same inputs (test-case revision, topology revision, registered
    manifests, overrides) produce plans with the same :meth:`compute_hash`: ``id``,
    ``resolved_at`` and ``correlation_id`` are the only non-deterministic fields, and the
    derived policy decisions are excluded too, so a safety approval can bind to the plan
    hash without a circular dependency.
    """

    hash_exclude: ClassVar[frozenset[str]] = frozenset(
        {
            "id",
            "resolved_at",
            "correlation_id",
            "safety_decision",
            "approval_requirement",
            "egress_decision",
        }
    )

    id: StimulusPlanId  # type: ignore[valid-type]
    test_case: TestCaseRef
    topology_revision: RevisionRef
    tenant: Name
    scenario_family: Name
    control_class: ControlClass
    safety_class: SafetyClass
    enforcement_mode: EnforcementMode
    bindings: tuple[RequirementBinding, ...] = Field(min_length=1)
    adapters: tuple[AdapterPin, ...] = Field(min_length=1)
    phases: tuple[PhaseWindow, ...] = Field(min_length=1)
    limits: RunLimits
    expected_telemetry: tuple[Tag, ...] = ()
    safety_decision: PolicyDecision
    approval_requirement: PolicyDecision | None = None
    """Set when the safety class needs approval; carries the T03 decision (plan §6.2)."""
    egress_decision: PolicyDecision
    resolved_by: Name
    resolved_at: UtcDatetime
    correlation_id: CorrelationId

    @model_validator(mode="after")
    def _consistent(self) -> StimulusPlan:
        pins = {(p.name, p.version) for p in self.adapters}
        for binding in self.bindings:
            if (binding.adapter.name, binding.adapter.version) not in pins:
                raise PydanticCustomError(
                    "binding_adapter_unlisted",
                    "a binding uses an adapter not listed in adapters",
                )
        phase_orders = [p.phase.order for p in self.phases]
        if phase_orders != sorted(phase_orders) or len(set(phase_orders)) != len(phase_orders):
            raise PydanticCustomError(
                "phases_unordered", "phases must be in execution order and unique"
            )
        if self.approval_requirement is not None and not self.approval_requirement.needs_approval:
            raise PydanticCustomError(
                "approval_not_required",
                "approval_requirement is set but the decision does not require approval",
            )
        return self

    @property
    def needs_approval(self) -> bool:
        return self.approval_requirement is not None

    @property
    def uses_fallback(self) -> bool:
        return any(b.fallback_used for b in self.bindings)

    @property
    def uses_override(self) -> bool:
        return any(b.override_used for b in self.bindings)


class UnmetRequirement(DomainModel):
    """A requirement with no eligible approved binding (part of NEEDS_AUTHORING)."""

    requirement_id: Name
    input_kind: InputKind
    binding_rule: Name | None = None
    reason: Reason
    rejected: tuple[RejectedCandidate, ...] = ()


class Rejection(DomainModel):
    """A structural or policy reason the test case cannot run against this topology."""

    code: Code
    reason: Reason
    subject: Name | None = None
    decision: PolicyDecision | None = None
    diagnostics: tuple[Code, ...] = ()
    details: FrozenMap[str, str | tuple[str, ...]] = Field(default_factory=dict)
    """Machine-readable context, e.g. the eligible adapter set of a refused override."""


class Resolution(DomainModel):
    """The result of :meth:`StimulusResolver.resolve`."""

    status: ResolutionStatus
    plan: StimulusPlan | None = None
    unmet: tuple[UnmetRequirement, ...] = ()
    rejections: tuple[Rejection, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Resolution:
        if self.status is ResolutionStatus.RESOLVED:
            if self.plan is None or self.unmet or self.rejections:
                raise PydanticCustomError(
                    "resolved_shape", "a resolved result carries a plan and nothing else"
                )
        elif self.status is ResolutionStatus.NEEDS_AUTHORING:
            if self.plan is not None or not self.unmet:
                raise PydanticCustomError(
                    "needs_authoring_shape",
                    "needs_authoring carries unmet requirements and no plan",
                )
        elif self.plan is not None or not self.rejections:
            raise PydanticCustomError(
                "rejected_shape", "a rejected result carries rejections and no plan"
            )
        return self

    @property
    def resolved(self) -> bool:
        return self.status is ResolutionStatus.RESOLVED

    def require_plan(self) -> StimulusPlan:
        """The plan, or a :class:`CyberRangeError` explaining why there is none."""
        if self.plan is not None:
            return self.plan
        if self.status is ResolutionStatus.NEEDS_AUTHORING:
            unmet = ", ".join(u.requirement_id for u in self.unmet)
            raise CyberRangeError(
                f"no approved binding for requirement(s): {unmet}",
                code="needs_authoring",
                details={
                    "unmet": [
                        {"requirement": u.requirement_id, "reason": u.reason} for u in self.unmet
                    ]
                },
            )
        raise CyberRangeError(
            "; ".join(f"{r.code}: {r.reason}" for r in self.rejections),
            code="stimulus_plan_rejected",
            details={"rejections": [{"code": r.code, "reason": r.reason} for r in self.rejections]},
        )
