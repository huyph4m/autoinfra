"""Role and assignment records (task T48). Frozen: a stored fact is never edited in place."""

from __future__ import annotations

from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    Name,
    Permission,
    RoleRef,
    Text,
    UtcDatetime,
    canonical_hash,
)

PLATFORM_KEY = "*"
"""Store key standing for 'no tenant' (a platform-wide role)."""


class AssignmentScope(StrEnum):
    PLATFORM = "platform"
    """Applies in every tenant the user belongs to; needs a platform administrator."""
    TENANT = "tenant"
    """Applies in one tenant only."""
    PROJECT = "project"
    """Binds the user to a project of one tenant (membership); see ``rbac.source``."""


def role_content_hash(
    role: str, tenant: str | None, permissions: tuple[str, ...], description: str = ""
) -> str:
    """The hash an audit event records for a role's content (before and after a change)."""
    return canonical_hash(
        {
            "role": role,
            "tenant": tenant,
            "description": description,
            "permissions": sorted(set(permissions)),
        }
    )


class RoleRecord(DomainModel):
    """One version of a custom role. The latest version is the role; a deleted role's latest
    version has ``deleted`` set (the history stays)."""

    id: RoleRef
    tenant: Name | None = None
    version: int = Field(ge=1)
    description: Text = ""
    permissions: tuple[Permission, ...] = Field(min_length=1)
    content_hash: str
    created_by: Name
    created_at: UtcDatetime
    deleted: bool = False

    @model_validator(mode="after")
    def _hash_matches(self) -> Self:
        expected = role_content_hash(self.id, self.tenant, self.permissions, self.description)
        if self.content_hash != expected:
            raise PydanticCustomError("role_hash_mismatch", "content hash does not match the role")
        return self

    @property
    def tenant_key(self) -> str:
        return self.tenant or PLATFORM_KEY


class Assignment(DomainModel):
    """A user bound to a role at one scope. Revoked assignments are kept, never deleted."""

    id: str
    user_id: str
    role: RoleRef
    scope: AssignmentScope
    tenant: Name | None = None
    project: Name | None = None
    role_hash: str
    """The content hash of the role when it was assigned (audit evidence)."""
    created_by: Name
    created_at: UtcDatetime
    revoked_at: UtcDatetime | None = None
    revoked_by: Name | None = None

    @model_validator(mode="after")
    def _scope_shape(self) -> Self:
        want_tenant = self.scope is not AssignmentScope.PLATFORM
        want_project = self.scope is AssignmentScope.PROJECT
        if (self.tenant is not None) != want_tenant or (self.project is not None) != want_project:
            raise PydanticCustomError(
                "assignment_scope_shape", "tenant and project must match the assignment scope"
            )
        return self

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def key(self) -> tuple[str, str, str, str, str]:
        """Identity of the binding (a repeated active binding is the same assignment)."""
        return (
            self.user_id,
            self.role,
            self.scope.value,
            self.tenant or "",
            self.project or "",
        )
