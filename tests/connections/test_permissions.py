"""Catalog-backed rights: built-in roles, custom roles through a resolver, unknown roles."""

from __future__ import annotations

from cyberrange.connections import (
    CONNECTION_MANAGE,
    CONNECTION_USE,
    CatalogConnectionPermissions,
)
from cyberrange.domain import Principal
from cyberrange.policy import RoleDefinition


class Resolver:
    def __init__(self, *definitions: RoleDefinition) -> None:
        self._by_id = {d.id: d for d in definitions}

    def resolve(self, role: str, *, tenant: str) -> RoleDefinition | None:
        return self._by_id.get(role)


def who(*roles: str, tenant: str = "acme") -> Principal:
    return Principal(id="p", tenant=tenant, roles=roles)


def test_built_in_roles_hold_the_documented_connection_permissions() -> None:
    perms = CatalogConnectionPermissions()
    expectations = {
        "platform_admin": (True, True),
        "tenant_admin": (True, True),
        "scenario_author": (True, False),
        "template_owner": (True, False),
        "range_operator": (True, False),
        "trainer": (True, False),
        "viewer": (False, False),
        "trainee": (False, False),
        "auditor": (False, False),
    }
    for role, (use, manage) in expectations.items():
        assert perms.holds(who(role), CONNECTION_USE) is use, role
        assert perms.holds(who(role), CONNECTION_MANAGE) is manage, role


def test_custom_roles_are_resolved_by_the_role_source() -> None:
    resolver = Resolver(
        RoleDefinition(id="acme.user", permissions=("connection.use",)),
        RoleDefinition(id="acme.admin", permissions=("connection.manage",)),
        RoleDefinition(id="globex.only", permissions=("connection.manage",), tenant="globex"),
    )
    perms = CatalogConnectionPermissions(resolver)
    assert perms.holds(who("acme.user"), CONNECTION_USE)
    assert not perms.holds(who("acme.user"), CONNECTION_MANAGE)
    assert perms.holds(who("acme.admin"), CONNECTION_MANAGE)
    assert not perms.holds(who("globex.only"), CONNECTION_MANAGE)  # another tenant's role
    assert not perms.holds(who("acme.unknown"), CONNECTION_USE)  # grants nothing
    assert not CatalogConnectionPermissions().holds(who("acme.user"), CONNECTION_USE)
