"""Policy-approved launch (decision D14, plan §11).

A launch of a scenario in the lowest safety class (``standard_training``) that meets the
class's execution requirements and fits the quota is approved by rule: the decision is an
``allow`` that records the rule ID ``launch.auto_approve.standard_training`` instead of
naming approvers. Every higher class is decided exactly as :func:`evaluate_safety` decides
it (the plan §11 approver roles, which no custom or platform role can satisfy), and the
``prohibited`` class stays rejected. Exceeding the quota denies a launch of any class.

This decides the *approval* of a launch only; whether the principal may ask for it at all is
the authorization question (``run.create``, ``range.provision``), asked separately.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from cyberrange.domain import PolicyRef, Principal, QuotaRequest, SafetyClass, canonical_hash
from cyberrange.policy.approvals import Approval
from cyberrange.policy.bundle import LAUNCH_RULE_STANDARD_TRAINING, PolicyBundle
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision
from cyberrange.policy.quotas import QuotaQuery, evaluate_quota
from cyberrange.policy.safety import SafetyContext, evaluate_safety

RULE_LAUNCH_QUOTA = "launch.quota_exceeded"
RULE_LAUNCH_TENANT = "launch.tenant_mismatch"


def evaluate_launch(
    bundle: PolicyBundle,
    policy: PolicyRef,
    principal: Principal,
    context: SafetyContext,
    requested: QuotaRequest,
    approvals: Sequence[Approval] = (),
    *,
    project: str | None = None,
    tenant_in_use: QuotaRequest | None = None,
    project_in_use: QuotaRequest | None = None,
    at: datetime,
) -> PolicyDecision:
    """Decide whether a launch may proceed, by rule or with the §11 approvals."""
    safety = evaluate_safety(bundle, policy, context, approvals, at=at)
    if principal.tenant != context.tenant:
        return make_decision(
            kind=DecisionKind.SAFETY,
            effect=Effect.DENY,
            subject=safety.subject,
            reasons=["the principal belongs to a different tenant from the launch"],
            rule_ids=[RULE_LAUNCH_TENANT],
            policy=policy,
            input_hash=canonical_hash({"safety": safety.input_hash, "principal": principal}),
        )
    if context.safety_class is SafetyClass.PROHIBITED or safety.effect is Effect.DENY:
        return safety
    quota = evaluate_quota(
        bundle.quotas,
        policy,
        QuotaQuery(
            principal=principal,
            tenant=context.tenant,
            project=project,
            requested=requested,
            tenant_in_use=tenant_in_use or QuotaRequest(),
            project_in_use=project_in_use or QuotaRequest(),
        ),
    )
    if quota.effect is not Effect.ALLOW:
        return make_decision(
            kind=DecisionKind.SAFETY,
            effect=Effect.DENY,
            subject=safety.subject,
            reasons=[f"launch is outside quota: {r}" for r in quota.reasons],
            rule_ids=[RULE_LAUNCH_QUOTA, *quota.rule_ids],
            policy=policy,
            input_hash=canonical_hash(
                {"safety": safety.input_hash, "quota": quota.input_hash, "kind": "launch"}
            ),
        )
    if safety.allowed or context.safety_class not in bundle.launch.auto_approve_classes:
        return safety
    return make_decision(
        kind=DecisionKind.SAFETY,
        effect=Effect.ALLOW,
        subject=safety.subject,
        reasons=[
            f"{context.safety_class.value} launch within quota is approved by rule "
            f"{LAUNCH_RULE_STANDARD_TRAINING}",
            *safety.reasons[:1],
        ],
        rule_ids=[LAUNCH_RULE_STANDARD_TRAINING, *safety.rule_ids[:1], *quota.rule_ids],
        policy=policy,
        input_hash=canonical_hash(
            {"safety": safety.input_hash, "quota": quota.input_hash, "kind": "launch"}
        ),
    )
