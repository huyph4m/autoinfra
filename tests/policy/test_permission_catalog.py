"""T41 acceptance 1: every action maps to exactly one catalog permission; bundles fail closed."""

from __future__ import annotations

import pytest

from cyberrange.domain import DomainValidationError, PlatformRole, Role
from cyberrange.policy import (
    PERMISSION_CATALOG,
    PLATFORM_ROLE_PERMISSIONS,
    Action,
    PolicyEngine,
    actions_for,
    catalog_by_area,
    default_bundle_text,
    load_bundle,
    permission_for,
    restricted_permissions,
)
from cyberrange.policy.catalog import (
    DASHBOARD_VIEW,
    DEFINITION_APPROVE,
    DEFINITION_MANAGE,
    RANGE_ROLE_PERMISSIONS,
    SECRET_WRITE,
    SETTINGS_MANAGE,
    SETTINGS_VIEW,
    VIRTUALIZATION_MANAGE,
    VIRTUALIZATION_VIEW,
    range_role_permissions,
)

RULE = "authorization:\n  - id: authz.extra\n    permissions: [catalog.view]\n    roles: [{role}]\n"


def test_every_action_maps_to_exactly_one_permission() -> None:
    mapped = [permission_for(a) for a in Action]
    assert len(set(mapped)) == len(mapped)
    service_enforced = {
        DEFINITION_MANAGE,
        DEFINITION_APPROVE,
        "user.manage",
        "role.view",
        "role.manage",
        "role.assign",
        "connection.use",
        "connection.manage",
        "integration.view",
        "integration.manage",
        "vpn.session.view",
        "vpn.session.revoke",
        "knowledge.view",
        "knowledge.publish",
        "knowledge.manage",
        DASHBOARD_VIEW,
        SETTINGS_VIEW,
        SETTINGS_MANAGE,
        VIRTUALIZATION_VIEW,
        VIRTUALIZATION_MANAGE,
        SECRET_WRITE,
    }
    assert set(mapped) | service_enforced == set(PERMISSION_CATALOG)
    for action in Action:
        assert actions_for(permission_for(action)) == (action,)


def test_every_bundle_rule_action_is_in_the_catalog(engine: PolicyEngine) -> None:
    for rule in engine.bundle.authorization:
        for action in rule.actions:
            assert permission_for(action) in PERMISSION_CATALOG


def test_catalog_is_grouped_and_described() -> None:
    groups = catalog_by_area()
    assert {"topology", "range", "run", "evidence", "governance"} <= set(groups)
    for specs in groups.values():
        for spec in specs:
            assert spec.description.strip()


def test_rule_naming_unknown_permission_fails_to_load() -> None:
    bad = default_bundle_text().replace(
        "authorization:\n",
        "authorization:\n  - id: authz.bogus\n    permissions: [topology.teleport]\n"
        "    roles: [trainer]\n",
        1,
    )
    with pytest.raises(DomainValidationError) as err:
        load_bundle(bad)
    assert "topology.teleport" in str(err.value.details) + err.value.message


def test_rule_naming_catalog_permission_loads_and_expands() -> None:
    text = default_bundle_text().replace(
        "authorization:\n",
        RULE.format(role="viewer_x"),
        1,
    )
    with pytest.raises(DomainValidationError):  # viewer_x is not a Role: still closed
        load_bundle(text)
    ok = default_bundle_text().replace(
        "authorization:\n",
        RULE.format(role="trainee"),
        1,
    )
    rule = next(r for r in load_bundle(ok).authorization if r.id == "authz.extra")
    assert [a.value for a in rule.actions] == ["catalog.view"]


def test_unknown_action_still_fails_to_load() -> None:
    bad = default_bundle_text().replace("actions: [catalog.view]", "actions: [catalog.nuke]", 1)
    with pytest.raises(DomainValidationError):
        load_bundle(bad)


# ----------------------------------------------- T43: node definition permissions


def test_definition_permissions_are_in_the_catalog_and_enforced_by_a_service() -> None:
    manage, approve = PERMISSION_CATALOG[DEFINITION_MANAGE], PERMISSION_CATALOG[DEFINITION_APPROVE]
    assert (manage.area, approve.area) == ("definition", "definition")
    assert manage.description.strip() and approve.description.strip()
    assert not manage.restricted and approve.restricted
    assert DEFINITION_APPROVE in restricted_permissions()
    # no policy action is behind them, so no bundle rule can grant them by accident
    assert manage.action is None and approve.action is None
    assert actions_for(DEFINITION_MANAGE) == () == actions_for(DEFINITION_APPROVE)
    assert "definition" in catalog_by_area()


def test_definition_permissions_are_granted_to_the_documented_roles_only() -> None:
    holders = {
        p: {r for r, perms in PLATFORM_ROLE_PERMISSIONS.items() if p in perms}
        for p in (DEFINITION_MANAGE, DEFINITION_APPROVE)
    }
    assert holders[DEFINITION_MANAGE] == {PlatformRole.PLATFORM_ADMIN, PlatformRole.SCENARIO_AUTHOR}
    assert holders[DEFINITION_APPROVE] == {PlatformRole.PLATFORM_ADMIN}
    assert {
        Role.TEMPLATE_OWNER: {
            DEFINITION_MANAGE,
            "connection.use",
            "knowledge.view",
            "knowledge.publish",
            DASHBOARD_VIEW,
        },
        Role.SECURITY_APPROVER: {DEFINITION_APPROVE},
        Role.TRAINER: {
            "connection.use",
            "integration.view",
            "vpn.session.view",
            "knowledge.view",
            DASHBOARD_VIEW,
        },
        Role.RANGE_OPERATOR: {
            "connection.use",
            "integration.view",
            "vpn.session.view",
            "knowledge.view",
            DASHBOARD_VIEW,
            VIRTUALIZATION_VIEW,
        },
        Role.EVALUATOR: {DASHBOARD_VIEW},
        Role.AUDITOR: {DASHBOARD_VIEW},
        Role.TENANT_ADMIN: {
            "user.manage",
            "role.view",
            "role.assign",
            "connection.use",
            "connection.manage",
            "integration.view",
            "integration.manage",
            "vpn.session.view",
            "vpn.session.revoke",
            "knowledge.view",
            "knowledge.publish",
            "knowledge.manage",
            DASHBOARD_VIEW,
            VIRTUALIZATION_VIEW,
            SECRET_WRITE,
        },
    } == RANGE_ROLE_PERMISSIONS
    assert range_role_permissions(["template_owner"]) == {
        DEFINITION_MANAGE,
        "connection.use",
        "knowledge.view",
        "knowledge.publish",
        DASHBOARD_VIEW,
    }
    assert range_role_permissions(["security_approver", "trainee"]) == {DEFINITION_APPROVE}
    assert range_role_permissions(["trainee", "viewer", "acme.custom", "bogus"]) == frozenset()
    for role in ("viewer", "knowledge_curator"):
        assert not PLATFORM_ROLE_PERMISSIONS[PlatformRole(role)] & {
            DEFINITION_MANAGE,
            DEFINITION_APPROVE,
        }


def test_a_custom_role_can_hold_manage_but_never_approve() -> None:
    from pydantic import ValidationError

    from cyberrange.policy import RoleDefinition

    RoleDefinition(id="acme.definer", permissions=(DEFINITION_MANAGE,))
    with pytest.raises(ValidationError) as err:
        RoleDefinition(id="acme.approver", permissions=(DEFINITION_APPROVE,))
    assert "restricted_permission" in str(err.value)


# ------------------------------------------------------- T55: knowledge center permissions

KNOWLEDGE = ("knowledge.view", "knowledge.publish", "knowledge.manage")


def test_knowledge_permissions_are_in_the_catalog_and_enforced_by_a_service() -> None:
    for permission in KNOWLEDGE:
        spec = PERMISSION_CATALOG[permission]
        assert spec.area == "knowledge" and spec.description.strip()
        assert spec.action is None and not spec.restricted  # a custom role may hold them
        assert actions_for(permission) == ()
    assert [s.id for s in catalog_by_area()["knowledge"]] == sorted(KNOWLEDGE)


def test_knowledge_permissions_are_granted_to_the_documented_roles_only() -> None:
    holders = {
        p: {r.value for r, perms in PLATFORM_ROLE_PERMISSIONS.items() if p in perms}
        for p in KNOWLEDGE
    }
    assert holders["knowledge.view"] == {
        "viewer",
        "scenario_author",
        "knowledge_curator",
        "platform_admin",
    }
    assert holders["knowledge.publish"] == {
        "scenario_author",
        "knowledge_curator",
        "platform_admin",
    }
    assert holders["knowledge.manage"] == {"knowledge_curator", "platform_admin"}
    ranges = {
        p: {r.value for r, perms in RANGE_ROLE_PERMISSIONS.items() if p in perms} for p in KNOWLEDGE
    }
    assert ranges["knowledge.view"] == {
        "template_owner",
        "trainer",
        "range_operator",
        "tenant_admin",
    }
    assert ranges["knowledge.publish"] == {"template_owner", "tenant_admin"}
    assert ranges["knowledge.manage"] == {"tenant_admin"}
    for role in ("auditor", "evaluator", "security_approver", "vendor_operator"):
        assert not range_role_permissions([role]) & set(KNOWLEDGE)


def test_a_custom_role_can_hold_every_knowledge_permission() -> None:
    from cyberrange.policy import RoleDefinition

    role = RoleDefinition(id="acme.librarian", permissions=KNOWLEDGE)
    assert set(role.permissions) == set(KNOWLEDGE)


# ----------------------------------------- T70 / A4.8: settings, virtualization, secret


def test_revision3_permissions_and_default_holders_match_amendment_a4_8() -> None:
    from pydantic import ValidationError

    from cyberrange.policy import RoleDefinition

    expected = {
        SETTINGS_VIEW: ("settings", False),
        SETTINGS_MANAGE: ("settings", True),
        VIRTUALIZATION_VIEW: ("virtualization", False),
        VIRTUALIZATION_MANAGE: ("virtualization", True),
        SECRET_WRITE: ("secret", True),
    }
    for perm, (area, is_restricted) in expected.items():
        spec = PERMISSION_CATALOG[perm]
        assert spec.area == area
        assert spec.action is None
        assert spec.restricted is is_restricted
        assert spec.description.strip()
        assert actions_for(perm) == ()

    assert {SETTINGS_MANAGE, VIRTUALIZATION_MANAGE, SECRET_WRITE} <= restricted_permissions()

    # Default platform-role holders
    for perm in expected:
        holders = {r for r, perms in PLATFORM_ROLE_PERMISSIONS.items() if perm in perms}
        assert holders == {PlatformRole.PLATFORM_ADMIN}, perm

    # Default range-role holders
    range_holders = {
        p: {r for r, perms in RANGE_ROLE_PERMISSIONS.items() if p in perms} for p in expected
    }
    assert range_holders[SETTINGS_VIEW] == set()
    assert range_holders[SETTINGS_MANAGE] == set()
    assert range_holders[VIRTUALIZATION_VIEW] == {Role.RANGE_OPERATOR, Role.TENANT_ADMIN}
    assert range_holders[VIRTUALIZATION_MANAGE] == set()
    assert range_holders[SECRET_WRITE] == {Role.TENANT_ADMIN}

    # Custom roles: settings.view and virtualization.view yes; approver-grade three no
    custom = RoleDefinition(
        id="acme.ops_observer",
        permissions=(SETTINGS_VIEW, VIRTUALIZATION_VIEW),
    )
    assert set(custom.permissions) == {SETTINGS_VIEW, VIRTUALIZATION_VIEW}
    for restricted_perm in (SETTINGS_MANAGE, VIRTUALIZATION_MANAGE, SECRET_WRITE):
        with pytest.raises(ValidationError) as err:
            RoleDefinition(id="acme.bad", permissions=(restricted_perm,))
        assert "restricted_permission" in str(err.value)
