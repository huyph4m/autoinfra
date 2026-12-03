"""Role + attribute authorization (plan §8.1, §11 identity and access).

Evaluation order, all deterministic:

1. **Guards** (always on, not configurable): the principal's tenant must be the
   resource's tenant; a reservation attached to the resource must belong to the same
   tenant, project and site as the resource. Any failure is a denial.
2. **Deny rules** whose roles and conditions match win over everything.
3. **Allow rules** whose roles and conditions match allow.
4. **Approval-required rules** whose roles and conditions match return
   ``approval_required`` with the approver roles.
5. Otherwise **default deny**, with the reasons each candidate rule failed.

Rules name built-in range roles. A principal's platform and custom roles instead hold catalog
permissions (see :mod:`cyberrange.policy.catalog`); such a role is a candidate for an action
through the permission that governs it, under the strictest conditions of the allow rules for
the action (rule ID ``permission.<permission>``).

Deny semantics (fail closed): rules list only built-in roles, so a deny rule cannot name a
platform or custom role. Every deny rule for an action therefore applies to any principal
holding the governing permission, whatever roles the rule lists, and wins as above when its
conditions hold. ``approval_required`` rules likewise apply to permission holders.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated

from pydantic import StringConstraints

from cyberrange.domain import (
    DomainModel,
    Name,
    PolicyRef,
    Principal,
    Reservation,
    Role,
    UtcDatetime,
)
from cyberrange.policy.actions import Action, Condition, RuleEffect
from cyberrange.policy.bundle import PolicyBundle
from cyberrange.policy.catalog import NoCustomRoles, RoleResolver, permission_for, role_permissions
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision

DEFAULT_DENY_RULE = "default.deny"
GUARD_TENANT = "guard.tenant_isolation"
GUARD_RESERVATION_TENANT = "guard.reservation_tenant"
GUARD_RESERVATION_PROJECT = "guard.reservation_project"
GUARD_RESERVATION_SITE = "guard.reservation_site"
HELD_STATE = "held"


class ResourceContext(DomainModel):
    """What is being acted on: its tenant and the attributes rules may check."""

    tenant: Name
    resource_type: Name | None = None
    resource_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] | None = None
    project: Name | None = None
    site: Name | None = None
    reservation: Reservation | None = None
    """The reservation the resource (range, run, grant, ...) belongs to, if any."""
    reservation_state: Name | None = None
    """Lifecycle state of that reservation as the inventory records it (``held``, ``released``,
    ``expired``, ``revoked``, ...). A released reservation keeps ``approval_status=approved``,
    so approval alone cannot tell the policy it is closed: callers that hold the stored record
    pass its state, and anything other than ``held`` is never active (fail closed). ``None``
    means the caller has no record to consult (the approval status alone applies)."""


class AuthorizationRequest(DomainModel):
    """One authorization question. Its hash is the decision's ``input_hash``."""

    principal: Principal
    action: Action
    resource: ResourceContext
    at: UtcDatetime


def _guards(request: AuthorizationRequest) -> list[tuple[str, str]]:
    principal, resource = request.principal, request.resource
    failures: list[tuple[str, str]] = []
    if principal.tenant != resource.tenant:
        failures.append(
            (GUARD_TENANT, f"principal tenant {principal.tenant} differs from resource tenant")
        )
    reservation = resource.reservation
    if reservation is not None:
        if reservation.tenant != resource.tenant:
            failures.append((GUARD_RESERVATION_TENANT, "reservation belongs to a different tenant"))
        if resource.project and reservation.project and resource.project != reservation.project:
            failures.append(
                (GUARD_RESERVATION_PROJECT, "reservation belongs to a different project")
            )
        if resource.site and reservation.site and resource.site != reservation.site:
            failures.append((GUARD_RESERVATION_SITE, "reservation is for a different site"))
    return failures


@dataclass(frozen=True)
class _Candidate:
    """A rule (or permission grant) that could apply to the principal."""

    id: str
    effect: RuleEffect
    conditions: tuple[Condition, ...]
    approver_roles: tuple[Role, ...]
    usable_roles: frozenset[str]
    """Principal roles through which this candidate applies (for reservation grants)."""
    description: str = ""


def _is_member(principal: Principal, reservation: Reservation, usable: frozenset[str]) -> bool:
    """Owner, or holder of a grant under a role the candidate applies through."""
    if reservation.owner == principal.id:
        return True
    return any(
        grant.principal == principal.id and grant.role in usable
        for grant in reservation.access_grants
    )


def _condition_failure(
    condition: Condition, candidate: _Candidate, request: AuthorizationRequest
) -> str | None:
    """``None`` if the condition holds, else why it does not."""
    principal, resource = request.principal, request.resource
    reservation = resource.reservation
    match condition:
        case Condition.PROJECT_MEMBER:
            if resource.project is not None and resource.project not in principal.projects:
                return f"principal is not a member of project {resource.project}"
            return None
        case Condition.RESERVATION_MEMBER:
            if reservation is None:
                return "the resource is not tied to a reservation"
            if not _is_member(principal, reservation, candidate.usable_roles):
                return f"principal is not a member of reservation {reservation.id}"
            return None
        case Condition.WITHIN_WINDOW:
            if reservation is None:
                return "no reservation window applies to the resource"
            if resource.reservation_state is not None and resource.reservation_state != HELD_STATE:
                return (
                    f"reservation {reservation.id} is {resource.reservation_state}, "
                    "not held: it is never approved again"
                )
            if not reservation.is_active_at(request.at):
                if not reservation.window.contains(request.at):
                    return f"outside the access window of reservation {reservation.id}"
                return f"reservation {reservation.id} is not approved"
            return None
        case Condition.SITE_MATCHES:
            if reservation is None or resource.site is None or reservation.site is None:
                return "the resource site cannot be matched to a reservation site"
            if resource.site != reservation.site:
                return "the resource is at a different site from the reservation"
            return None
    return f"unknown condition {condition}"  # pragma: no cover - enum is closed


def _candidates(
    bundle: PolicyBundle,
    request: AuthorizationRequest,
    held: Mapping[str, frozenset[str]],
) -> list[_Candidate]:
    action = request.action
    principal_roles = set(request.principal.roles)
    out = [
        _Candidate(
            id=rule.id,
            effect=rule.effect,
            conditions=rule.conditions,
            approver_roles=rule.approver_roles,
            usable_roles=frozenset(set(rule.roles) & principal_roles),
            description=rule.description,
        )
        for rule in bundle.rules_for(action)
        if set(rule.roles) & principal_roles
    ]
    permission = permission_for(action)
    holders = frozenset(role for role, perms in held.items() if permission in perms)
    if holders:
        rules = bundle.rules_for(action)
        allow = [r for r in rules if r.effect is RuleEffect.ALLOW]
        if allow:
            union = sorted({c for r in allow for c in r.conditions})
            out.append(
                _Candidate(
                    id=f"permission.{permission}",
                    effect=RuleEffect.ALLOW,
                    conditions=tuple(union),
                    approver_roles=(),
                    usable_roles=holders,
                )
            )
        present = {c.id for c in out}
        out.extend(
            _Candidate(
                id=r.id,
                effect=r.effect,
                conditions=r.conditions,
                approver_roles=r.approver_roles,
                usable_roles=holders,
                description=r.description,
            )
            for r in rules
            if r.effect is not RuleEffect.ALLOW and r.id not in present
        )
    return out


def evaluate_authorization(
    bundle: PolicyBundle,
    policy: PolicyRef,
    request: AuthorizationRequest,
    resolver: RoleResolver | None = None,
) -> PolicyDecision:
    """Decide ``request`` against ``bundle`` (``policy`` is ``bundle.ref``, precomputed).

    ``resolver`` supplies custom roles; without one only built-in roles grant anything."""
    input_hash = request.compute_hash()
    action = request.action
    roles = ", ".join(str(r) for r in request.principal.roles)

    def decide(
        effect: Effect,
        reasons: list[str],
        rule_ids: list[str],
        approvers: tuple[Role, ...] = (),
    ) -> PolicyDecision:
        return make_decision(
            kind=DecisionKind.AUTHORIZATION,
            effect=effect,
            subject=action.value,
            reasons=reasons,
            rule_ids=rule_ids,
            policy=policy,
            input_hash=input_hash,
            required_approver_roles=approvers,
        )

    guard_failures = _guards(request)
    if guard_failures:
        return decide(Effect.DENY, [r for _, r in guard_failures], [g for g, _ in guard_failures])

    held = role_permissions(
        request.principal.roles,
        tenant=request.principal.tenant,
        resolver=resolver or NoCustomRoles(),
    )
    candidates = _candidates(bundle, request, held)
    if not candidates:
        return decide(
            Effect.DENY,
            [f"no rule grants {action.value} to roles [{roles}]"],
            [DEFAULT_DENY_RULE],
        )

    matched: dict[RuleEffect, list[_Candidate]] = {e: [] for e in RuleEffect}
    failures: list[tuple[str, str]] = []
    for rule in candidates:
        problems = [
            p for c in rule.conditions if (p := _condition_failure(c, rule, request)) is not None
        ]
        if problems:
            failures.extend((rule.id, p) for p in problems)
        else:
            matched[rule.effect].append(rule)
    if matched[RuleEffect.DENY]:
        rules = matched[RuleEffect.DENY]
        return decide(
            Effect.DENY,
            [r.description or f"rule {r.id} denies {action.value}" for r in rules],
            [r.id for r in rules],
        )
    if matched[RuleEffect.ALLOW]:
        rule = matched[RuleEffect.ALLOW][0]
        return decide(
            Effect.ALLOW,
            [f"rule {rule.id} allows {action.value} for roles [{roles}]"],
            [rule.id],
        )
    if matched[RuleEffect.APPROVAL_REQUIRED]:
        rules = matched[RuleEffect.APPROVAL_REQUIRED]
        approvers = tuple(sorted({a for r in rules for a in r.approver_roles}))
        return decide(
            Effect.APPROVAL_REQUIRED,
            [
                f"rule {r.id} permits {action.value} only with approval by "
                f"[{', '.join(a.value for a in r.approver_roles)}]"
                for r in rules
            ],
            [r.id for r in rules],
            approvers,
        )
    return decide(
        Effect.DENY,
        [f"{rule_id}: {problem}" for rule_id, problem in failures],
        [*(rule_id for rule_id, _ in failures), DEFAULT_DENY_RULE],
    )
