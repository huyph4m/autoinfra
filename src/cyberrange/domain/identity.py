"""Who is acting: an authenticated principal with tenant, roles and project attributes.

Authorization decisions are made by ``cyberrange.policy``; this is only the shared shape
that identity providers produce and policy, access and the API consume.
"""

from __future__ import annotations

from pydantic import Field, field_validator

from cyberrange.domain.common import DomainModel, Name
from cyberrange.domain.enums import PrincipalKind
from cyberrange.domain.roles import RoleRef


class Principal(DomainModel):
    id: Name
    tenant: Name
    kind: PrincipalKind = PrincipalKind.USER
    roles: tuple[RoleRef, ...] = Field(min_length=1)
    projects: tuple[Name, ...] = ()
    display_name: str = ""

    @field_validator("roles", "projects")
    @classmethod
    def _normalise(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(values)))

    def has_role(self, role: str) -> bool:
        return role in self.roles
