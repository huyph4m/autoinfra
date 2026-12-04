"""What roles grant, as catalog permissions (task T48): the basis of the grant guard and of
the effective-permission query.

* Platform roles and custom roles hold exactly their catalog permissions (T41).
* A range role (plan §8.1, §11) holds what the policy bundle's rules give it (plus the few
  service-enforced permissions in ``RANGE_ROLE_PERMISSIONS``). Permissions behind
  ``RANGE_ACCESS_ACTIONS`` (connect, reset, run, access request) are **conditional**: the
  engine never grants them from a role alone, only with reservation membership inside the
  window, so they are reported as conditional and are not counted when asking whether a
  caller "holds" what it grants (they would give a grantee no standing power).

``custom roles never reach the approver powers``: the catalog marks approver-grade
permissions ``restricted`` and refuses them in a custom role, and an approval's approver is
a closed ``Role`` - a custom role identifier cannot even be written there.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from cyberrange.domain import PlatformRole, Role, is_builtin_role
from cyberrange.policy import (
    PERMISSION_CATALOG,
    PLATFORM_ROLE_PERMISSIONS,
    PolicyBundle,
    RoleResolver,
    permission_for,
)
from cyberrange.policy.actions import RANGE_ACCESS_ACTIONS, RuleEffect
from cyberrange.policy.catalog import RANGE_ROLE_PERMISSIONS

ACCESS_PERMISSIONS: frozenset[str] = frozenset(permission_for(a) for a in RANGE_ACCESS_ACTIONS)
"""Permissions that are only ever conditional (reservation membership and window)."""


@dataclass(frozen=True)
class RoleGrants:
    """The permissions one role gives."""

    permissions: frozenset[str]
    """Catalog permissions held outright."""
    conditional: frozenset[str]
    """Held only with reservation membership inside the reservation window."""

    @property
    def all(self) -> frozenset[str]:
        return self.permissions | self.conditional


def builtin_grants(role: str, bundle: PolicyBundle) -> RoleGrants | None:
    """Grants of a built-in role; ``None`` if ``role`` is not built in."""
    if role in set(PlatformRole):
        return RoleGrants(PLATFORM_ROLE_PERMISSIONS[PlatformRole(role)], frozenset())
    if not is_builtin_role(role):
        return None
    member = Role(role)
    held = set(RANGE_ROLE_PERMISSIONS.get(member, frozenset()))
    conditional: set[str] = set()
    for rule in bundle.authorization:
        if member in rule.roles and rule.effect is not RuleEffect.DENY:
            for action in rule.actions:
                (conditional if action in RANGE_ACCESS_ACTIONS else held).add(
                    permission_for(action)
                )
    return RoleGrants(frozenset(held), frozenset(conditional))


def role_grants(
    role: str, *, tenant: str, resolver: RoleResolver, bundle: PolicyBundle
) -> RoleGrants | None:
    """Grants of any role for ``tenant``; ``None`` if it is neither built in nor a custom role
    this tenant can resolve (an unknown role grants nothing)."""
    builtin = builtin_grants(role, bundle)
    if builtin is not None:
        return builtin
    definition = resolver.resolve(role, tenant=tenant)
    if definition is None or definition.id != role:
        return None
    return RoleGrants(frozenset(definition.permissions), frozenset())


def held_permissions(
    roles: Iterable[str], *, tenant: str, resolver: RoleResolver, bundle: PolicyBundle
) -> frozenset[str]:
    """Every permission (outright or conditional) a holder of ``roles`` has in ``tenant``."""
    out: set[str] = set()
    for role in roles:
        grants = role_grants(role, tenant=tenant, resolver=resolver, bundle=bundle)
        if grants is not None:
            out |= grants.all
    return frozenset(out)


def principal_holds(
    roles: Iterable[str],
    permission: str,
    *,
    tenant: str,
    resolver: RoleResolver,
    bundle: PolicyBundle,
) -> bool:
    """Whether a holder of ``roles`` has ``permission`` outright (a conditional access
    permission does not count) in ``tenant``."""
    for role in roles:
        grants = role_grants(role, tenant=tenant, resolver=resolver, bundle=bundle)
        if grants is not None and permission in grants.permissions:
            return True
    return False


def unheld(wanted: Iterable[str], held: frozenset[str]) -> tuple[str, ...]:
    """The permissions of ``wanted`` the caller does not hold (conditional access permissions
    are exempt, see the module docstring), sorted."""
    return tuple(sorted({p for p in wanted if p not in held and p not in ACCESS_PERMISSIONS}))


PERMISSION_ATTR = "__cr_permission__"


def requires_permission[F: Callable[..., Any]](dependency: F, permission: str) -> F:
    """Mark a route dependency as one that needs catalog ``permission``.

    ``tests/rbac`` walks every registered route and fails for a marked permission the catalog
    lacks, so a route cannot ship requiring a permission nobody can hold (T48 criterion 1)."""
    setattr(dependency, PERMISSION_ATTR, permission)
    return dependency


def required_permission(dependency: Callable[..., Any]) -> str | None:
    """The permission a dependency was marked with, if any."""
    found = getattr(dependency, PERMISSION_ATTR, None)
    return found if isinstance(found, str) else None


def describe(permission: str) -> dict[str, object]:
    spec = PERMISSION_CATALOG[permission]
    return {"id": spec.id, "area": spec.area, "description": spec.description}
