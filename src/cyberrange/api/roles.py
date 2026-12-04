"""Where a signed-in user's roles come from (task T45; assignments are task T48).

A session identifies a *user*; the policy engine needs a :class:`~cyberrange.domain.Principal`
with roles. :class:`RoleSource` is the seam between them. The default source grants exactly
one thing: the ``platform_admin`` platform role to a user flagged as platform administrator
(task T40). Every other user holds **no role** until an assignment store (T48) is plugged
in, and a user with no role is authenticated but authorised for nothing (fail closed).

:class:`StaticRoleSource` is for tests and fixtures: roles keyed by login name.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Protocol, runtime_checkable

from cyberrange.domain import PlatformRole
from cyberrange.identity import User


@runtime_checkable
class RoleSource(Protocol):
    def roles_for(self, user: User, tenant: str) -> tuple[str, ...]:
        """Role identifiers ``user`` holds in ``tenant`` (empty: none, so no access)."""
        ...

    def projects_for(self, user: User, tenant: str) -> tuple[str, ...]:
        """Projects ``user`` is a member of in ``tenant``."""
        ...


class PlatformAdminRoleSource:
    """The default: only the platform-administrator flag confers a role."""

    def roles_for(self, user: User, tenant: str) -> tuple[str, ...]:
        if user.platform_admin and user.in_tenant(tenant):
            return (PlatformRole.PLATFORM_ADMIN.value,)
        return ()

    def projects_for(self, user: User, tenant: str) -> tuple[str, ...]:
        return ()


class StaticRoleSource(PlatformAdminRoleSource):
    """Fixed roles per login (a test seam; the platform-admin flag still applies)."""

    def __init__(
        self,
        roles: Mapping[str, Iterable[str]] | None = None,
        projects: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        self._roles = {k: tuple(v) for k, v in (roles or {}).items()}
        self._projects = {k: tuple(v) for k, v in (projects or {}).items()}

    def assign(self, login: str, *roles: str) -> None:
        self._roles[login] = tuple(roles)

    def roles_for(self, user: User, tenant: str) -> tuple[str, ...]:
        base = super().roles_for(user, tenant)
        extra = self._roles.get(user.login, ()) if user.in_tenant(tenant) else ()
        return tuple(sorted(set(base) | set(extra)))

    def projects_for(self, user: User, tenant: str) -> tuple[str, ...]:
        return self._projects.get(user.login, ()) if user.in_tenant(tenant) else ()
