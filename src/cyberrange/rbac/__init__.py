"""Role and permission management (task T48; decision D10).

Custom roles as named, versioned permission sets, assignments of a user to a role at
platform, tenant or project scope, the effective-permission query, and the guards of
invariant 15 (nobody grants a permission they do not hold; approver powers stay with the
built-in approver roles). :class:`RbacRoleSource` plugs into the API as the role source and
the policy engine's ``RoleResolver``.
"""

from cyberrange.rbac.bootstrap import apply_bootstrap_assignments
from cyberrange.rbac.errors import (
    AssignmentNotFoundError,
    BuiltinRoleImmutableError,
    GrantEscalationError,
    RoleInUseError,
    RoleNotFoundError,
)
from cyberrange.rbac.models import (
    PLATFORM_KEY,
    Assignment,
    AssignmentScope,
    RoleRecord,
    role_content_hash,
)
from cyberrange.rbac.permissions import (
    ACCESS_PERMISSIONS,
    PERMISSION_ATTR,
    RoleGrants,
    builtin_grants,
    held_permissions,
    principal_holds,
    required_permission,
    requires_permission,
    role_grants,
    unheld,
)
from cyberrange.rbac.service import (
    EffectiveGrant,
    EffectivePermission,
    EffectiveReport,
    RbacService,
)
from cyberrange.rbac.source import FLAG_SOURCE, RbacRoleSource
from cyberrange.rbac.store import InMemoryRbacStore, RbacStore, SqliteRbacStore

__all__ = [
    "ACCESS_PERMISSIONS",
    "FLAG_SOURCE",
    "PERMISSION_ATTR",
    "PLATFORM_KEY",
    "Assignment",
    "AssignmentNotFoundError",
    "AssignmentScope",
    "BuiltinRoleImmutableError",
    "EffectiveGrant",
    "EffectivePermission",
    "EffectiveReport",
    "GrantEscalationError",
    "InMemoryRbacStore",
    "RbacRoleSource",
    "RbacService",
    "RbacStore",
    "RoleGrants",
    "RoleInUseError",
    "RoleNotFoundError",
    "RoleRecord",
    "SqliteRbacStore",
    "apply_bootstrap_assignments",
    "builtin_grants",
    "held_permissions",
    "principal_holds",
    "required_permission",
    "requires_permission",
    "role_content_hash",
    "role_grants",
    "unheld",
]
