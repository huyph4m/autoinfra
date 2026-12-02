"""Acceptance 1: every role x action of the default bundle, table-driven.

The expected table below is written independently of the bundle YAML. Each cell is
evaluated in the most favourable legitimate context (same tenant and project, principal
holds a grant in an approved reservation under that role, inside the window), so a cell
that is not listed here must be denied even then.
"""

from __future__ import annotations

import pytest

from cyberrange.domain import Role
from cyberrange.policy import RANGE_ACCESS_ACTIONS, Action, Effect, PolicyEngine

from .conftest import INSIDE, make_principal, make_reservation, make_resource

R = Role
A = Action
ALLOW = Effect.ALLOW
APPROVAL = Effect.APPROVAL_REQUIRED

EXPECTED: dict[Action, dict[Role, Effect]] = {
    A.CATALOG_VIEW: dict.fromkeys(
        (
            R.TRAINER,
            R.EVALUATOR,
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.TEMPLATE_OWNER,
            R.TEST_OWNER,
            R.AUDITOR,
        ),
        ALLOW,
    ),
    A.TEMPLATE_PUBLISH: {R.TEMPLATE_OWNER: ALLOW},
    A.TOPOLOGY_VIEW: dict.fromkeys(
        (
            R.TRAINER,
            R.EVALUATOR,
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.TEMPLATE_OWNER,
            R.TEST_OWNER,
            R.AUDITOR,
            R.SECURITY_APPROVER,
            R.NETWORK_APPROVER,
        ),
        ALLOW,
    ),
    A.TOPOLOGY_EDIT: dict.fromkeys((R.TRAINER, R.RANGE_OPERATOR, R.TEMPLATE_OWNER), ALLOW),
    A.TOPOLOGY_SUBMIT: dict.fromkeys((R.TRAINER, R.RANGE_OPERATOR, R.TEMPLATE_OWNER), ALLOW),
    A.TOPOLOGY_APPROVE: dict.fromkeys((R.TEMPLATE_OWNER, R.RANGE_OPERATOR), ALLOW),
    A.RESERVATION_CREATE: dict.fromkeys(
        (R.TRAINER, R.EVALUATOR, R.RANGE_OPERATOR, R.TENANT_ADMIN), ALLOW
    ),
    A.RESERVATION_VIEW: dict.fromkeys(
        (
            R.TRAINER,
            R.EVALUATOR,
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.AUDITOR,
            R.TRAINEE,
            R.VENDOR_OPERATOR,
        ),
        ALLOW,
    ),
    A.RESERVATION_APPROVE: dict.fromkeys((R.RANGE_OPERATOR, R.TENANT_ADMIN), ALLOW),
    A.RESERVATION_EXTEND: dict.fromkeys((R.RANGE_OPERATOR, R.TENANT_ADMIN), ALLOW),
    A.RESERVATION_CANCEL: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.TRAINER, R.EVALUATOR), ALLOW
    ),
    A.RANGE_VIEW: dict.fromkeys(
        (
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.AUDITOR,
            R.TRAINEE,
            R.TRAINER,
            R.EVALUATOR,
            R.VENDOR_OPERATOR,
        ),
        ALLOW,
    ),
    A.RANGE_PROVISION: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.TRAINER, R.EVALUATOR), ALLOW
    ),
    A.RANGE_TEARDOWN: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.TRAINER, R.EVALUATOR), ALLOW
    ),
    A.RANGE_RECONCILE: {R.RANGE_OPERATOR: ALLOW},
    A.RANGE_CONNECT: dict.fromkeys((R.TRAINEE, R.TRAINER, R.EVALUATOR), ALLOW),
    A.ACCESS_REQUEST: dict.fromkeys((R.TRAINEE, R.TRAINER, R.EVALUATOR), ALLOW),
    A.RANGE_RESET: dict.fromkeys((R.TRAINER, R.RANGE_OPERATOR), ALLOW),
    A.VENDOR_MANAGEMENT_ACCESS: {R.VENDOR_OPERATOR: APPROVAL},
    A.TESTCASE_VIEW: dict.fromkeys(
        (R.TRAINER, R.EVALUATOR, R.TEST_OWNER, R.RANGE_OPERATOR, R.AUDITOR), ALLOW
    ),
    A.TESTCASE_AUTHOR: {R.TEST_OWNER: ALLOW},
    A.TESTCASE_RESOLVE: dict.fromkeys((R.TRAINER, R.EVALUATOR), ALLOW),
    A.RUN_CREATE: dict.fromkeys((R.TRAINER, R.EVALUATOR), ALLOW),
    A.RUN_START: dict.fromkeys((R.TRAINER, R.EVALUATOR), ALLOW),
    A.RUN_APPROVE: dict.fromkeys(
        (
            R.TEMPLATE_OWNER,
            R.TEST_OWNER,
            R.RANGE_OPERATOR,
            R.SECURITY_APPROVER,
            R.NETWORK_APPROVER,
        ),
        ALLOW,
    ),
    A.RUN_VIEW: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.AUDITOR, R.TRAINEE, R.TRAINER, R.EVALUATOR),
        ALLOW,
    ),
    A.RUN_EMERGENCY_STOP: dict.fromkeys(
        (
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.SECURITY_APPROVER,
            R.NETWORK_APPROVER,
            R.TRAINER,
            R.EVALUATOR,
        ),
        ALLOW,
    ),
    A.EVIDENCE_VIEW: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.AUDITOR, R.TRAINER, R.EVALUATOR), ALLOW
    ),
    A.EVIDENCE_EXPORT: dict.fromkeys((R.TENANT_ADMIN, R.AUDITOR, R.EVALUATOR), ALLOW),
    A.EVIDENCE_RECOVER: dict.fromkeys(
        (R.RANGE_OPERATOR, R.TENANT_ADMIN, R.SECURITY_APPROVER), ALLOW
    ),
    A.ACCESS_REVOKE: dict.fromkeys(
        (
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.SECURITY_APPROVER,
            R.NETWORK_APPROVER,
            R.TRAINER,
        ),
        ALLOW,
    ),
    A.ACCESS_QUARANTINE_LIFT: dict.fromkeys((R.TENANT_ADMIN, R.SECURITY_APPROVER), ALLOW),
    A.POC_CHARTER_CREATE: dict.fromkeys((R.TRAINER, R.RANGE_OPERATOR, R.TENANT_ADMIN), ALLOW),
    A.POC_CHARTER_APPROVE: dict.fromkeys(
        (R.SECURITY_APPROVER, R.NETWORK_APPROVER, R.TENANT_ADMIN), ALLOW
    ),
    A.POC_CHARTER_VIEW: dict.fromkeys(
        (
            R.TRAINER,
            R.RANGE_OPERATOR,
            R.TENANT_ADMIN,
            R.SECURITY_APPROVER,
            R.NETWORK_APPROVER,
            R.AUDITOR,
        ),
        ALLOW,
    ),
    A.POC_SESSION_ATTEST: dict.fromkeys((R.RANGE_OPERATOR, R.EVALUATOR), ALLOW),
    A.AUDIT_VIEW: dict.fromkeys((R.AUDITOR, R.TENANT_ADMIN, R.SECURITY_APPROVER), ALLOW),
    A.POLICY_VIEW: dict.fromkeys((R.AUDITOR, R.TENANT_ADMIN, R.SECURITY_APPROVER), ALLOW),
    A.QUOTA_VIEW: dict.fromkeys((R.TENANT_ADMIN, R.RANGE_OPERATOR, R.AUDITOR), ALLOW),
}

CELLS = [(role, action) for action in Action for role in Role]


def test_table_covers_every_action() -> None:
    assert set(EXPECTED) == set(Action)


def _favourable(role: Role, action: Action):  # type: ignore[no-untyped-def]
    principal = make_principal("user-1", role)
    reservation = make_reservation(grants=(("user-1", role),))
    return principal, make_resource(reservation)


@pytest.mark.parametrize(("role", "action"), CELLS, ids=[f"{r}-{a}" for r, a in CELLS])
def test_role_action_cell(engine: PolicyEngine, role: Role, action: Action) -> None:
    principal, resource = _favourable(role, action)
    decision = engine.authorize(principal, action, resource, at=INSIDE)
    expected = EXPECTED[action].get(role, Effect.DENY)
    assert decision.effect is expected, decision.reasons
    assert decision.reasons and decision.rule_ids
    assert decision.policy == engine.ref
    if expected is Effect.DENY:
        assert decision.rule_ids[-1] == "default.deny"
    if expected is APPROVAL:
        assert decision.required_approver_roles == (Role.SECURITY_APPROVER,)


@pytest.mark.parametrize(
    ("role", "action"),
    [(r, a) for a in sorted(RANGE_ACCESS_ACTIONS) for r in Role],
)
def test_roles_alone_never_grant_range_access(
    engine: PolicyEngine, role: Role, action: Action
) -> None:
    """Same tenant and project, every role, but no membership: always denied."""
    principal = make_principal("outsider", role)
    reservation = make_reservation(grants=(("someone-else", role),))
    for resource in (make_resource(reservation), make_resource(None)):
        decision = engine.authorize(principal, action, resource, at=INSIDE)
        assert decision.effect is Effect.DENY


def test_principal_with_all_roles_has_only_listed_actions(engine: PolicyEngine) -> None:
    """Holding several roles grants the union of the table, nothing more."""
    roles = tuple(Role)
    principal = make_principal("user-1", *roles)
    reservation = make_reservation(owner="user-1")
    for action in Action:
        decision = engine.authorize(principal, action, make_resource(reservation), at=INSIDE)
        effects = set(EXPECTED[action].values())
        if ALLOW in effects:
            assert decision.effect is Effect.ALLOW
        elif effects == {APPROVAL}:
            assert decision.effect is Effect.APPROVAL_REQUIRED
        else:
            assert decision.effect is Effect.DENY
