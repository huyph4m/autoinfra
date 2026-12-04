"""Sign-in, sessions and user administration (task T45; users and sessions are task T40).

Public (no identity): ``POST /auth/sign-in``, ``/auth/accept-invitation``,
``/auth/complete-reset``. Self-service (a session): ``POST /auth/sign-out``,
``GET /auth/me``, ``POST /auth/change-password``. Administration (a signed-in principal who
holds the ``user.manage`` catalog permission, task T48): ``/users`` and its sessions.

Sign-in delivers the session one of two ways. ``delivery=cookie`` (the default, for browsers)
sets an ``HttpOnly``, ``Secure``, ``SameSite=Strict`` cookie, keeps the token out of the body
and returns the CSRF token the browser sends in ``X-CSRF-Token`` on every state change.
``delivery=bearer`` (the CLI) returns the token in the body once and sets no cookie.

Administration scope. A call acts on the caller's active tenant. A platform administrator may
pass ``scope=platform`` to act across tenants and is the only one who may grant platform
administration or change tenant membership. A tenant-scoped caller **never sees** a platform
administrator (lists omit them, a direct read is an ordinary 404) and sees only its own tenant
in another user's membership. Roles come from the platform's role source (assignments, T48);
"may administer users" means the caller holds the ``user.manage`` permission (platform
administrators, ``tenant_admin``, or a custom role that includes it). Invitations are gated
the same way, so only an administrator can probe whether a login exists
(``login_unavailable``).

One-time secrets (invitation and reset tokens) appear once in the response to the call that
made them; an ``Idempotency-Key`` replay returns the same user without the token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import (
    GateDep,
    IdempotencyKeyDep,
    PublicDep,
    ServicesDep,
    SessionDep,
    authorizes,
    not_found,
    run_idempotent,
)
from cyberrange.api.identity import SESSION_COOKIE, csrf_token_for, principal_for
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import (
    AuditOutcome,
    DomainValidationError,
    PlatformRole,
    PolicyDeniedError,
)
from cyberrange.identity import Session, User, UserStatus
from cyberrange.policy import NoCustomRoles, RoleResolver
from cyberrange.policy.catalog import USER_MANAGE
from cyberrange.rbac import held_permissions, principal_holds, requires_permission, unheld

router = APIRouter(tags=["identity"])

_USER_ID = re.compile(r"^usr_[A-Za-z0-9]{1,64}$")
_SESSION_ID = re.compile(r"^ssn_[A-Za-z0-9]{1,64}$")


# ----------------------------------------------------------------------------- schemas


class SignInRequest(m.StrictRequest):
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    delivery: Literal["cookie", "bearer"] = Field(
        default="cookie",
        description="cookie: browser session cookie + CSRF token; bearer: token in the body.",
    )


class UserView(m.View):
    id: str
    login: str
    display_name: str
    email: str | None
    tenants: list[str]
    status: str
    platform_admin: bool
    created_at: datetime
    last_sign_in_at: datetime | None
    last_activity_at: datetime | None


class SignedInView(m.View):
    user: UserView
    expires_at: datetime = Field(description="When the session ends however active it is.")
    csrf_token: str | None = Field(description="Cookie delivery: send as X-CSRF-Token.")
    token: str | None = Field(description="Bearer delivery: the session token (shown once).")


class MeView(m.View):
    user: UserView
    session_id: str
    expires_at: datetime
    csrf_token: str | None
    roles_by_tenant: dict[str, list[str]]
    active_tenant: str | None


class ChangePasswordRequest(m.StrictRequest):
    current: str = Field(min_length=1, max_length=1024)
    new: str = Field(min_length=1, max_length=1024)


class TokenRedeemRequest(m.StrictRequest):
    token: str = Field(min_length=1, max_length=512)
    password: str = Field(min_length=1, max_length=1024)


class InviteRequest(m.StrictRequest):
    login: str = Field(min_length=1, max_length=254)
    display_name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    tenants: list[str] | None = Field(
        default=None, description="Default: the caller's tenant. Platform scope: required."
    )
    platform_admin: bool = Field(default=False, description="Platform administrators only.")


class UpdateUserRequest(m.StrictRequest):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    tenants: list[str] | None = Field(default=None, description="Platform scope only.")
    platform_admin: bool | None = Field(default=None, description="Platform scope only.")


class IssuedTokenView(m.View):
    user_id: str
    purpose: str
    expires_at: datetime
    token: str | None = Field(
        description="The single-use token, shown once; absent on an idempotent replay."
    )


class InvitedView(m.View):
    user: UserView
    invitation: IssuedTokenView


class UserList(m.ListView):
    items: list[UserView]


class SessionView(m.View):
    id: str
    user_id: str
    created_at: datetime
    last_active_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None


class SessionList(m.ListView):
    items: list[SessionView]


class RevokedView(m.View):
    revoked: int


# ------------------------------------------------------------------------------ helpers


def _user_view(user: User, *, visible_tenants: set[str] | None = None) -> UserView:
    tenants = [t for t in user.tenants if visible_tenants is None or t in visible_tenants]
    return UserView(
        id=user.id,
        login=user.login,
        display_name=user.display_name,
        email=user.email,
        tenants=tenants,
        status=user.status.value,
        platform_admin=user.platform_admin,
        created_at=user.created_at,
        last_sign_in_at=user.last_sign_in_at,
        last_activity_at=user.last_activity_at,
    )


def _session_view(session: Session) -> SessionView:
    return SessionView(
        id=session.id,
        user_id=session.user_id,
        created_at=session.created_at,
        last_active_at=session.last_active_at,
        absolute_expires_at=session.absolute_expires_at,
        revoked_at=session.revoked_at,
    )


def _set_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max(max_age, 1),
        path="/",
        httponly=True,
        secure=True,
        samesite="strict",
    )


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, secure=True, samesite="strict")


# ----------------------------------------------------------------------------- public


@router.post(
    "/auth/sign-in",
    response_model=SignedInView,
    summary="Sign in with a login and password (the same 401 for every failure)",
)
def sign_in(
    body: SignInRequest, response: Response, services: ServicesDep, _public: PublicDep
) -> SignedInView:
    signed = services.identity.sign_in(body.login, body.password)
    remaining = int((signed.session.absolute_expires_at - services.clock.now()).total_seconds())
    if body.delivery == "cookie":
        _set_cookie(response, signed.token, remaining)
        csrf, token = csrf_token_for(signed.token), None
    else:
        csrf, token = None, signed.token
    return SignedInView(
        user=_user_view(signed.user),
        expires_at=signed.session.absolute_expires_at,
        csrf_token=csrf,
        token=token,
    )


@router.post(
    "/auth/accept-invitation",
    response_model=UserView,
    summary="Accept an invitation: set the password and activate the account",
)
def accept_invitation(
    body: TokenRedeemRequest, services: ServicesDep, _public: PublicDep
) -> UserView:
    return _user_view(services.identity.accept_invitation(body.token, body.password))


@router.post(
    "/auth/complete-reset",
    response_model=UserView,
    summary="Complete a credential reset: set a new password (revokes every session)",
)
def complete_reset(body: TokenRedeemRequest, services: ServicesDep, _public: PublicDep) -> UserView:
    return _user_view(services.identity.complete_reset(body.token, body.password))


# ------------------------------------------------------------------------- self-service


@router.post("/auth/sign-out", status_code=204, summary="End the current session")
def sign_out(session: SessionDep, services: ServicesDep) -> Response:
    services.identity.sign_out(session.token)
    response = Response(status_code=204)
    _clear_cookie(response)
    return response


@router.get("/auth/me", response_model=MeView, summary="The signed-in user and its session")
def me(request: Request, session: SessionDep, services: ServicesDep) -> MeView:
    user = session.user
    roles = {t: sorted(services.role_source.roles_for(user, t)) for t in user.tenants}
    active: str | None = None
    try:
        active = principal_for(user, request, services.role_source).tenant
    except (PolicyDeniedError, DomainValidationError):
        active = None  # no role / several tenants and none named: still a valid session
    return MeView(
        user=_user_view(user),
        session_id=session.session.id,
        expires_at=session.session.absolute_expires_at,
        csrf_token=session.csrf_token if session.via == "cookie" else None,
        roles_by_tenant=roles,
        active_tenant=active,
    )


@router.post(
    "/auth/change-password",
    status_code=204,
    summary="Change the caller's password (counts failures like sign-in; ends every session)",
)
def change_password(
    body: ChangePasswordRequest, session: SessionDep, services: ServicesDep
) -> Response:
    services.identity.change_password(user_id=session.user.id, current=body.current, new=body.new)
    response = Response(status_code=204)
    _clear_cookie(response)
    return response


# ------------------------------------------------------------------- administration


@dataclass(frozen=True)
class AdminScope:
    actor: str
    scope: str | None
    """The tenant the call is confined to; ``None`` is platform scope."""
    platform_admin: bool
    held: frozenset[str] = frozenset()
    """Permissions the caller holds in its tenant (the ceiling for what it may take over)."""


def _resolver(services: Any) -> RoleResolver:
    source = services.role_source
    return source if isinstance(source, RoleResolver) else NoCustomRoles()


def _holds_user_manage(g: Any) -> bool:
    """Whether the caller holds the ``user.manage`` catalog permission (task T48): through a
    platform role, a custom role or ``tenant_admin``."""
    return principal_holds(
        g.principal.roles,
        USER_MANAGE,
        tenant=g.principal.tenant,
        resolver=_resolver(g.s),
        bundle=g.s.policy.bundle,
    )


@authorizes
def user_admin(
    g: GateDep,
    scope: Annotated[
        Literal["tenant", "platform"],
        Query(description="platform: act across tenants (platform administrators only)."),
    ] = "tenant",
) -> AdminScope:
    roles = set(g.principal.roles)
    is_platform = PlatformRole.PLATFORM_ADMIN.value in roles
    holds = _holds_user_manage(g)
    allowed = (is_platform and holds) if scope == "platform" else holds
    if not allowed:
        g.event("identity.user_admin", "user", "-", AuditOutcome.DENIED, details={"scope": scope})
        raise PolicyDeniedError(
            f"user administration needs the {USER_MANAGE} permission"
            if scope == "tenant"
            else "platform scope needs the platform administrator role",
            code="user_admin_required",
        )
    return AdminScope(
        actor=g.principal.id,
        scope=g.principal.tenant if scope == "tenant" else None,
        platform_admin=is_platform,
        held=held_permissions(
            g.principal.roles,
            tenant=g.principal.tenant,
            resolver=_resolver(g.s),
            bundle=g.s.policy.bundle,
        ),
    )


requires_permission(user_admin, USER_MANAGE)
AdminDep = Annotated[AdminScope, Depends(user_admin)]


def _user_id(raw: str) -> str:
    if not _USER_ID.match(raw):
        raise not_found("user", raw)
    return raw


def _above_caller(admin: AdminScope, services: Any, user: User) -> bool:
    """Whether ``user`` holds a permission (in any of its tenants) that the caller does not:
    taking over such an account (credentials, sessions, status) would escalate (invariant 15).
    A user is compared on what its roles grant, platform-administrator flag included."""
    resolver = _resolver(services)
    bundle = services.policy.bundle
    held: set[str] = set()
    for tenant in user.tenants:
        roles = services.role_source.roles_for(user, tenant)
        held |= held_permissions(roles, tenant=tenant, resolver=resolver, bundle=bundle)
    return bool(unheld(held, admin.held))


def _visible(admin: AdminScope, services: ServicesDep, raw: str, *, takeover: bool = False) -> User:
    """The user, or the standard 404 (also for a platform administrator seen by a tenant-only
    caller, so their existence is not revealed). With ``takeover`` (any action that changes
    or takes over the account) a user holding more than the caller is a 403."""
    user_id = _user_id(raw)
    try:
        user = services.identity.get_user(actor=admin.actor, scope=admin.scope, user_id=user_id)
    except Exception as exc:
        if getattr(exc, "code", "") == "not_found":
            raise not_found("user", user_id) from None
        raise
    if user.platform_admin and not admin.platform_admin:
        raise not_found("user", user_id)
    if takeover and user.id != admin.actor and _above_caller(admin, services, user):
        raise PolicyDeniedError(  # no detail: the user is already readable by this caller
            "not permitted: the user holds permissions the caller does not",
            code="user_exceeds_caller",
        )
    return user


def _view_for(admin: AdminScope, user: User) -> UserView:
    only = None if admin.scope is None else {admin.scope}
    return _user_view(user, visible_tenants=only)


_USERS = ListSpec[UserView](
    sorts=attr_sorts("created_at", "login", "display_name", "status", "last_activity_at"),
    default_sort="login",
    search=lambda v: (v.login, v.display_name, v.email),
)
_SESSIONS = ListSpec[SessionView](
    sorts=attr_sorts("created_at", "last_active_at", "absolute_expires_at"),
    default_sort="-created_at",
)


def _redact_token(body: dict[str, Any]) -> dict[str, Any]:
    redacted = dict(body)
    if "invitation" in redacted:
        redacted["invitation"] = {**redacted["invitation"], "token": None}
    if "token" in redacted:
        redacted["token"] = None
    return redacted


@router.post(
    "/users",
    status_code=201,
    response_model=InvitedView,
    summary="Invite a user (the invitation token is shown once)",
)
def invite_user(
    body: InviteRequest,
    request: Request,
    admin: AdminDep,
    services: ServicesDep,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    if admin.scope is not None:
        tenants = tuple(body.tenants) if body.tenants else (admin.scope,)
    elif not body.tenants:
        raise DomainValidationError(
            "tenants are required at platform scope", code="tenants_required"
        )
    else:
        tenants = tuple(body.tenants)

    def work() -> InvitedView:
        user, issued = services.identity.invite(
            actor=admin.actor,
            scope=admin.scope,
            login=body.login,
            display_name=body.display_name,
            email=body.email,
            tenants=tenants,
            platform_admin=body.platform_admin,
        )
        return InvitedView(
            user=_view_for(admin, user),
            invitation=IssuedTokenView(
                user_id=user.id,
                purpose=issued.purpose,
                expires_at=issued.expires_at,
                token=issued.token,
            ),
        )

    return run_idempotent(
        services, g.principal, request, key, body, 201, work, redact=_redact_token
    )


@router.get("/users", response_model=UserList, summary="Users of the caller's tenant (or all)")
def list_users(
    admin: AdminDep,
    services: ServicesDep,
    query: ListQueryDep,
    status: UserStatus | None = None,
    platform_admin: bool | None = None,
) -> UserList:
    users = services.identity.list_users(
        actor=admin.actor,
        scope=admin.scope,
        status=status,
        platform_admin=platform_admin,
        limit=1_000_000,
    )
    views = [_view_for(admin, u) for u in users if admin.platform_admin or not u.platform_admin]
    page = paginate(views, query, _USERS)
    return UserList(items=list(page.items), **page.meta())


@router.get("/users/{user_id}", response_model=UserView)
def get_user(user_id: str, admin: AdminDep, services: ServicesDep) -> UserView:
    return _view_for(admin, _visible(admin, services, user_id))


@router.patch("/users/{user_id}", response_model=UserView, summary="Edit a user")
def update_user(
    user_id: str, body: UpdateUserRequest, admin: AdminDep, services: ServicesDep
) -> UserView:
    user = _visible(admin, services, user_id, takeover=True)
    platform_fields = body.tenants is not None or body.platform_admin is not None
    if platform_fields and (admin.scope is not None or not admin.platform_admin):
        raise PolicyDeniedError(
            "changing tenants or platform administration needs platform scope",
            code="platform_scope_required",
        )
    if body.display_name is not None or body.email is not None:
        user = services.identity.update_user(
            actor=admin.actor,
            scope=admin.scope,
            user_id=user.id,
            display_name=body.display_name,
            email=body.email,
        )
    if body.tenants is not None:
        user = services.identity.set_tenants(
            actor=admin.actor, user_id=user.id, tenants=tuple(body.tenants)
        )
    if body.platform_admin is not None:
        user = services.identity.set_platform_admin(
            actor=admin.actor, user_id=user.id, value=body.platform_admin
        )
    return _view_for(admin, user)


@router.post(
    "/users/{user_id}/disable",
    response_model=UserView,
    summary="Disable a user and end its sessions (the last platform administrator is refused)",
)
def disable_user(user_id: str, admin: AdminDep, services: ServicesDep) -> UserView:
    user = _visible(admin, services, user_id, takeover=True)
    return _view_for(
        admin,
        services.identity.disable_user(actor=admin.actor, scope=admin.scope, user_id=user.id),
    )


@router.post("/users/{user_id}/enable", response_model=UserView, summary="Enable a user")
def enable_user(user_id: str, admin: AdminDep, services: ServicesDep) -> UserView:
    user = _visible(admin, services, user_id, takeover=True)
    return _view_for(
        admin,
        services.identity.enable_user(actor=admin.actor, scope=admin.scope, user_id=user.id),
    )


@router.post(
    "/users/{user_id}/reset-credentials",
    response_model=IssuedTokenView,
    summary="Issue a single-use reset (or fresh invitation) token, shown once",
)
def reset_credentials(
    user_id: str,
    request: Request,
    admin: AdminDep,
    services: ServicesDep,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    user = _visible(admin, services, user_id, takeover=True)

    def work() -> IssuedTokenView:
        issued = services.identity.reset_credentials(
            actor=admin.actor, scope=admin.scope, user_id=user.id
        )
        return IssuedTokenView(
            user_id=user.id,
            purpose=issued.purpose,
            expires_at=issued.expires_at,
            token=issued.token,
        )

    return run_idempotent(
        services, g.principal, request, key, {"user_id": user.id}, 200, work, redact=_redact_token
    )


@router.get(
    "/users/{user_id}/sessions",
    response_model=SessionList,
    summary="A user's sessions (never the tokens)",
)
def list_user_sessions(
    user_id: str, admin: AdminDep, services: ServicesDep, query: ListQueryDep
) -> SessionList:
    user = _visible(admin, services, user_id)
    views = [
        _session_view(s)
        for s in services.identity.list_sessions(
            actor=admin.actor, scope=admin.scope, user_id=user.id
        )
    ]
    page = paginate(views, query, _SESSIONS)
    return SessionList(items=list(page.items), **page.meta())


@router.delete(
    "/users/{user_id}/sessions",
    response_model=RevokedView,
    summary="Revoke every session of a user",
)
def revoke_user_sessions(user_id: str, admin: AdminDep, services: ServicesDep) -> RevokedView:
    user = _visible(admin, services, user_id, takeover=True)
    count = services.identity.revoke_user_sessions(
        actor=admin.actor, scope=admin.scope, user_id=user.id
    )
    return RevokedView(revoked=count)


@router.delete(
    "/users/{user_id}/sessions/{session_id}", status_code=204, summary="Revoke one session"
)
def revoke_session(
    user_id: str, session_id: str, admin: AdminDep, services: ServicesDep
) -> Response:
    user = _visible(admin, services, user_id, takeover=True)
    owned = {
        s.id
        for s in services.identity.list_sessions(
            actor=admin.actor, scope=admin.scope, user_id=user.id
        )
    }
    if not _SESSION_ID.match(session_id) or session_id not in owned:
        raise not_found("session", session_id)
    services.identity.revoke_session(actor=admin.actor, scope=admin.scope, session_id=session_id)
    return Response(status_code=204)
