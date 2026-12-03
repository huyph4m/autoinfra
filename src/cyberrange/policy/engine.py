"""The policy engine: one pure, deterministic entry point over a :class:`PolicyBundle`.

The engine holds no mutable state and reads no clock: the evaluation time is always an
argument. Every method returns a :class:`PolicyDecision` stamped with the bundle version
and hash. :func:`decision_audit_event` turns a decision into an audit event for callers
that record policy outcomes (plan §8.1: access-policy violations are audited).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    Clock,
    EgressRule,
    IdFactory,
    PolicyRef,
    Principal,
    QuotaRequest,
    Role,
    SafetyClass,
    canonical_hash,
)
from cyberrange.policy.actions import Action
from cyberrange.policy.approvals import Approval, ApprovalRequest, evaluate_request
from cyberrange.policy.authorization import (
    AuthorizationRequest,
    ResourceContext,
    evaluate_authorization,
)
from cyberrange.policy.bundle import PolicyBundle, load_default_bundle
from cyberrange.policy.catalog import NoCustomRoles, RoleResolver
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision
from cyberrange.policy.egress import (
    EgressContext,
    EgressRequest,
    evaluate_egress,
    evaluate_egress_rules,
)
from cyberrange.policy.launch import evaluate_launch
from cyberrange.policy.quotas import (
    BundleApprovalGate,
    BundleQuotaLimits,
    QuotaQuery,
    evaluate_quota,
)
from cyberrange.policy.safety import SafetyContext, evaluate_safety


class PolicyEngine:
    """Evaluates authorization, safety, approvals, egress and quotas against one bundle."""

    def __init__(self, bundle: PolicyBundle, roles: RoleResolver | None = None) -> None:
        self._bundle = bundle
        self._ref = bundle.ref
        self._roles: RoleResolver = roles or NoCustomRoles()

    @classmethod
    def default(cls, roles: RoleResolver | None = None) -> PolicyEngine:
        """An engine over the default bundle shipped with the package."""
        return cls(load_default_bundle(), roles)

    @property
    def bundle(self) -> PolicyBundle:
        return self._bundle

    @property
    def ref(self) -> PolicyRef:
        """Bundle version and content hash (what run manifests pin)."""
        return self._ref

    # -- authorization -------------------------------------------------------------------

    def authorize(
        self,
        principal: Principal,
        action: Action | str,
        resource: ResourceContext,
        *,
        at: datetime,
    ) -> PolicyDecision:
        """May ``principal`` perform ``action`` on ``resource`` at time ``at``?

        An action name outside :class:`Action` is denied (``default.unknown_action``).
        """
        try:
            known = Action(action)
        except ValueError:
            return make_decision(
                kind=DecisionKind.AUTHORIZATION,
                effect=Effect.DENY,
                subject=str(action)[:200] or "unknown",
                reasons=["unknown action"],
                rule_ids=["default.unknown_action"],
                policy=self._ref,
                input_hash=canonical_hash(
                    {"principal": principal, "action": str(action), "resource": resource, "at": at}
                ),
            )
        request = AuthorizationRequest(principal=principal, action=known, resource=resource, at=at)
        return evaluate_authorization(self._bundle, self._ref, request, self._roles)

    def require(
        self,
        principal: Principal,
        action: Action | str,
        resource: ResourceContext,
        *,
        at: datetime,
    ) -> PolicyDecision:
        """:meth:`authorize`, raising ``PolicyDeniedError`` unless the effect is allow."""
        return self.authorize(principal, action, resource, at=at).enforce()

    # -- safety and approvals ------------------------------------------------------------

    def required_approver_roles(self, safety_class: SafetyClass) -> tuple[Role, ...]:
        """Approver roles for a class; ``prohibited`` raises (it can never be approved)."""
        return self._bundle.safety.for_class(safety_class).approver_roles

    def evaluate_safety(
        self,
        context: SafetyContext,
        approvals: Sequence[Approval] = (),
        *,
        at: datetime,
    ) -> PolicyDecision:
        return evaluate_safety(self._bundle, self._ref, context, approvals, at=at)

    def evaluate_launch(
        self,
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
        """Approve a launch by rule (lowest class within quota) or require the §11 approvers."""
        return evaluate_launch(
            self._bundle,
            self._ref,
            principal,
            context,
            requested,
            approvals,
            project=project,
            tenant_in_use=tenant_in_use,
            project_in_use=project_in_use,
            at=at,
        )

    def evaluate_approval_request(
        self,
        request: ApprovalRequest,
        approvals: Sequence[Approval],
        *,
        subject_hash: str,
        at: datetime,
    ) -> PolicyDecision:
        return evaluate_request(self._ref, request, approvals, subject_hash=subject_hash, at=at)

    # -- egress --------------------------------------------------------------------------

    def evaluate_egress(self, request: EgressRequest, context: EgressContext) -> PolicyDecision:
        return evaluate_egress(self._bundle.egress, self._ref, request, context)

    def evaluate_egress_rules(
        self, rules: Sequence[EgressRule], context: EgressContext
    ) -> PolicyDecision:
        return evaluate_egress_rules(self._bundle.egress, self._ref, rules, context)

    # -- quotas --------------------------------------------------------------------------

    def quota_limits(self) -> BundleQuotaLimits:
        """Tenant/project limits in the shape the reservation service consumes."""
        return BundleQuotaLimits(self._bundle.quotas)

    def reservation_approval_gate(self) -> BundleApprovalGate:
        return BundleApprovalGate(self._bundle.quotas)

    def evaluate_quota(
        self,
        principal: Principal,
        requested: QuotaRequest,
        *,
        tenant: str,
        project: str | None = None,
        tenant_in_use: QuotaRequest | None = None,
        project_in_use: QuotaRequest | None = None,
    ) -> PolicyDecision:
        query = QuotaQuery(
            principal=principal,
            tenant=tenant,
            project=project,
            requested=requested,
            tenant_in_use=tenant_in_use or QuotaRequest(),
            project_in_use=project_in_use or QuotaRequest(),
        )
        return evaluate_quota(self._bundle.quotas, self._ref, query)


_OUTCOMES = {
    Effect.ALLOW: AuditOutcome.SUCCESS,
    Effect.DENY: AuditOutcome.DENIED,
    Effect.APPROVAL_REQUIRED: AuditOutcome.DENIED,
}


def decision_audit_event(
    decision: PolicyDecision,
    *,
    clock: Clock,
    ids: IdFactory,
    actor: str,
    tenant: str | None,
    correlation_id: str,
    subject_type: str = "policy_decision",
    subject_id: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """An ``policy.<kind>`` audit event recording ``decision`` (not emitted here)."""
    return AuditEvent.new(
        clock=clock,
        ids=ids,
        actor=actor,
        action=f"policy.{decision.kind.value}",
        subject_type=subject_type,
        subject_id=subject_id or decision.subject,
        tenant=tenant,
        correlation_id=correlation_id,
        outcome=_OUTCOMES[decision.effect],
        details={
            "effect": decision.effect.value,
            "evaluated": decision.subject,
            "reasons": list(decision.reasons),
            "rule_ids": list(decision.rule_ids),
            "required_approver_roles": [r.value for r in decision.required_approver_roles],
            "policy_version": decision.policy.version,
            "policy_hash": decision.policy.content_hash,
            "input_hash": decision.input_hash,
            **dict(details or {}),
        },
    )
