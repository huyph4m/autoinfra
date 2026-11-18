"""Acceptance 2 and the attribute (ABAC) rules: tenant, project, site, membership, window."""

from __future__ import annotations

from datetime import datetime

import pytest

from cyberrange.domain import PolicyDeniedError, Principal, Role
from cyberrange.policy import Action, PolicyEngine, default_bundle_text, load_bundle

from .conftest import (
    AFTER,
    BEFORE,
    INSIDE,
    OTHER_TENANT,
    WINDOW_END,
    WINDOW_START,
    make_principal,
    make_reservation,
    make_resource,
)

TRAINEE_ACTIONS = (Action.RANGE_CONNECT, Action.ACCESS_REQUEST, Action.RANGE_VIEW, Action.RUN_VIEW)


@pytest.fixture
def trainee() -> Principal:
    return make_principal("alice", Role.TRAINEE)


def test_trainee_allowed_on_own_reservation_inside_window(
    engine: PolicyEngine, trainee: Principal
) -> None:
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),))
    for action in TRAINEE_ACTIONS:
        decision = engine.authorize(trainee, action, make_resource(reservation), at=INSIDE)
        assert decision.allowed, (action, decision.reasons)


@pytest.mark.parametrize("action", Action)
def test_trainee_denied_on_other_tenants_range(
    engine: PolicyEngine, trainee: Principal, action: Action
) -> None:
    reservation = make_reservation(tenant=OTHER_TENANT, grants=(("alice", Role.TRAINEE),))
    resource = make_resource(reservation, tenant=OTHER_TENANT)
    decision = engine.authorize(trainee, action, resource, at=INSIDE)
    assert decision.denied
    assert "guard.tenant_isolation" in decision.rule_ids


@pytest.mark.parametrize("action", Action)
def test_trainee_denied_on_another_reservations_range(
    engine: PolicyEngine,
    trainee: Principal,
    action: Action,
) -> None:
    other = make_reservation(rid="res_2", grants=(("bob", Role.TRAINEE),))
    decision = engine.authorize(trainee, action, make_resource(other), at=INSIDE)
    assert decision.denied
    if action in TRAINEE_ACTIONS:
        assert any("not a member of reservation res_2" in r for r in decision.reasons)


@pytest.mark.parametrize("moment", [BEFORE, AFTER, WINDOW_END], ids=["before", "after", "end"])
@pytest.mark.parametrize("action", [Action.RANGE_CONNECT, Action.ACCESS_REQUEST])
def test_trainee_denied_outside_access_window(
    engine: PolicyEngine, trainee: Principal, moment: datetime, action: Action
) -> None:
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),))
    decision = engine.authorize(trainee, action, make_resource(reservation), at=moment)
    assert decision.denied
    assert any("outside the access window" in r for r in decision.reasons)
    assert "authz.range.connect" in decision.rule_ids
    assert decision.rule_ids[-1] == "default.deny"


def test_window_start_is_inclusive(engine: PolicyEngine, trainee: Principal) -> None:
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),))
    resource = make_resource(reservation)
    assert engine.authorize(trainee, Action.RANGE_CONNECT, resource, at=WINDOW_START).allowed


def test_unapproved_reservation_grants_no_access(engine: PolicyEngine, trainee: Principal) -> None:
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),), approved=False)
    decision = engine.authorize(
        trainee, Action.RANGE_CONNECT, make_resource(reservation), at=INSIDE
    )
    assert decision.denied
    assert any("not approved" in r for r in decision.reasons)


def test_grant_under_another_role_does_not_count(engine: PolicyEngine) -> None:
    """A trainee grant does not let the same person act as trainer in the range."""
    person = make_principal("carol", Role.TRAINEE, Role.TRAINER)
    reservation = make_reservation(grants=(("carol", Role.TRAINEE),))
    resource = make_resource(reservation)
    assert engine.authorize(person, Action.RANGE_CONNECT, resource, at=INSIDE).allowed
    assert engine.authorize(person, Action.RUN_START, resource, at=INSIDE).denied
    assert engine.authorize(person, Action.RANGE_RESET, resource, at=INSIDE).denied


def test_grant_for_a_role_the_principal_lacks_does_not_count(engine: PolicyEngine) -> None:
    person = make_principal("dave", Role.TRAINEE)
    reservation = make_reservation(grants=(("dave", Role.TRAINER),))
    decision = engine.authorize(person, Action.RANGE_CONNECT, make_resource(reservation), at=INSIDE)
    assert decision.denied


def test_owner_is_a_member(engine: PolicyEngine) -> None:
    trainer = make_principal("tom", Role.TRAINER)
    reservation = make_reservation(owner="tom")
    assert engine.authorize(
        trainer, Action.RUN_START, make_resource(reservation), at=INSIDE
    ).allowed


def test_project_membership_required(engine: PolicyEngine) -> None:
    trainer = make_principal("tom", Role.TRAINER, projects=("other-proj",))
    decision = engine.authorize(trainer, Action.TOPOLOGY_EDIT, make_resource(None), at=INSIDE)
    assert decision.denied
    assert any("project proj-x" in r for r in decision.reasons)
    member = make_principal("tom", Role.TRAINER)
    assert engine.authorize(member, Action.TOPOLOGY_EDIT, make_resource(None), at=INSIDE).allowed


@pytest.mark.parametrize(
    ("field", "value", "guard"),
    [
        ("project", "proj-y", "guard.reservation_project"),
        ("site", "site-9", "guard.reservation_site"),
    ],
)
def test_resource_must_match_its_reservation(
    engine: PolicyEngine, trainee: Principal, field: str, value: str, guard: str
) -> None:
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),))
    resource = make_resource(reservation, **{field: value})
    principal = trainee.evolve(projects=("proj-x", "proj-y"))
    decision = engine.authorize(principal, Action.RANGE_CONNECT, resource, at=INSIDE)
    assert decision.denied
    assert guard in decision.rule_ids


def test_reservation_of_other_tenant_on_own_resource_is_denied(
    engine: PolicyEngine, trainee: Principal
) -> None:
    reservation = make_reservation(tenant=OTHER_TENANT, grants=(("alice", Role.TRAINEE),))
    decision = engine.authorize(
        trainee, Action.RANGE_CONNECT, make_resource(reservation), at=INSIDE
    )
    assert decision.denied
    assert "guard.reservation_tenant" in decision.rule_ids


def test_admin_roles_are_still_tenant_scoped(engine: PolicyEngine) -> None:
    admin = make_principal("root", Role.TENANT_ADMIN, Role.RANGE_OPERATOR, Role.AUDITOR)
    resource = make_resource(None, tenant=OTHER_TENANT)
    for action in Action:
        assert engine.authorize(admin, action, resource, at=INSIDE).denied


def test_unknown_action_is_denied(engine: PolicyEngine) -> None:
    admin = make_principal("root", *Role)
    decision = engine.authorize(admin, "range.format_disk", make_resource(None), at=INSIDE)
    assert decision.denied
    assert decision.rule_ids == ("default.unknown_action",)


def test_require_raises_with_explanation(engine: PolicyEngine, trainee: Principal) -> None:
    with pytest.raises(PolicyDeniedError) as info:
        engine.require(trainee, Action.RANGE_RECONCILE, make_resource(None), at=INSIDE)
    assert info.value.code == "policy_denied"
    assert info.value.details["rule_ids"] == ["default.deny"]
    assert info.value.details["policy_version"] == engine.ref.version


def test_approval_required_enforce_raises_approval_required(engine: PolicyEngine) -> None:
    vendor = make_principal("vic", Role.VENDOR_OPERATOR)
    reservation = make_reservation(grants=(("vic", Role.VENDOR_OPERATOR),))
    decision = engine.authorize(
        vendor, Action.VENDOR_MANAGEMENT_ACCESS, make_resource(reservation), at=INSIDE
    )
    assert decision.needs_approval
    with pytest.raises(PolicyDeniedError) as info:
        decision.enforce()
    assert info.value.code == "approval_required"
    assert engine.authorize(
        vendor, Action.VENDOR_MANAGEMENT_ACCESS, make_resource(reservation), at=AFTER
    ).denied


def test_deny_rule_wins_over_allow() -> None:
    text = default_bundle_text().replace(
        "authorization:\n",
        "authorization:\n"
        "  - id: authz.freeze.no_resets\n"
        "    description: resets frozen during the audit\n"
        "    effect: deny\n"
        "    actions: [range.reset]\n"
        "    roles: [trainer]\n",
        1,
    )
    engine = PolicyEngine(load_bundle(text))
    trainer = make_principal("tom", Role.TRAINER)
    reservation = make_reservation(owner="tom")
    decision = engine.authorize(trainer, Action.RANGE_RESET, make_resource(reservation), at=INSIDE)
    assert decision.denied
    assert decision.rule_ids == ("authz.freeze.no_resets",)
    assert decision.reasons == ("resets frozen during the audit",)


def test_site_matches_condition_is_strict() -> None:
    text = default_bundle_text().replace(
        "    actions: [range.reset]\n    roles: [trainer, range_operator]\n"
        "    conditions: [reservation_member, within_window]\n",
        "    actions: [range.reset]\n    roles: [trainer, range_operator]\n"
        "    conditions: [reservation_member, within_window, site_matches]\n",
    )
    engine = PolicyEngine(load_bundle(text))
    trainer = make_principal("tom", Role.TRAINER)
    reservation = make_reservation(owner="tom")
    assert engine.authorize(
        trainer, Action.RANGE_RESET, make_resource(reservation), at=INSIDE
    ).allowed
    no_site = make_resource(reservation, site=None)
    decision = engine.authorize(trainer, Action.RANGE_RESET, no_site, at=INSIDE)
    assert decision.denied
    assert any("site cannot be matched" in r for r in decision.reasons)
