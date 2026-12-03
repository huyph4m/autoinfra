"""T41 review round 1: deny rules reach permission holders; launch tenant guard."""

from __future__ import annotations

from cyberrange.domain import Role, SafetyClass
from cyberrange.policy import (
    PolicyEngine,
    RoleDefinition,
    StaticRoleResolver,
    default_bundle_text,
    load_bundle,
)

from .conftest import INSIDE, make_reservation, make_resource
from .test_launch import SMALL, engine_with_quota
from .test_platform_and_custom_roles import principal
from .test_safety import NOW, ctx

FREEZE = (
    "authorization:\n  - id: authz.freeze.cancel\n    effect: deny\n"
    "    actions: [reservation.cancel]\n    roles: [{roles}]\n"
)


def freeze_engine(resolver: StaticRoleResolver) -> PolicyEngine:
    roles = ", ".join(r.value for r in Role)
    text = default_bundle_text().replace("authorization:\n", FREEZE.format(roles=roles), 1)
    return PolicyEngine(load_bundle(text), resolver)


def test_deny_rule_applies_to_platform_and_custom_role_holders() -> None:
    resolver = StaticRoleResolver(
        [RoleDefinition(id="acme.canceller", permissions=("reservation.cancel",))]
    )
    engine = freeze_engine(resolver)
    ctx_ = make_resource(make_reservation(owner="user-1"))
    for role in ("acme.canceller", "platform_admin", "tenant_admin"):
        decision = engine.authorize(principal(role), "reservation.cancel", ctx_, at=INSIDE)
        assert decision.denied and "authz.freeze.cancel" in decision.rule_ids, role
    # Without the freeze they are allowed, so the deny is what changed the outcome.
    plain = PolicyEngine(load_bundle(default_bundle_text()), resolver)
    for role in ("acme.canceller", "platform_admin"):
        assert plain.authorize(principal(role), "reservation.cancel", ctx_, at=INSIDE).allowed
    # Other actions are unaffected by the freeze.
    other = engine.authorize(principal("platform_admin"), "catalog.view", ctx_, at=INSIDE)
    assert other.allowed


def test_deny_rule_does_not_reach_roles_without_the_permission() -> None:
    engine = freeze_engine(StaticRoleResolver())
    decision = engine.authorize(
        principal("viewer"), "reservation.cancel", make_resource(None), at=INSIDE
    )
    assert decision.denied and decision.rule_ids == ("default.deny",)


def test_launch_denies_principal_of_another_tenant() -> None:
    engine = engine_with_quota()
    who = principal("trainer", tenant="tenant-b")
    decision = engine.evaluate_launch(
        who, ctx(SafetyClass.STANDARD_TRAINING), SMALL, project="proj-x", at=NOW
    )
    assert decision.denied and decision.rule_ids == ("launch.tenant_mismatch",)
