"""Assignment-backed role source and custom-role resolver (task T48).

:class:`RbacRoleSource` is both halves of the seam T41 and T45 left open:

* ``roles_for`` / ``projects_for`` (T45's ``RoleSource``): the roles a signed-in user holds in
  a tenant, recomputed from the store on **every request**, so a revoked assignment stops
  working on the next one. The platform-administrator flag of the user (task T40) still
  confers ``platform_admin``; that role is never an assignment, so the identity service's
  last-administrator guard stays the single authority over it.
* ``resolve`` (T41's ``RoleResolver``): the definition of a custom role for a tenant. A
  tenant's own role is found first, then a platform-wide one; another tenant's role is never
  found.

A **project-scoped** assignment contributes the project to ``projects_for`` (membership) but
no role: the policy engine takes a flat role list and cannot confine a role to one project,
and handing the role out tenant-wide would be broader than what was granted (fail closed).
"""

from __future__ import annotations

from pydantic import ValidationError

from cyberrange.domain import PlatformRole
from cyberrange.identity import User
from cyberrange.policy import RoleDefinition
from cyberrange.rbac.models import PLATFORM_KEY, Assignment, AssignmentScope
from cyberrange.rbac.store import RbacStore

FLAG_SOURCE = "platform_admin_flag"
"""The ``source`` the effective-permission query reports for the user's administrator flag."""


class RbacRoleSource:
    def __init__(self, store: RbacStore) -> None:
        self.store = store

    def applicable(self, user: User, tenant: str) -> tuple[Assignment, ...]:
        """Active role-carrying assignments of ``user`` in ``tenant`` (never project scope)."""
        if not user.in_tenant(tenant):
            return ()
        return tuple(
            a
            for a in self.store.active_for_user(user.id)
            if a.scope is AssignmentScope.PLATFORM
            or (a.scope is AssignmentScope.TENANT and a.tenant == tenant)
        )

    def roles_for(self, user: User, tenant: str) -> tuple[str, ...]:
        if not user.in_tenant(tenant):
            return ()
        roles = {a.role for a in self.applicable(user, tenant)}
        if user.platform_admin:
            roles.add(PlatformRole.PLATFORM_ADMIN.value)
        return tuple(sorted(roles))

    def projects_for(self, user: User, tenant: str) -> tuple[str, ...]:
        if not user.in_tenant(tenant):
            return ()
        return tuple(
            sorted(
                {
                    a.project
                    for a in self.store.active_for_user(user.id)
                    if a.scope is AssignmentScope.PROJECT and a.tenant == tenant and a.project
                }
            )
        )

    def resolve(self, role: str, *, tenant: str) -> RoleDefinition | None:
        for key in (tenant, PLATFORM_KEY):
            record = self.store.latest_role(key, role)
            if record is None:
                continue
            if record.deleted:
                return None
            try:
                return RoleDefinition(
                    id=record.id,
                    description=record.description,
                    tenant=record.tenant,
                    permissions=record.permissions,
                )
            except ValidationError:
                return None  # a stored role that no longer validates grants nothing
        return None
