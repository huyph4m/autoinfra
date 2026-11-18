"""Scenario safety classification gate (plan §11 safety classification table).

``evaluate_safety`` decides whether a scenario of a given class may execute:

* ``prohibited`` - always denied (rule ``safety.prohibited``). No approval, role or
  bundle setting changes that: the class has no configurable rule at all.
* otherwise the class's execution requirements are checked first (any failure is a
  denial, whatever approvals exist), then its approver roles: each needs a valid approval
  from a distinct approver, bound to the subject's content hash (missing ones give
  ``approval_required``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from pydantic import PositiveInt, field_validator

from cyberrange.domain import (
    ContentHash,
    DomainModel,
    Name,
    PolicyRef,
    SafetyClass,
    canonical_hash,
    ensure_utc,
)
from cyberrange.policy.approvals import Approval, SubjectId, evaluate_approvals
from cyberrange.policy.bundle import PolicyBundle, SafetyClassRule, SafetyRequirement
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision

RULE_PROHIBITED = "safety.prohibited"


class SafetyContext(DomainModel):
    """What the safety gate needs to know about a scenario (stimulus plan, run, charter)."""

    subject_type: Name
    subject_id: SubjectId
    subject_hash: ContentHash
    """Content hash of what is being approved; approvals must carry exactly this."""
    tenant: Name
    safety_class: SafetyClass
    requested_by: Name
    targets: tuple[Name, ...] = ()
    """Named, range-owned target nodes."""
    duration_seconds: PositiveInt | None = None
    rate_pps: PositiveInt | None = None
    range_isolated: bool = False
    """The scenario runs in an isolated range (validated topology, default-deny egress)."""
    charter_hash: ContentHash | None = None
    charter_approved: bool = False
    route_matrix_hash: ContentHash | None = None
    route_matrix_approved: bool = False
    stop_authority: Name | None = None
    active_operator: Name | None = None
    """The operator with active visibility of the execution."""

    @field_validator("targets")
    @classmethod
    def _targets(cls, targets: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(targets)))


def _requirement_failure(
    requirement: SafetyRequirement, rule: SafetyClassRule, ctx: SafetyContext
) -> str | None:
    match requirement:
        case SafetyRequirement.ISOLATED_RANGE:
            return None if ctx.range_isolated else "the scenario is not in an isolated range"
        case SafetyRequirement.NORMAL_RATE_LIMITS:
            if ctx.rate_pps is None:
                return "no rate limit is declared"
            return None  # the ceiling itself is checked for every class below
        case SafetyRequirement.NAMED_TARGET:
            return None if ctx.targets else "no named target"
        case SafetyRequirement.BOUNDED_DURATION:
            return None if ctx.duration_seconds is not None else "no bounded duration"
        case SafetyRequirement.POC_CHARTER:
            if ctx.charter_hash is None:
                return "no POC charter"
            return None if ctx.charter_approved else "the POC charter is not approved"
        case SafetyRequirement.ROUTE_MATRIX:
            if ctx.route_matrix_hash is None:
                return "no route matrix"
            return None if ctx.route_matrix_approved else "the route matrix is not approved"
        case SafetyRequirement.STOP_AUTHORITY:
            return None if ctx.stop_authority else "no named stop authority"
        case SafetyRequirement.OPERATOR_VISIBILITY:
            return None if ctx.active_operator else "no active operator visibility"
    return f"unknown requirement {requirement}"  # pragma: no cover - enum is closed


def evaluate_safety(
    bundle: PolicyBundle,
    policy: PolicyRef,
    context: SafetyContext,
    approvals: Sequence[Approval],
    *,
    at: datetime,
) -> PolicyDecision:
    """Apply the class's plan §11 rule to ``context`` with the given approvals."""
    moment = ensure_utc(at)
    subject = f"{context.safety_class.value}:{context.subject_type}:{context.subject_id}"
    if context.safety_class is SafetyClass.PROHIBITED:
        return make_decision(
            kind=DecisionKind.SAFETY,
            effect=Effect.DENY,
            subject=subject,
            reasons=[
                "prohibited scenarios (production targeting, arbitrary external scanning, "
                "destructive actions, uncontrolled Internet egress) are rejected by policy; "
                "they need a separate authorized program outside this platform"
            ],
            rule_ids=[RULE_PROHIBITED],
            policy=policy,
            input_hash=canonical_hash(
                {
                    "context": context,
                    "approvals": sorted(approvals, key=lambda a: a.id),
                    "at": moment,
                }
            ),
        )
    rule = bundle.safety.for_class(context.safety_class)
    failures: list[tuple[str, str]] = []
    for requirement in rule.requirements:
        problem = _requirement_failure(requirement, rule, context)
        if problem is not None:
            failures.append((f"{rule.id}.{requirement.value}", problem))
    if (
        rule.max_duration_seconds is not None
        and context.duration_seconds is not None
        and context.duration_seconds > rule.max_duration_seconds
    ):
        failures.append(
            (
                f"{rule.id}.duration_limit",
                f"duration {context.duration_seconds}s exceeds the class limit of "
                f"{rule.max_duration_seconds}s",
            )
        )
    if (
        rule.max_rate_pps is not None
        and context.rate_pps is not None
        and context.rate_pps > rule.max_rate_pps
    ):
        failures.append(
            (
                f"{rule.id}.rate_limit",
                f"rate {context.rate_pps} pps exceeds the class limit of {rule.max_rate_pps} pps",
            )
        )
    if failures:
        return make_decision(
            kind=DecisionKind.SAFETY,
            effect=Effect.DENY,
            subject=subject,
            reasons=[f"{context.safety_class.value}: {p}" for _, p in failures],
            rule_ids=[rule.id, *(r for r, _ in failures)],
            policy=policy,
            input_hash=canonical_hash(
                {
                    "context": context,
                    "approvals": sorted(approvals, key=lambda a: a.id),
                    "at": moment,
                }
            ),
        )
    decision = evaluate_approvals(
        policy,
        subject=subject,
        subject_hash=context.subject_hash,
        tenant=context.tenant,
        requested_by=context.requested_by,
        required_roles=rule.approver_roles,
        approvals=approvals,
        at=moment,
        kind=DecisionKind.SAFETY,
        rule_prefix=rule.id,
        context=context,
    )
    met = ", ".join(r.value for r in rule.requirements) or "none"
    return decision.evolve(
        rule_ids=(rule.id, *decision.rule_ids),
        reasons=(f"{context.safety_class.value} requirements met: {met}", *decision.reasons),
    )
