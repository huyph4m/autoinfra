"""Quota policy primitives (plan §2 non-goals: no unbounded self-service).

* :class:`BundleQuotaLimits` serves the bundle's per-tenant and per-project limits with
  the ``tenant_limit`` / ``project_limit`` shape the inventory's reservation service
  consumes (its ``QuotaLimits`` protocol). A tenant without an entry has no limit and is
  denied there - never unlimited.
* :class:`BundleApprovalGate` answers ``requires_approval(request)`` for reservation
  requests (anything with a ``tenant`` attribute): approval is required unless the bundle
  turns it off or auto-approves the tenant.
* :func:`evaluate_quota` is the explainable decision: per-request limit for the
  principal's roles, and concurrent usage against the tenant and project limits.
"""

from __future__ import annotations

from typing import Protocol

from cyberrange.domain import (
    DomainModel,
    Name,
    PolicyRef,
    Principal,
    QuotaRequest,
    Role,
    canonical_hash,
)
from cyberrange.policy.bundle import QuotaPolicy
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision

RULE_WITHIN = "quota.within_limits"
RULE_NO_TENANT_LIMIT = "quota.no_tenant_limit"
RULE_TENANT_EXCEEDED = "quota.tenant_exceeded"
RULE_PROJECT_EXCEEDED = "quota.project_exceeded"
RULE_NO_ROLE_LIMIT = "quota.no_role_limit"
RULE_ROLE_EXCEEDED = "quota.role_exceeded"
RULE_TENANT_MISMATCH = "quota.tenant_mismatch"


class BundleQuotaLimits:
    """Tenant and project limits from a bundle's :class:`QuotaPolicy`."""

    def __init__(self, quotas: QuotaPolicy) -> None:
        self._quotas = quotas

    def tenant_limit(self, tenant: str) -> QuotaRequest | None:
        entry = self._quotas.tenant_entry(tenant)
        return None if entry is None else entry.limit

    def project_limit(self, tenant: str, project: str) -> QuotaRequest | None:
        entry = self._quotas.tenant_entry(tenant)
        if entry is None:
            return None
        found = next((p for p in entry.projects if p.project == project), None)
        return None if found is None else found.limit


class _HasTenant(Protocol):
    @property
    def tenant(self) -> str: ...


class BundleApprovalGate:
    """Reservation approval gate driven by the bundle. Requires approval by default."""

    def __init__(self, quotas: QuotaPolicy) -> None:
        self._quotas = quotas

    def requires_approval(self, request: _HasTenant) -> bool:
        if not self._quotas.reservation_approval_required:
            return False
        return request.tenant not in self._quotas.auto_approve_tenants


def role_limit(quotas: QuotaPolicy, roles: tuple[Role, ...]) -> QuotaRequest | None:
    """The per-request limit for a principal: per dimension, the most any of its roles
    allows (roles add permissions). ``None`` if none of the roles has a limit."""
    limits = [quotas.roles[r] for r in sorted(roles) if r in quotas.roles]
    if not limits:
        return None
    return QuotaRequest(
        **{
            name: max(getattr(limit, name) for limit in limits)
            for name in sorted(QuotaRequest.model_fields)
        }
    )


class QuotaQuery(DomainModel):
    """Inputs of a quota decision; its hash is the decision's ``input_hash``."""

    principal: Principal
    tenant: Name
    project: Name | None = None
    requested: QuotaRequest
    tenant_in_use: QuotaRequest = QuotaRequest()
    project_in_use: QuotaRequest = QuotaRequest()


def evaluate_quota(quotas: QuotaPolicy, policy: PolicyRef, query: QuotaQuery) -> PolicyDecision:
    """Allow only if the request fits the role limit and the tenant/project headroom."""
    problems: list[tuple[str, str]] = []
    if query.principal.tenant != query.tenant:
        problems.append((RULE_TENANT_MISMATCH, "principal belongs to a different tenant"))
    per_request = role_limit(quotas, query.principal.roles)
    if per_request is None:
        problems.append((RULE_NO_ROLE_LIMIT, "none of the principal's roles may request resources"))
    else:
        over = query.requested.exceeding(per_request)
        if over:
            problems.append(
                (RULE_ROLE_EXCEEDED, f"request exceeds the role limit for: {', '.join(over)}")
            )
    limits = BundleQuotaLimits(quotas)
    tenant_limit = limits.tenant_limit(query.tenant)
    if tenant_limit is None:
        problems.append((RULE_NO_TENANT_LIMIT, f"tenant {query.tenant} has no quota"))
    else:
        over = query.tenant_in_use.plus(query.requested).exceeding(tenant_limit)
        if over:
            problems.append(
                (RULE_TENANT_EXCEEDED, f"tenant quota would be exceeded for: {', '.join(over)}")
            )
    if query.project is not None and tenant_limit is not None:
        project_limit = limits.project_limit(query.tenant, query.project)
        if project_limit is not None:
            over = query.project_in_use.plus(query.requested).exceeding(project_limit)
            if over:
                problems.append(
                    (
                        RULE_PROJECT_EXCEEDED,
                        f"project quota would be exceeded for: {', '.join(over)}",
                    )
                )
    effect = Effect.DENY if problems else Effect.ALLOW
    found = problems or [(RULE_WITHIN, "request fits the role, tenant and project limits")]
    return make_decision(
        kind=DecisionKind.QUOTA,
        effect=effect,
        subject=f"quota:{query.tenant}",
        reasons=[r for _, r in found],
        rule_ids=[i for i, _ in found],
        policy=policy,
        input_hash=canonical_hash(query),
    )
