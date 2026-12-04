"""The role and assignment service (task T48). See the package docstring.

Every change is audited with the actor, the target and the content hash of the role before
and after (``hash_before`` / ``hash_after``; ``None`` where there was none); every refusal on
a guard is audited as ``denied``. Reads are tenant-scoped on every path: an object of
another tenant is the same 404 as one that does not exist.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from cyberrange.domain import (
    BUILTIN_ROLES,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PlatformRole,
    PolicyDeniedError,
    Principal,
    is_builtin_role,
)
from cyberrange.identity import IdentityService, User
from cyberrange.policy import PERMISSION_CATALOG, PolicyBundle, RoleDefinition
from cyberrange.policy.catalog import (
    catalog_by_area,
    restricted_permissions,
    unknown_permissions,
)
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
    RoleGrants,
    builtin_grants,
    held_permissions,
    principal_holds,
    role_grants,
    unheld,
)
from cyberrange.rbac.source import FLAG_SOURCE, RbacRoleSource

_USER_ID_PREFIX = "usr_"
SYSTEM_ACTOR = "system.bootstrap"
"""The audit actor of configured bootstrap assignments."""


@dataclass(frozen=True)
class EffectiveGrant:
    role: str
    scope: str
    """``platform``, ``tenant``, or ``platform_admin_flag`` for the user's administrator flag."""
    assignment_id: str | None
    conditional: bool


@dataclass(frozen=True)
class EffectivePermission:
    permission: str
    area: str
    description: str
    conditional: bool
    """True when every grant is conditional (reservation membership inside its window)."""
    grants: tuple[EffectiveGrant, ...]


@dataclass(frozen=True)
class EffectiveReport:
    user_id: str
    tenant: str
    permissions: tuple[EffectivePermission, ...]
    unresolved_roles: tuple[str, ...]
    """Assigned roles that grant nothing now (an unknown or foreign custom role)."""
    project_assignments: tuple[Assignment, ...]


def _unknown_user() -> NotFoundError:
    return NotFoundError("user not found", code="user_not_found", details={})


class RbacService:
    def __init__(
        self,
        *,
        source: RbacRoleSource,
        identity: IdentityService,
        bundle: PolicyBundle,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._source = source
        self._store = source.store
        self._identity = identity
        self._bundle = bundle
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._lock = threading.RLock()

    # ----------------------------------------------------------------- permissions

    def is_platform_admin(self, principal: Principal) -> bool:
        return PlatformRole.PLATFORM_ADMIN.value in principal.roles

    def held(self, principal: Principal) -> frozenset[str]:
        """Every permission the principal holds in its tenant (outright or conditional)."""
        return held_permissions(
            principal.roles, tenant=principal.tenant, resolver=self._source, bundle=self._bundle
        )

    def holds(self, principal: Principal, permission: str) -> bool:
        """Whether the principal holds ``permission`` outright (not conditionally)."""
        return principal_holds(
            principal.roles,
            permission,
            tenant=principal.tenant,
            resolver=self._source,
            bundle=self._bundle,
        )

    # ----------------------------------------------------------------------- audit

    def _emit(
        self,
        principal: Principal,
        action: str,
        subject_type: str,
        subject_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        *,
        tenant: str | None = None,
        **details: Any,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=principal.id,
                action=action,
                subject_type=subject_type,
                subject_id=subject_id[:200] or "-",
                tenant=tenant or principal.tenant,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def _deny(
        self, principal: Principal, action: str, subject: str, error: PolicyDeniedError, **d: Any
    ) -> PolicyDeniedError:
        self._emit(
            principal,
            action,
            "role",
            subject,
            AuditOutcome.DENIED,
            reason=error.code,
            **d,
        )
        return error

    def _require_platform(self, principal: Principal, action: str, subject: str) -> None:
        if not self.is_platform_admin(principal):
            raise self._deny(
                principal,
                action,
                subject,
                PolicyDeniedError(
                    "this needs platform scope (a platform administrator)",
                    code="platform_scope_required",
                ),
            )

    # ---------------------------------------------------------------------- catalog

    def catalog(self) -> dict[str, tuple[Any, ...]]:
        """The permission catalog by area (read-only, from the policy package)."""
        return catalog_by_area()

    def builtin_role_ids(self) -> tuple[str, ...]:
        return tuple(sorted(BUILTIN_ROLES))

    def builtin(self, role: str) -> RoleGrants:
        grants = builtin_grants(role, self._bundle)
        if grants is None:
            raise RoleNotFoundError("role not found", code="role_not_found")
        return grants

    # ------------------------------------------------------------------ custom roles

    def _target_tenant(
        self, principal: Principal, *, platform: bool, tenant: str | None, action: str, subject: str
    ) -> str | None:
        """The tenant a role operation acts on (``None`` = platform-wide)."""
        if not platform:
            return principal.tenant
        self._require_platform(principal, action, subject)
        return tenant

    def _visible_record(
        self, principal: Principal, role: str, *, platform: bool, tenant: str | None
    ) -> RoleRecord:
        """The role's latest live record or the standard 404 (another tenant's role is 404)."""
        keys: list[str]
        if platform and self.is_platform_admin(principal):
            keys = [tenant or PLATFORM_KEY]
        else:
            keys = [principal.tenant, PLATFORM_KEY]
        for key in keys:
            record = self._store.latest_role(key, role)
            if record is not None and not record.deleted:
                return record
        raise RoleNotFoundError("role not found", details={})

    def list_roles(
        self, principal: Principal, *, platform: bool, tenant: str | None = None
    ) -> tuple[RoleRecord, ...]:
        if platform:
            self._require_platform(principal, "rbac.role_list", "-")
        out = []
        for record in self._store.latest_roles():
            if record.deleted:
                continue
            if platform:
                if tenant is None or record.tenant == tenant:
                    out.append(record)
            elif record.tenant in (None, principal.tenant):
                out.append(record)
        return tuple(out)

    def get_role(
        self, principal: Principal, role: str, *, platform: bool = False, tenant: str | None = None
    ) -> RoleRecord:
        if platform:
            self._require_platform(principal, "rbac.role_get", role)
        return self._visible_record(principal, role, platform=platform, tenant=tenant)

    def role_versions(
        self, principal: Principal, role: str, *, platform: bool = False, tenant: str | None = None
    ) -> tuple[RoleRecord, ...]:
        record = self.get_role(principal, role, platform=platform, tenant=tenant)
        return self._store.role_versions(record.tenant_key, role)

    def _checked_permissions(self, permissions: Iterable[str]) -> tuple[str, ...]:
        wanted = tuple(sorted(set(permissions)))
        if not wanted:
            raise DomainValidationError("a role needs at least one permission", code="role_empty")
        unknown = unknown_permissions(wanted)
        if unknown:
            raise DomainValidationError(
                "permissions not in the catalog",
                code="unknown_permission",
                details={"permissions": list(unknown)},
            )
        restricted = sorted(set(wanted) & restricted_permissions())
        if restricted:
            raise DomainValidationError(
                "approver-grade permissions are reserved to built-in roles",
                code="restricted_permission",
                details={"permissions": restricted},
            )
        return wanted

    def _guard_grant(
        self, principal: Principal, action: str, subject: str, wanted: Iterable[str], **d: Any
    ) -> None:
        """Invariant 15: refuse any permission the caller does not hold itself."""
        missing = unheld(wanted, self.held(principal))
        if missing:
            raise self._deny(
                principal,
                action,
                subject,
                GrantEscalationError(
                    "a permission cannot be granted by someone who does not hold it",
                    details={"permissions": list(missing)},
                ),
                permissions=list(missing),
                **d,
            )

    def create_role(
        self,
        principal: Principal,
        *,
        role: str,
        description: str,
        permissions: Iterable[str],
        platform: bool = False,
        tenant: str | None = None,
    ) -> RoleRecord:
        target = self._target_tenant(
            principal, platform=platform, tenant=tenant, action="rbac.role_create", subject=role
        )
        if is_builtin_role(role):
            raise BuiltinRoleImmutableError(
                "built-in roles cannot be defined or changed", details={"role": role[:64]}
            )
        wanted = self._checked_permissions(permissions)
        try:
            RoleDefinition(id=role, description=description, tenant=target, permissions=wanted)
        except ValidationError as exc:
            raise DomainValidationError(
                "invalid role", code="role_invalid", details={"errors": _error_types(exc)}
            ) from None
        self._guard_grant(principal, "rbac.role_create", role, wanted, role=role)
        with self._lock:
            key = target or PLATFORM_KEY
            latest = self._store.latest_role(key, role)
            if latest is not None and not latest.deleted:
                raise ConflictError("the role already exists", code="role_exists")
            if target is not None:
                shared = self._store.latest_role(PLATFORM_KEY, role)
                if shared is not None and not shared.deleted:
                    raise ConflictError("the role already exists", code="role_exists")
            else:  # a platform-wide role may not be shadowed by a tenant's role of that name
                taken = any(r.id == role and not r.deleted for r in self._store.latest_roles())
                if taken:
                    raise ConflictError("the role already exists", code="role_exists")
            record = RoleRecord(
                id=role,
                tenant=target,
                version=1 if latest is None else latest.version + 1,
                description=description,
                permissions=wanted,
                content_hash=role_content_hash(role, target, wanted, description),
                created_by=principal.id,
                created_at=self._clock.now(),
            )
            self._store.put_role(record)
        self._emit(
            principal,
            "rbac.role_create",
            "role",
            role,
            tenant=target,
            role=role,
            version=record.version,
            hash_before=None,
            hash_after=record.content_hash,
            permissions=list(record.permissions),
        )
        return record

    def update_role(
        self,
        principal: Principal,
        *,
        role: str,
        description: str | None,
        permissions: Iterable[str] | None,
        expected_version: int | None = None,
        platform: bool = False,
        tenant: str | None = None,
    ) -> RoleRecord:
        if is_builtin_role(role):
            raise BuiltinRoleImmutableError(
                "built-in roles cannot be defined or changed", details={"role": role[:64]}
            )
        with self._lock:
            current = self.get_role(principal, role, platform=platform, tenant=tenant)
            if current.tenant is None and not self.is_platform_admin(principal):
                self._require_platform(principal, "rbac.role_update", role)
            if expected_version is not None and expected_version != current.version:
                raise ConflictError(
                    "the role changed since it was read",
                    code="version_conflict",
                    details={"current_version": current.version},
                )
            new_permissions = (
                current.permissions
                if permissions is None
                else self._checked_permissions(permissions)
            )
            new_description = current.description if description is None else description
            added = sorted(set(new_permissions) - set(current.permissions))
            self._guard_grant(principal, "rbac.role_update", role, added, role=role)
            new_hash = role_content_hash(role, current.tenant, new_permissions, new_description)
            if new_hash == current.content_hash:
                return current  # nothing changed: no new version, no audit
            record = RoleRecord(
                id=role,
                tenant=current.tenant,
                version=current.version + 1,
                description=new_description,
                permissions=new_permissions,
                content_hash=new_hash,
                created_by=principal.id,
                created_at=self._clock.now(),
            )
            self._store.put_role(record)
        self._emit(
            principal,
            "rbac.role_update",
            "role",
            role,
            tenant=current.tenant,
            role=role,
            version=record.version,
            hash_before=current.content_hash,
            hash_after=record.content_hash,
            assignees=sum(1 for a in self._store.assignments() if a.active and a.role == role),
            permissions_added=added,
            permissions_removed=sorted(set(current.permissions) - set(new_permissions)),
        )
        return record

    def delete_role(
        self, principal: Principal, *, role: str, platform: bool = False, tenant: str | None = None
    ) -> None:
        if is_builtin_role(role):
            raise BuiltinRoleImmutableError(
                "built-in roles cannot be deleted", details={"role": role[:64]}
            )
        with self._lock:
            current = self.get_role(principal, role, platform=platform, tenant=tenant)
            if current.tenant is None and not self.is_platform_admin(principal):
                self._require_platform(principal, "rbac.role_delete", role)
            holders = [
                a
                for a in self._store.assignments()
                if a.active and a.role == role and current.tenant in (None, a.tenant)
            ]
            if holders:
                raise RoleInUseError(
                    "the role is still assigned and cannot be deleted",
                    details={"assignments": len(holders)},
                )
            tombstone = current.evolve(
                version=current.version + 1,
                deleted=True,
                created_by=principal.id,
                created_at=self._clock.now(),
            )
            self._store.put_role(tombstone)
        self._emit(
            principal,
            "rbac.role_delete",
            "role",
            role,
            tenant=current.tenant,
            role=role,
            version=tombstone.version,
            hash_before=current.content_hash,
            hash_after=None,
        )

    # -------------------------------------------------------------------- users

    def _user(self, principal: Principal, user_id: str, tenant: str | None) -> User:
        """The user, or the standard 404: another tenant's user, an unknown one and (for a
        caller below platform scope) a platform administrator are indistinguishable."""
        if not user_id.startswith(_USER_ID_PREFIX):
            raise _unknown_user()
        platform = self.is_platform_admin(principal)
        scope = tenant if tenant is not None else (None if platform else principal.tenant)
        try:
            user = self._identity.get_user(actor=principal.id, scope=scope, user_id=user_id)
        except NotFoundError:
            raise _unknown_user() from None
        except PolicyDeniedError:
            raise _unknown_user() from None
        if user.platform_admin and not platform:
            raise _unknown_user()
        return user

    # ---------------------------------------------------------------- assignments

    def _assignable_role(
        self, role: str, scope: AssignmentScope, tenant: str | None
    ) -> tuple[RoleGrants, str]:
        """Grants and content hash of ``role`` for the scope, or the standard 404."""
        if role == PlatformRole.PLATFORM_ADMIN.value:
            raise ConflictError(
                "platform administration is held through the user's administrator flag "
                "(PATCH /users/{id} at platform scope), never an assignment",
                code="platform_admin_by_flag",
            )
        builtin = builtin_grants(role, self._bundle)
        if builtin is not None:
            return builtin, role_content_hash(role, None, tuple(sorted(builtin.all)))
        if scope is AssignmentScope.PLATFORM:
            record = self._store.latest_role(PLATFORM_KEY, role)
        else:
            assert tenant is not None
            record = self._store.latest_role(tenant, role)
            if record is None or record.deleted:
                record = self._store.latest_role(PLATFORM_KEY, role)
        if record is None or record.deleted:
            raise RoleNotFoundError("role not found", details={})
        return RoleGrants(frozenset(record.permissions), frozenset()), record.content_hash

    def assign(
        self,
        principal: Principal,
        *,
        user_id: str,
        role: str,
        scope: AssignmentScope,
        tenant: str | None = None,
        project: str | None = None,
    ) -> tuple[Assignment, bool]:
        """Bind a user to a role. Returns the assignment and whether it is new (repeating an
        active binding returns it unchanged)."""
        if scope is AssignmentScope.PLATFORM:
            self._require_platform(principal, "rbac.assignment_create", role)
            if tenant is not None or project is not None:
                raise DomainValidationError(
                    "a platform assignment names no tenant or project", code="scope_invalid"
                )
            target_tenant = None
        else:
            target_tenant = tenant or principal.tenant
            if target_tenant != principal.tenant:
                self._require_platform(principal, "rbac.assignment_create", role)
            if (scope is AssignmentScope.PROJECT) != (project is not None):
                raise DomainValidationError(
                    "a project assignment names a project and no other scope does",
                    code="scope_invalid",
                )
        user = self._user(principal, user_id, target_tenant)
        if scope is not AssignmentScope.PLATFORM and not user.in_tenant(target_tenant or ""):
            raise _unknown_user()
        grants, role_hash = self._assignable_role(role, scope, target_tenant)
        self._guard_grant(
            principal,
            "rbac.assignment_create",
            role,
            grants.all,
            role=role,
            user_id=user.id,
            scope=scope.value,
        )
        with self._lock:
            probe = Assignment(
                id="rol_probe",
                user_id=user.id,
                role=role,
                scope=scope,
                tenant=target_tenant,
                project=project,
                role_hash=role_hash,
                created_by=principal.id,
                created_at=self._clock.now(),
            )
            for existing in self._store.active_for_user(user.id):
                if existing.key() == probe.key():
                    return existing, False
            created = probe.evolve(id=self._ids.new_id(IdPrefix.ROLE))
            self._store.add_assignment(created)
        self._emit(
            principal,
            "rbac.assignment_create",
            "assignment",
            created.id,
            tenant=target_tenant,
            role=role,
            user_id=user.id,
            scope=scope.value,
            project=project,
            role_hash=role_hash,
            hash_before=None,
            hash_after=role_hash,
        )
        return created, True

    def bootstrap_assign(
        self, *, user: User, role: str, tenant: str, actor: str = SYSTEM_ACTOR
    ) -> tuple[Assignment, bool]:
        """Apply one configured initial assignment (decision D17), as the system actor.

        This is the one path that skips the grant guard: the operator who writes the
        configuration is at the trust level of the bootstrap administrator. It still fails
        closed: the role must be built in (never ``platform_admin``) and the user a member of
        the tenant. A binding that is already active is left alone, with no audit event."""
        if role == PlatformRole.PLATFORM_ADMIN.value or builtin_grants(role, self._bundle) is None:
            raise DomainValidationError(
                "a bootstrap assignment names a built-in role other than platform_admin",
                code="bootstrap_role_invalid",
                details={"role": role[:64]},
            )
        if not user.in_tenant(tenant):
            raise DomainValidationError(
                "a bootstrap assignment names a tenant the user belongs to",
                code="bootstrap_tenant_unknown",
                details={"user": user.login, "tenant": tenant[:64]},
            )
        grants, role_hash = self._assignable_role(role, AssignmentScope.TENANT, tenant)
        del grants
        with self._lock:
            probe = Assignment(
                id="rol_probe",
                user_id=user.id,
                role=role,
                scope=AssignmentScope.TENANT,
                tenant=tenant,
                role_hash=role_hash,
                created_by=actor,
                created_at=self._clock.now(),
            )
            for existing in self._store.active_for_user(user.id):
                if existing.key() == probe.key():
                    return existing, False
            created = probe.evolve(id=self._ids.new_id(IdPrefix.ROLE))
            self._store.add_assignment(created)
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action="rbac.assignment_create",
                subject_type="assignment",
                subject_id=created.id,
                tenant=tenant,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=AuditOutcome.SUCCESS,
                details={
                    "role": role,
                    "user_id": user.id,
                    "scope": AssignmentScope.TENANT.value,
                    "source": "bootstrap",
                    "role_hash": role_hash,
                    "hash_before": None,
                    "hash_after": role_hash,
                },
            )
        )
        return created, True

    def _visible_assignment(self, principal: Principal, assignment_id: str) -> Assignment:
        found = self._store.get_assignment(assignment_id)
        if found is None or not self._assignment_visible(principal, found):
            raise AssignmentNotFoundError("assignment not found", details={})
        return found

    def _assignment_visible(self, principal: Principal, a: Assignment) -> bool:
        if self.is_platform_admin(principal):
            return True
        return a.tenant == principal.tenant  # platform-scope assignments are not a tenant's

    def get_assignment(self, principal: Principal, assignment_id: str) -> Assignment:
        return self._visible_assignment(principal, assignment_id)

    def list_assignments(
        self, principal: Principal, *, platform: bool = False
    ) -> tuple[Assignment, ...]:
        if platform:
            self._require_platform(principal, "rbac.assignment_list", "-")
        return tuple(
            a
            for a in self._store.assignments()
            if (platform or a.tenant == principal.tenant) and self._assignment_visible(principal, a)
        )

    def revoke(self, principal: Principal, assignment_id: str) -> Assignment:
        with self._lock:
            found = self._visible_assignment(principal, assignment_id)
            if not found.active:
                raise AssignmentNotFoundError("assignment not found", details={})
            if found.scope is AssignmentScope.PLATFORM:
                self._require_platform(principal, "rbac.assignment_revoke", found.role)
            revoked = self._store.revoke_assignment(assignment_id, principal.id, self._clock.now())
            if revoked is None:
                raise AssignmentNotFoundError("assignment not found", details={})
        self._emit(
            principal,
            "rbac.assignment_revoke",
            "assignment",
            assignment_id,
            tenant=found.tenant,
            role=found.role,
            user_id=found.user_id,
            scope=found.scope.value,
            project=found.project,
            role_hash=found.role_hash,
            hash_before=found.role_hash,
            hash_after=None,
        )
        return revoked

    # ------------------------------------------------------------------- effective

    def effective(
        self, principal: Principal, user_id: str, *, tenant: str | None = None
    ) -> EffectiveReport:
        target = tenant or principal.tenant
        if target != principal.tenant:
            self._require_platform(principal, "rbac.effective", user_id)
        user = self._user(principal, user_id, target)
        return self.effective_for(user, target)

    def effective_for(self, user: User, tenant: str) -> EffectiveReport:
        """Per permission, the assignments and roles that grant it (deterministic)."""
        sources: list[tuple[str, str, str | None]] = []
        if user.in_tenant(tenant):
            if user.platform_admin:
                sources.append((PlatformRole.PLATFORM_ADMIN.value, FLAG_SOURCE, None))
            for a in self._source.applicable(user, tenant):
                sources.append((a.role, a.scope.value, a.id))
        by_permission: dict[str, list[EffectiveGrant]] = {}
        unresolved: list[str] = []
        for role, scope, assignment_id in sorted(sources, key=lambda s: (s[1], s[0], s[2] or "")):
            grants = role_grants(role, tenant=tenant, resolver=self._source, bundle=self._bundle)
            if grants is None:
                unresolved.append(role)
                continue
            for permission in sorted(grants.all):
                by_permission.setdefault(permission, []).append(
                    EffectiveGrant(
                        role=role,
                        scope=scope,
                        assignment_id=assignment_id,
                        conditional=permission not in grants.permissions,
                    )
                )
        permissions = tuple(
            EffectivePermission(
                permission=p,
                area=PERMISSION_CATALOG[p].area,
                description=PERMISSION_CATALOG[p].description,
                conditional=all(g.conditional for g in grants),
                grants=tuple(grants),
            )
            for p, grants in sorted(by_permission.items())
        )
        projects = tuple(
            a
            for a in self._source.store.active_for_user(user.id)
            if a.scope is AssignmentScope.PROJECT and a.tenant == tenant
        )
        return EffectiveReport(
            user_id=user.id,
            tenant=tenant,
            permissions=permissions,
            unresolved_roles=tuple(sorted(set(unresolved))),
            project_assignments=projects,
        )


def _error_types(exc: ValidationError) -> list[dict[str, str]]:
    return [
        {"type": str(e["type"]), "loc": ".".join(str(p) for p in e["loc"])} for e in exc.errors()
    ]
