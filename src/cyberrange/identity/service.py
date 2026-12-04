"""Identity service: sessions, user administration, invitations/resets, bootstrap.

Scope: administration methods take ``actor`` (a user ID, or ``"system"`` only inside
bootstrap) and ``scope`` (a tenant name, or ``None`` for platform-wide). Platform-wide
scope and every escalation (granting or removing platform-administrator status, changing
tenant membership) require the actor to be an active platform administrator; a tenant scope
requires the actor to be an active member of that tenant or a platform administrator.
A tenant-scoped caller can never act on a platform administrator or on a user who also
belongs to another tenant (that needs a platform administrator). Events for platform-level
changes (tenant membership, platform-admin status) carry ``tenant=None``. ``invite``
reports ``login_unavailable`` when a login exists anywhere, so a caller allowed to invite can
probe login names (sign-in itself reveals nothing); T45 should gate invitations on a
tenant-admin permission. Users outside the scope are indistinguishable from users that do
not exist. T45 adds the route-level permission checks on top of these invariants.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    NotFoundError,
    PolicyDeniedError,
    SecretRef,
    UnauthenticatedError,
)
from cyberrange.identity.config import IdentityConfig
from cyberrange.identity.models import (
    Session,
    TokenPurpose,
    TokenRecord,
    User,
    UserStatus,
    normalise_login,
)
from cyberrange.identity.provider import (
    IdentityProvider,
    LocalIdentityProvider,
    invalid_credentials,
)
from cyberrange.identity.stores import SessionStore, UserStore
from cyberrange.identity.tokens import SecureTokenSource, TokenSource, hash_token

SecretResolver = Callable[[SecretRef], str]


@dataclass(frozen=True)
class IssuedToken:
    """A bearer token shown exactly once to the caller; only its hash is stored."""

    token: str = field(repr=False)
    user_id: str
    purpose: str
    expires_at: datetime


@dataclass(frozen=True)
class SignedIn:
    user: User
    session: Session
    token: str = field(repr=False)


@dataclass(frozen=True)
class AuthenticatedSession:
    user: User
    session: Session


@dataclass(frozen=True)
class BootstrapResult:
    created: bool
    user: User | None


def _invalid_token() -> UnauthenticatedError:
    return UnauthenticatedError("invalid or expired token", code="invalid_token")


def _invalid_session() -> UnauthenticatedError:
    return UnauthenticatedError("authentication required", code="invalid_session")


class IdentityService:
    def __init__(
        self,
        *,
        users: UserStore,
        sessions: SessionStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        config: IdentityConfig | None = None,
        tokens: TokenSource | None = None,
        provider: IdentityProvider | None = None,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._cfg = config or IdentityConfig()
        self._tokens = tokens or SecureTokenSource()
        self._local = LocalIdentityProvider(
            users=users, config=self._cfg, clock=clock, ids=ids, tokens=self._tokens, audit=audit
        )
        self._provider: IdentityProvider = provider or self._local
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ sessions

    def sign_in(self, login: str, password: str) -> SignedIn:
        user = self._provider.authenticate({"login": login, "password": password})
        return self.start_session(user)

    def start_session(self, user: User) -> SignedIn:
        """Open a session for a user an identity provider has authenticated."""
        now = self._clock.now()
        token = self._tokens.new_token()
        session = Session(
            id=self._ids.new_id("ssn"),
            user_id=user.id,
            token_hash=hash_token(token),
            created_at=now,
            absolute_expires_at=now + timedelta(seconds=self._cfg.session_absolute_seconds),
            last_active_at=now,
        )
        self._sessions.add_session(session)
        user = user.evolve(last_sign_in_at=now, last_activity_at=now)
        with self._lock:
            current = self._users.get_user(user.id)
            self._users.update_user(current.evolve(last_sign_in_at=now, last_activity_at=now))
        self._emit(user.id, "identity.sign_in", "session", session.id, user.tenants[0])
        return SignedIn(user=user, session=session, token=token)

    def validate_session(self, token: str) -> AuthenticatedSession:
        session = self._sessions.find_by_hash(hash_token(token)) if token else None
        now = self._clock.now()
        if session is None or session.revoked_at is not None:
            raise _invalid_session()
        idle = timedelta(seconds=self._cfg.session_idle_seconds)
        interval = timedelta(seconds=self._cfg.activity_interval_seconds)
        # last_active_at lags real use by < one interval (throttled writes), so the idle
        # limit is widened by one interval: a session never expires before ``idle`` of true
        # inactivity, and always by ``idle + interval``.
        if now >= session.absolute_expires_at or now - session.last_active_at >= idle + interval:
            raise _invalid_session()
        try:
            user = self._users.get_user(session.user_id)
        except NotFoundError:
            raise _invalid_session() from None
        if user.status is not UserStatus.ACTIVE:
            raise _invalid_session()
        if now - session.last_active_at >= interval:
            # Targeted write: a concurrent revoke is never undone.
            self._sessions.touch(session.id, now)
            session = session.evolve(last_active_at=now)
        if user.last_activity_at is None or now - user.last_activity_at >= interval:
            with self._lock:
                user = self._users.get_user(user.id).evolve(last_activity_at=now)
                self._users.update_user(user)
        return AuthenticatedSession(user=user, session=session)

    def sign_out(self, token: str) -> None:
        session = self._sessions.find_by_hash(hash_token(token)) if token else None
        if session is None:
            return
        if self._sessions.revoke(session.id, self._clock.now()):
            self._emit(session.user_id, "identity.session_revoke", "session", session.id, None)

    def revoke_session(self, *, actor: str, scope: str | None, session_id: str) -> None:
        self._authorize(actor, scope)
        try:
            session = self._sessions.get_session(session_id)
        except NotFoundError:
            raise NotFoundError("session not found") from None
        self._controlled_user(actor, scope, session.user_id)  # hides/guards outside the scope
        if self._sessions.revoke(session_id, self._clock.now()):
            self._emit(actor, "identity.session_revoke", "session", session_id, scope)

    def revoke_user_sessions(self, *, actor: str, scope: str | None, user_id: str) -> int:
        self._authorize(actor, scope)
        user = self._controlled_user(actor, scope, user_id)
        return self._revoke_all(actor, user, scope)

    def list_sessions(self, *, actor: str, scope: str | None, user_id: str) -> tuple[Session, ...]:
        self._authorize(actor, scope)
        self._controlled_user(actor, scope, user_id)
        return self._sessions.list_for_user(user_id)

    # ------------------------------------------------------------- administration

    def invite(
        self,
        *,
        actor: str,
        scope: str | None,
        login: str,
        display_name: str,
        email: str | None,
        tenants: tuple[str, ...],
        platform_admin: bool = False,
    ) -> tuple[User, IssuedToken]:
        self._authorize(actor, scope)
        normal = normalise_login(login)
        if normal is None:
            raise DomainValidationError("invalid login name", code="invalid_login")
        if scope is not None and set(tenants) != {scope}:
            raise PolicyDeniedError(
                "a tenant-scoped caller can only invite into its own tenant",
                code="tenant_scope_violation",
            )
        if platform_admin:
            self._require_platform_admin(actor)
        with self._lock:
            user = User.parse(
                {
                    "id": self._ids.new_id("usr"),
                    "login": normal,
                    "display_name": display_name,
                    "email": email,
                    "tenants": list(tenants),
                    "status": UserStatus.INVITED,
                    "platform_admin": platform_admin,
                    "created_at": self._clock.now(),
                }
            )
            self._users.add_user(user)
            issued = self._issue(user, TokenPurpose.INVITATION)
        self._emit(
            actor,
            "identity.user_invite",
            "user",
            user.id,
            scope or user.tenants[0],
            {"platform_admin": platform_admin},
        )
        return user, issued

    def get_user(self, *, actor: str, scope: str | None, user_id: str) -> User:
        self._authorize(actor, scope)
        return self._scoped_user(scope, user_id)

    def update_user(
        self,
        *,
        actor: str,
        scope: str | None,
        user_id: str,
        display_name: str | None = None,
        email: str | None = None,
    ) -> User:
        self._authorize(actor, scope)
        with self._lock:
            user = self._controlled_user(actor, scope, user_id)
            changes: dict[str, str | None] = {}
            if display_name is not None:
                changes["display_name"] = display_name
            if email is not None:
                changes["email"] = email
            updated = user.evolve(**changes)
            self._users.update_user(updated)
        self._emit(
            actor,
            "identity.user_update",
            "user",
            user_id,
            scope or user.tenants[0],
            {"fields": sorted(changes)},
        )
        return updated

    def set_tenants(self, *, actor: str, user_id: str, tenants: tuple[str, ...]) -> User:
        """Change tenant membership (platform administrators only; audited at platform scope)."""
        self._require_platform_admin(actor)
        with self._lock:
            user = self._users.get_user(user_id)
            updated = user.evolve(tenants=tenants)
            self._users.update_user(updated)
        self._emit(
            actor,
            "identity.user_update",
            "user",
            user_id,
            None,
            {"fields": ["tenants"]},
        )
        return updated

    def set_platform_admin(self, *, actor: str, user_id: str, value: bool) -> User:
        self._require_platform_admin(actor)
        with self._lock:
            user = self._users.get_user(user_id)
            if user.platform_admin and not value:
                self._refuse_last_admin(user)
            updated = user.evolve(platform_admin=value)
            self._users.update_user(updated)
        self._emit(
            actor,
            "identity.user_update",
            "user",
            user_id,
            None,
            {"fields": ["platform_admin"], "platform_admin": value},
        )
        return updated

    def disable_user(self, *, actor: str, scope: str | None, user_id: str) -> User:
        self._authorize(actor, scope)
        with self._lock:
            user = self._controlled_user(actor, scope, user_id)
            if user.status is UserStatus.DISABLED:
                return user
            self._refuse_last_admin(user)
            updated = user.evolve(status=UserStatus.DISABLED)
            self._users.update_user(updated)
            revoked = self._revoke_all(actor, user, scope)
        self._emit(
            actor,
            "identity.user_disable",
            "user",
            user_id,
            scope or user.tenants[0],
            {"sessions_revoked": revoked},
        )
        return updated

    def enable_user(self, *, actor: str, scope: str | None, user_id: str) -> User:
        self._authorize(actor, scope)
        with self._lock:
            user = self._controlled_user(actor, scope, user_id)
            if user.status is not UserStatus.DISABLED:
                return user
            status = UserStatus.ACTIVE if self._local.has_password(user.id) else UserStatus.INVITED
            updated = user.evolve(status=status)
            self._users.update_user(updated)
            self._local.clear_lockout(user.id)
        self._emit(actor, "identity.user_enable", "user", user_id, scope or user.tenants[0])
        return updated

    def reset_credentials(self, *, actor: str, scope: str | None, user_id: str) -> IssuedToken:
        """Issue a reset token (or a fresh invitation for a user who never accepted one)."""
        self._authorize(actor, scope)
        with self._lock:
            user = self._controlled_user(actor, scope, user_id)
            if user.status is UserStatus.DISABLED:
                raise ConflictError("user is disabled", code="user_disabled")
            purpose = (
                TokenPurpose.INVITATION if user.status is UserStatus.INVITED else TokenPurpose.RESET
            )
            issued = self._issue(user, purpose)
        self._emit(
            actor,
            "identity.credentials_reset",
            "user",
            user_id,
            scope or user.tenants[0],
            {"purpose": purpose.value},
        )
        return issued

    def list_users(
        self,
        *,
        actor: str,
        scope: str | None,
        search: str | None = None,
        status: UserStatus | None = None,
        platform_admin: bool | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[User, ...]:
        self._authorize(actor, scope)
        needle = search.strip().lower() if search else None
        out = []
        for user in self._users.list_users():
            if scope is not None and not user.in_tenant(scope):
                continue
            if status is not None and user.status is not status:
                continue
            if platform_admin is not None and user.platform_admin is not platform_admin:
                continue
            if needle and not any(
                needle in (v or "").lower() for v in (user.login, user.display_name, user.email)
            ):
                continue
            out.append(user)
        return tuple(out[offset : offset + limit])

    def active_users(
        self, *, actor: str, scope: str | None, within_seconds: int
    ) -> tuple[User, ...]:
        """Users with activity in the last ``within_seconds`` (tenant-scoped)."""
        self._authorize(actor, scope)
        cutoff = self._clock.now() - timedelta(seconds=within_seconds)
        return tuple(
            u
            for u in self._users.list_users()
            if u.last_activity_at is not None
            and u.last_activity_at >= cutoff
            and (scope is None or u.in_tenant(scope))
        )

    # ------------------------------------------------------- tokens and passwords

    def accept_invitation(self, token: str, password: str) -> User:
        return self._redeem(token, password, TokenPurpose.INVITATION)

    def complete_reset(self, token: str, password: str) -> User:
        return self._redeem(token, password, TokenPurpose.RESET)

    def change_password(self, *, user_id: str, current: str, new: str) -> None:
        with self._lock:
            user = self._users.get_user(user_id)
            if user.status is not UserStatus.ACTIVE:
                raise invalid_credentials()
            # Same failure counting and lockout as sign-in, so a stolen session token is
            # not an unthrottled password-guessing oracle.
            self._local.authenticate({"login": user.login, "password": current})
            self._local.set_password(user, new)
            self._revoke_all(user.id, user, None)
        self._emit(user.id, "identity.password_change", "user", user.id, user.tenants[0])

    def _redeem(self, token: str, password: str, purpose: TokenPurpose) -> User:
        record = self._users.find_token(hash_token(token)) if token else None
        now = self._clock.now()
        if record is None or record.purpose is not purpose or not record.usable_at(now):
            raise _invalid_token()
        with self._lock:
            user = self._users.get_user(record.user_id)
            want = UserStatus.INVITED if purpose is TokenPurpose.INVITATION else UserStatus.ACTIVE
            if user.status is not want:
                raise _invalid_token()
            # Policy first so a typo does not burn the single-use token.
            self._cfg.password_policy.check(password, login=user.login)
            if not self._users.consume_token(record.id, now):
                raise _invalid_token()
            self._local.set_password(user, password)
            user = user.evolve(status=UserStatus.ACTIVE)
            self._users.update_user(user)
            self._revoke_all(user.id, user, None)
        action = (
            "identity.invitation_accept"
            if purpose is TokenPurpose.INVITATION
            else "identity.reset_complete"
        )
        self._emit(user.id, action, "user", user.id, user.tenants[0])
        return user

    # ------------------------------------------------------------------ bootstrap

    def bootstrap_platform_admin(
        self,
        *,
        login: str,
        display_name: str,
        tenant: str,
        password_ref: str,
        resolver: SecretResolver,
        email: str | None = None,
    ) -> BootstrapResult:
        """Create the first platform administrator once; later starts change nothing."""
        ref = SecretRef.parse({"ref": password_ref})
        with self._lock:
            if any(u.platform_admin for u in self._users.list_users()):
                return BootstrapResult(created=False, user=None)
            normal = normalise_login(login)
            if normal is None:
                raise DomainValidationError("invalid login name", code="invalid_login")
            password = resolver(ref)
            self._cfg.password_policy.check(password, login=normal)
            user = User.parse(
                {
                    "id": self._ids.new_id("usr"),
                    "login": normal,
                    "display_name": display_name,
                    "email": email,
                    "tenants": [tenant],
                    "status": UserStatus.ACTIVE,
                    "platform_admin": True,
                    "created_at": self._clock.now(),
                }
            )
            self._users.add_user(user)
            self._local.set_password(user, password)
        self._emit(
            "system", "identity.bootstrap", "user", user.id, tenant, {"password_source": ref.ref}
        )
        return BootstrapResult(created=True, user=user)

    # ------------------------------------------------------------------- helpers

    def _issue(self, user: User, purpose: TokenPurpose) -> IssuedToken:
        now = self._clock.now()
        ttl = (
            self._cfg.invitation_ttl_seconds
            if purpose is TokenPurpose.INVITATION
            else self._cfg.reset_ttl_seconds
        )
        token = self._tokens.new_token()
        record = TokenRecord(
            id=self._ids.new_id("inv"),
            user_id=user.id,
            purpose=purpose,
            token_hash=hash_token(token),
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl),
        )
        self._users.add_token(record, now)
        return IssuedToken(
            token=token, user_id=user.id, purpose=purpose.value, expires_at=record.expires_at
        )

    def _revoke_all(self, actor: str, user: User, scope: str | None) -> int:
        count = self._sessions.revoke_user(user.id, self._clock.now())
        if count:
            self._emit(
                actor,
                "identity.session_revoke",
                "user",
                user.id,
                scope or user.tenants[0],
                {"sessions_revoked": count},
            )
        return count

    def _refuse_last_admin(self, user: User) -> None:
        if user.platform_admin and user.status is UserStatus.ACTIVE:
            others = [
                u
                for u in self._users.list_users()
                if u.id != user.id and u.platform_admin and u.status is UserStatus.ACTIVE
            ]
            if not others:
                raise ConflictError(
                    "the last active platform administrator cannot be removed",
                    code="last_platform_admin",
                )

    def _require_platform_admin(self, actor: str) -> User:
        try:
            user = self._users.get_user(actor)
        except NotFoundError:
            raise PolicyDeniedError(
                "platform administrator required", code="admin_required"
            ) from None
        if user.status is not UserStatus.ACTIVE or not user.platform_admin:
            raise PolicyDeniedError("platform administrator required", code="admin_required")
        return user

    def _authorize(self, actor: str, scope: str | None) -> None:
        if scope is None:
            self._require_platform_admin(actor)
            return
        try:
            user = self._users.get_user(actor)
        except NotFoundError:
            raise PolicyDeniedError("not permitted", code="scope_denied") from None
        if user.status is not UserStatus.ACTIVE or not (
            user.platform_admin or user.in_tenant(scope)
        ):
            raise PolicyDeniedError("not permitted", code="scope_denied")

    def _controlled_user(self, actor: str, scope: str | None, user_id: str) -> User:
        """Scoped lookup for operations that act on the user; refuses takeover.

        A tenant-scoped caller may not act on a platform administrator, nor on a user who
        also belongs to a tenant outside the scope; those need a platform administrator.
        """
        user = self._scoped_user(scope, user_id)
        if scope is not None and (user.platform_admin or set(user.tenants) != {scope}):
            self._require_platform_admin(actor)
        return user

    def _scoped_user(self, scope: str | None, user_id: str) -> User:
        try:
            user = self._users.get_user(user_id)
        except NotFoundError:
            raise NotFoundError("user not found") from None
        if scope is not None and not user.in_tenant(scope):
            raise NotFoundError("user not found")
        return user

    def _emit(
        self,
        actor: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        details: dict | None = None,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type=subject_type,
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=self._ids.new_id("cor"),
                outcome=AuditOutcome.SUCCESS,
                details=details,
            )
        )
