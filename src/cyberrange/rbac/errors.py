"""Stable error codes of the role and assignment service (task T48)."""

from __future__ import annotations

from cyberrange.domain import ConflictError, NotFoundError, PolicyDeniedError


class RoleNotFoundError(NotFoundError):
    default_code = "role_not_found"


class AssignmentNotFoundError(NotFoundError):
    default_code = "assignment_not_found"


class BuiltinRoleImmutableError(ConflictError):
    default_code = "builtin_role_immutable"


class RoleInUseError(ConflictError):
    default_code = "role_in_use"


class GrantEscalationError(PolicyDeniedError):
    """The caller tried to grant a permission it does not hold (invariant 15)."""

    default_code = "grant_exceeds_caller"
