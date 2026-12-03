"""Role and permission management (task T48; decision D10).

``/rbac`` - the read-only permission catalog grouped by area, built-in roles (read-only),
custom roles (named, versioned permission sets, stored; the policy engine's ``RoleResolver``),
assignments of a user to a role at platform, tenant or project scope, and the
effective-permission query that names, per permission, the assignment and role granting it.

Who may do what is the catalog's own vocabulary: ``role.view`` reads, ``role.manage`` changes
custom roles, ``role.assign`` assigns and revokes (``tenant_admin`` and platform
administrators hold them; so does a custom role that includes them). Beyond holding the
permission, **nobody grants what they do not hold** (``grant_exceeds_caller``), approver-grade
permissions cannot be placed in a custom role, and ``platform_admin`` is held through the
user's administrator flag, never an assignment (``platform_admin_by_flag``).

Scope. A call acts in the caller's tenant; ``scope=platform`` (platform administrators only)
acts across tenants, and ``tenant`` then names the tenant (a platform-wide role has none).
Another tenant's roles, assignments and users are the same 404 as ones that do not exist.
Changes take effect on the next request: roles are recomputed from the store every time.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    SessionDep,
    authorizes,
    not_found,
    run_idempotent,
)
from cyberrange.api.errors import ServiceUnavailableError
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import (
    BUILTIN_ROLES,
    ROLE_REF_MAX_LENGTH,
    ROLE_REF_PATTERN,
    AuditOutcome,
    DomainValidationError,
    PlatformRole,
    PolicyDeniedError,
    Principal,
)
from cyberrange.policy import PERMISSION_CATALOG
from cyberrange.policy.catalog import ROLE_ASSIGN, ROLE_MANAGE, ROLE_VIEW
from cyberrange.rbac import (
    Assignment,
    AssignmentScope,
    EffectiveReport,
    RbacRoleSource,
    RbacService,
    RoleRecord,
    requires_permission,
    role_content_hash,
)

router = APIRouter(prefix="/rbac", tags=["rbac"])

_ROLE = re.compile(ROLE_REF_PATTERN)
_ASSIGNMENT = re.compile(r"^rol_[A-Za-z0-9]{1,64}$")
_BUILD_LOCK = threading.Lock()


# ----------------------------------------------------------------------------- schemas


class Envelope(m.View):
    """The list envelope (same fields and meaning as :class:`~cyberrange.api.schemas.ListView`;
    declared here so these lists are checked by this task's suite)."""

    count: int
    total: int
    limit: int
    offset: int
    next_offset: int | None


class PermissionView(m.View):
    id: str
    area: str
    description: str
    restricted: bool = Field(description="Approver-grade: built-in roles only.")


class AreaView(m.View):
    area: str
    permissions: list[PermissionView]


class CatalogView(m.View):
    areas: list[AreaView]
    count: int


class RoleView(m.View):
    id: str
    kind: Literal["builtin_platform", "builtin_range", "custom"]
    tenant: str | None = Field(
        description="Custom roles: the owning tenant, null if platform-wide."
    )
    version: int | None = Field(description="Custom roles only.")
    description: str
    permissions: list[str] = Field(description="Catalog permissions the role holds.")
    conditional_permissions: list[str] = Field(
        description="Held only with reservation membership inside the reservation window."
    )
    content_hash: str
    editable: bool
    created_by: str | None
    created_at: datetime | None


class RoleList(Envelope):
    items: list[RoleView]


class RoleVersionList(Envelope):
    items: list[RoleView]


class CreateRoleRequest(m.StrictRequest):
    id: str = Field(max_length=ROLE_REF_MAX_LENGTH)
    description: str = Field(default="", max_length=2000)
    permissions: list[str] = Field(min_length=1, max_length=200)


class UpdateRoleRequest(m.StrictRequest):
    description: str | None = Field(default=None, max_length=2000)
    permissions: list[str] | None = Field(default=None, min_length=1, max_length=200)
    expected_version: int | None = Field(
        default=None, ge=1, description="409 version_conflict unless this is the current version."
    )


class AssignmentView(m.View):
    id: str
    user_id: str
    role: str
    scope: str
    tenant: str | None
    project: str | None
    active: bool
    role_hash: str
    created_by: str
    created_at: datetime
    revoked_at: datetime | None
    revoked_by: str | None


class AssignmentList(Envelope):
    items: list[AssignmentView]


class AssignRequest(m.StrictRequest):
    user_id: str = Field(min_length=1, max_length=70)
    role: str = Field(max_length=ROLE_REF_MAX_LENGTH)
    scope: AssignmentScope = AssignmentScope.TENANT
    tenant: str | None = Field(default=None, max_length=63, description="Default: caller's.")
    project: str | None = Field(default=None, max_length=63, description="Project scope only.")


class GrantView(m.View):
    role: str
    scope: str = Field(description="platform, tenant, or platform_admin_flag.")
    assignment_id: str | None
    conditional: bool


class EffectivePermissionView(m.View):
    permission: str
    area: str
    description: str
    conditional: bool
    grants: list[GrantView]


class EffectiveView(m.View):
    user_id: str
    tenant: str
    permissions: list[EffectivePermissionView]
    unresolved_roles: list[str]
    project_assignments: list[AssignmentView]


# ------------------------------------------------------------------------------ helpers


def _service(request: Request) -> RbacService:
    state = request.app.state
    service = getattr(state, "rbac", None)
    if service is None:
        with _BUILD_LOCK:
            service = getattr(state, "rbac", None)
            if service is None:
                services = state.services
                source = services.role_source
                if not isinstance(source, RbacRoleSource):
                    raise ServiceUnavailableError(
                        "role management needs the assignment-backed role source",
                        code="rbac_not_configured",
                    )
                service = RbacService(
                    source=source,
                    identity=services.identity,
                    bundle=services.policy.bundle,
                    clock=services.clock,
                    ids=services.ids,
                    audit=services.audit,
                )
                state.rbac = service
    assert isinstance(service, RbacService)
    return service


@dataclass(frozen=True)
class Ctx:
    svc: RbacService
    g: Gate
    platform: bool
    tenant: str | None

    @property
    def principal(self) -> Principal:
        return self.g.principal


def requires(permission: str) -> Callable[..., Ctx]:
    """A dependency that authenticates, then needs a catalog permission (audited refusal)."""

    @authorizes
    def dependency(
        request: Request,
        g: GateDep,
        scope: Annotated[
            Literal["tenant", "platform"],
            Query(description="platform: act across tenants (platform administrators only)."),
        ] = "tenant",
        tenant: Annotated[
            str | None,
            Query(max_length=63, description="Platform scope only: the tenant acted on."),
        ] = None,
    ) -> Ctx:
        svc = _service(request)
        if not svc.holds(g.principal, permission):
            g.event(
                "rbac.permission_denied",
                "role",
                "-",
                AuditOutcome.DENIED,
                details={"permission": permission},
            )
            raise PolicyDeniedError(
                f"the {permission} permission is required",
                code="permission_required",
                details={"permission": permission},
            )
        if scope == "tenant" and tenant is not None:
            raise DomainValidationError(
                "tenant can only be named at platform scope", code="tenant_requires_platform_scope"
            )
        return Ctx(svc, g, scope == "platform", tenant)

    return requires_permission(dependency, permission)


_VIEW = requires(ROLE_VIEW)
_MANAGE = requires(ROLE_MANAGE)
_ASSIGN = requires(ROLE_ASSIGN)
ViewCtx = Annotated[Ctx, Depends(_VIEW)]
ManageCtx = Annotated[Ctx, Depends(_MANAGE)]
AssignCtx = Annotated[Ctx, Depends(_ASSIGN)]


def _role_id(raw: str) -> str:
    if len(raw) > ROLE_REF_MAX_LENGTH or not _ROLE.match(raw):
        raise not_found("role", raw)
    return raw


def _custom_view(record: RoleRecord) -> RoleView:
    return RoleView(
        id=record.id,
        kind="custom",
        tenant=record.tenant,
        version=record.version,
        description=record.description,
        permissions=list(record.permissions),
        conditional_permissions=[],
        content_hash=record.content_hash,
        editable=True,
        created_by=record.created_by,
        created_at=record.created_at,
    )


def _builtin_view(svc: RbacService, role: str) -> RoleView:
    grants = svc.builtin(role)
    kind: Literal["builtin_platform", "builtin_range"] = (
        "builtin_platform" if role in set(PlatformRole) else "builtin_range"
    )
    return RoleView(
        id=role,
        kind=kind,
        tenant=None,
        version=None,
        description="",
        permissions=sorted(grants.permissions),
        conditional_permissions=sorted(grants.conditional),
        content_hash=role_content_hash(role, None, tuple(sorted(grants.all))),
        editable=False,
        created_by=None,
        created_at=None,
    )


def _assignment_view(a: Assignment) -> AssignmentView:
    return AssignmentView(
        id=a.id,
        user_id=a.user_id,
        role=a.role,
        scope=a.scope.value,
        tenant=a.tenant,
        project=a.project,
        active=a.active,
        role_hash=a.role_hash,
        created_by=a.created_by,
        created_at=a.created_at,
        revoked_at=a.revoked_at,
        revoked_by=a.revoked_by,
    )


def _effective_view(report: EffectiveReport) -> EffectiveView:
    return EffectiveView(
        user_id=report.user_id,
        tenant=report.tenant,
        permissions=[
            EffectivePermissionView(
                permission=p.permission,
                area=p.area,
                description=p.description,
                conditional=p.conditional,
                grants=[
                    GrantView(
                        role=g.role,
                        scope=g.scope,
                        assignment_id=g.assignment_id,
                        conditional=g.conditional,
                    )
                    for g in p.grants
                ],
            )
            for p in report.permissions
        ],
        unresolved_roles=list(report.unresolved_roles),
        project_assignments=[_assignment_view(a) for a in report.project_assignments],
    )


_ROLES = ListSpec[RoleView](
    sorts=attr_sorts("id", "kind", "version", "created_at"),
    default_sort="id",
    search=lambda v: (v.id, v.description),
)
_VERSIONS = ListSpec[RoleView](
    sorts=attr_sorts("version", "created_at"),
    default_sort="-version",
    search=lambda v: (v.description, v.created_by),
)
_ASSIGNMENTS = ListSpec[AssignmentView](
    sorts=attr_sorts("created_at", "role", "user_id", "scope"),
    default_sort="-created_at",
    search=lambda v: (v.role, v.user_id, v.project),
)


# --------------------------------------------------------------------------- catalog


@router.get(
    "/permissions",
    response_model=CatalogView,
    summary="The permission catalog, grouped by area (read-only)",
)
def permissions(ctx: ViewCtx) -> CatalogView:
    areas = [
        AreaView(
            area=area,
            permissions=[
                PermissionView(
                    id=s.id, area=s.area, description=s.description, restricted=s.restricted
                )
                for s in specs
            ],
        )
        for area, specs in ctx.svc.catalog().items()
    ]
    return CatalogView(areas=areas, count=len(PERMISSION_CATALOG))


# ----------------------------------------------------------------------------- roles


@router.get(
    "/roles",
    response_model=RoleList,
    summary="Built-in roles (read-only) and the custom roles visible to the caller",
)
def list_roles(
    ctx: ViewCtx,
    query: ListQueryDep,
    kind: Literal["builtin_platform", "builtin_range", "custom"] | None = None,
) -> RoleList:
    views = [_builtin_view(ctx.svc, r) for r in ctx.svc.builtin_role_ids()]
    views += [
        _custom_view(r)
        for r in ctx.svc.list_roles(ctx.principal, platform=ctx.platform, tenant=ctx.tenant)
    ]
    if kind is not None:
        views = [v for v in views if v.kind == kind]
    page = paginate(views, query, _ROLES)
    return RoleList(items=list(page.items), **page.meta())


@router.post(
    "/roles",
    status_code=201,
    response_model=RoleView,
    summary="Create a custom role from permissions the caller holds",
)
def create_role(body: CreateRoleRequest, request: Request, ctx: ManageCtx, key: IdempotencyKeyDep):
    def work() -> RoleView:
        record = ctx.svc.create_role(
            ctx.principal,
            role=body.id,
            description=body.description,
            permissions=body.permissions,
            platform=ctx.platform,
            tenant=ctx.tenant,
        )
        return _custom_view(record)

    return run_idempotent(
        ctx.g.s,
        ctx.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/rbac/roles/{b['id']}",
    )


def _get_role(ctx: Ctx, role_id: str) -> RoleView:
    role = _role_id(role_id)
    if role in BUILTIN_ROLES:
        return _builtin_view(ctx.svc, role)
    return _custom_view(
        ctx.svc.get_role(ctx.principal, role, platform=ctx.platform, tenant=ctx.tenant)
    )


@router.get("/roles/{role_id}", response_model=RoleView, summary="One role")
def get_role(role_id: str, ctx: ViewCtx) -> RoleView:
    return _get_role(ctx, role_id)


@router.put(
    "/roles/{role_id}",
    response_model=RoleView,
    summary="Change a custom role (a new version; built-in roles are 409)",
)
def update_role(role_id: str, body: UpdateRoleRequest, ctx: ManageCtx) -> RoleView:
    role = _role_id(role_id)
    return _custom_view(
        ctx.svc.update_role(
            ctx.principal,
            role=role,
            description=body.description,
            permissions=body.permissions,
            expected_version=body.expected_version,
            platform=ctx.platform,
            tenant=ctx.tenant,
        )
    )


@router.delete(
    "/roles/{role_id}",
    status_code=204,
    summary="Delete a custom role (only while unassigned; built-in roles are 409)",
)
def delete_role(role_id: str, ctx: ManageCtx):
    ctx.svc.delete_role(
        ctx.principal, role=_role_id(role_id), platform=ctx.platform, tenant=ctx.tenant
    )
    return Response(status_code=204)


@router.get(
    "/roles/{role_id}/versions",
    response_model=RoleVersionList,
    summary="The versions of a custom role, newest first",
)
def role_versions(role_id: str, ctx: ViewCtx, query: ListQueryDep) -> RoleVersionList:
    role = _role_id(role_id)
    if role in BUILTIN_ROLES:
        raise not_found("role", role)  # built-in roles have no versions
    views = [
        _custom_view(r)
        for r in ctx.svc.role_versions(
            ctx.principal, role, platform=ctx.platform, tenant=ctx.tenant
        )
    ]
    page = paginate(views, query, _VERSIONS)
    return RoleVersionList(items=list(page.items), **page.meta())


# ------------------------------------------------------------------------ assignments


@router.get(
    "/assignments",
    response_model=AssignmentList,
    summary="Assignments of the caller's tenant (all tenants at platform scope)",
)
def list_assignments(
    ctx: ViewCtx,
    query: ListQueryDep,
    user_id: str | None = None,
    role: str | None = None,
    assignment_scope: Annotated[AssignmentScope | None, Query(alias="kind")] = None,
    status: Literal["active", "revoked", "all"] = "active",
) -> AssignmentList:
    views = [
        _assignment_view(a)
        for a in ctx.svc.list_assignments(ctx.principal, platform=ctx.platform)
        if (user_id is None or a.user_id == user_id)
        and (role is None or a.role == role)
        and (assignment_scope is None or a.scope is assignment_scope)
        and (status == "all" or (status == "active") == a.active)
    ]
    page = paginate(views, query, _ASSIGNMENTS)
    return AssignmentList(items=list(page.items), **page.meta())


@router.post(
    "/assignments",
    status_code=201,
    response_model=AssignmentView,
    summary="Assign a role to a user (a repeated binding returns the existing assignment)",
)
def create_assignment(
    body: AssignRequest, request: Request, ctx: AssignCtx, key: IdempotencyKeyDep
):
    def work() -> AssignmentView:
        created, _new = ctx.svc.assign(
            ctx.principal,
            user_id=body.user_id,
            role=body.role,
            scope=body.scope,
            tenant=body.tenant,
            project=body.project,
        )
        return _assignment_view(created)

    return run_idempotent(
        ctx.g.s,
        ctx.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/rbac/assignments/{b['id']}",
    )


def _assignment_id(raw: str) -> str:
    if not _ASSIGNMENT.match(raw):
        raise not_found("assignment", raw)
    return raw


@router.get("/assignments/{assignment_id}", response_model=AssignmentView, summary="One assignment")
def get_assignment(assignment_id: str, ctx: ViewCtx) -> AssignmentView:
    return _assignment_view(ctx.svc.get_assignment(ctx.principal, _assignment_id(assignment_id)))


@router.delete(
    "/assignments/{assignment_id}",
    status_code=204,
    summary="Revoke an assignment (effective on the next request)",
)
def revoke_assignment(assignment_id: str, ctx: AssignCtx):
    ctx.svc.revoke(ctx.principal, _assignment_id(assignment_id))
    return Response(status_code=204)


# ------------------------------------------------------------------------- effective


@router.get(
    "/users/{user_id}/effective-permissions",
    response_model=EffectiveView,
    summary="Per permission, the assignments and roles that grant it to a user",
)
def user_effective(user_id: str, ctx: ViewCtx) -> EffectiveView:
    return _effective_view(ctx.svc.effective(ctx.principal, user_id, tenant=ctx.tenant))


@router.get(
    "/me/effective-permissions",
    response_model=EffectiveView,
    summary="The same for the caller (any signed-in user, in the active tenant)",
)
def my_effective(request: Request, g: GateDep, session: SessionDep) -> EffectiveView:
    svc = _service(request)
    return _effective_view(svc.effective_for(session.user, g.principal.tenant))
