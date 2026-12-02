"""The policy vocabulary: actions, rule conditions and role groups (plan §8.1, §11).

Actions are a closed set. A bundle rule naming an action that is not listed here fails to
load, and an engine asked about an unknown action denies it, so nothing outside this list
can ever be allowed (fail closed).
"""

from __future__ import annotations

from enum import StrEnum

from cyberrange.domain import Role


class Action(StrEnum):
    """Everything a principal can ask the platform to do."""

    # catalog and templates
    CATALOG_VIEW = "catalog.view"
    TEMPLATE_PUBLISH = "template.publish"
    # topologies
    TOPOLOGY_VIEW = "topology.view"
    TOPOLOGY_EDIT = "topology.edit"
    TOPOLOGY_SUBMIT = "topology.submit"
    TOPOLOGY_APPROVE = "topology.approve"
    # reservations
    RESERVATION_CREATE = "reservation.create"
    RESERVATION_VIEW = "reservation.view"
    RESERVATION_APPROVE = "reservation.approve"
    RESERVATION_CANCEL = "reservation.cancel"
    RESERVATION_EXTEND = "reservation.extend"
    # ranges
    RANGE_VIEW = "range.view"
    RANGE_PROVISION = "range.provision"
    RANGE_CONNECT = "range.connect"
    RANGE_RESET = "range.reset"
    RANGE_TEARDOWN = "range.teardown"
    RANGE_RECONCILE = "range.reconcile"
    # test cases
    TESTCASE_VIEW = "testcase.view"
    TESTCASE_AUTHOR = "testcase.author"
    TESTCASE_RESOLVE = "testcase.resolve"
    # runs
    RUN_CREATE = "run.create"
    RUN_APPROVE = "run.approve"
    RUN_START = "run.start"
    RUN_VIEW = "run.view"
    RUN_EMERGENCY_STOP = "run.emergency_stop"
    # evidence
    EVIDENCE_VIEW = "evidence.view"
    EVIDENCE_EXPORT = "evidence.export"
    EVIDENCE_RECOVER = "evidence.recover"
    # access
    ACCESS_REQUEST = "access.request"
    ACCESS_REVOKE = "access.revoke"
    ACCESS_QUARANTINE_LIFT = "access.quarantine.lift"
    VENDOR_MANAGEMENT_ACCESS = "vendor.management_access"
    # POC
    POC_CHARTER_CREATE = "poc.charter_create"
    POC_CHARTER_APPROVE = "poc.charter_approve"
    POC_CHARTER_VIEW = "poc.charter_view"
    POC_SESSION_ATTEST = "poc.session_attest"
    # governance
    AUDIT_VIEW = "audit.view"
    POLICY_VIEW = "policy.view"
    QUOTA_VIEW = "quota.view"


RANGE_ACCESS_ACTIONS: frozenset[Action] = frozenset(
    {
        Action.RANGE_CONNECT,
        Action.RANGE_RESET,
        Action.RUN_CREATE,
        Action.RUN_START,
        Action.ACCESS_REQUEST,
        Action.VENDOR_MANAGEMENT_ACCESS,
    }
)
"""Actions that reach into a range (its lab, access or management paths). Roles alone
never grant them: every bundle rule for one of these must require both reservation
membership and the reservation window (checked when the bundle loads)."""


class Condition(StrEnum):
    """Attribute checks a rule can require on top of its roles (plan §8.1).

    Tenant isolation is not a condition: it is always enforced, before any rule.
    """

    PROJECT_MEMBER = "project_member"
    """If the resource belongs to a project, the principal must be a member of it."""
    RESERVATION_MEMBER = "reservation_member"
    """The resource is tied to a reservation and the principal owns it, or holds an access
    grant in it under one of the rule's roles that the principal actually has."""
    WITHIN_WINDOW = "within_window"
    """The reservation is approved and the evaluation time is inside its window."""
    SITE_MATCHES = "site_matches"
    """The resource names a site and it is the reservation's site."""


class RuleEffect(StrEnum):
    """What an authorization rule does when it matches."""

    ALLOW = "allow"
    DENY = "deny"
    APPROVAL_REQUIRED = "approval_required"


SAFETY_APPROVER_ROLES: frozenset[Role] = frozenset(
    {
        Role.TEMPLATE_OWNER,
        Role.TEST_OWNER,
        Role.SECURITY_APPROVER,
        Role.NETWORK_APPROVER,
        Role.RANGE_OPERATOR,
    }
)
"""Roles that may approve scenario content or a run (the plan §11 approvers plus range
operators, who give the range-policy approval). The same set the adapter framework accepts
for adapter manifest approvals."""

RULE_APPROVER_ROLES: frozenset[Role] = SAFETY_APPROVER_ROLES | {Role.TENANT_ADMIN}
"""Roles an ``approval_required`` authorization rule may name as approvers."""

NON_APPROVER_ROLES: frozenset[Role] = frozenset(Role) - RULE_APPROVER_ROLES
"""Roles that can never approve anything (trainee, trainer, evaluator, vendor operator,
auditor)."""
