"""Identity provider protocol and the local (password) provider."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol, runtime_checkable

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    IdFactory,
    UnauthenticatedError,
)
from cyberrange.identity.config import IdentityConfig
from cyberrange.identity.models import (
    Credential,
    User,
    UserStatus,
    normalise_login,
)
from cyberrange.identity.passwords import PasswordHash, hash_password, verify_password
from cyberrange.identity.stores import UserStore
from cyberrange.identity.tokens import TokenSource

INVALID_CREDENTIALS_MESSAGE = "invalid login or password"


def invalid_credentials() -> UnauthenticatedError:
    """The one response for every sign-in failure (unknown, wrong, locked, disabled)."""
    return UnauthenticatedError(INVALID_CREDENTIALS_MESSAGE, code="invalid_credentials")


@runtime_checkable
class IdentityProvider(Protocol):
    """Turns presented proof into a platform user. SSO providers (T65) implement this."""

    name: str

    def authenticate(self, presented: Mapping[str, str]) -> User:
        """Return the user or raise ``UnauthenticatedError``; never reveal why."""
        ...


class LocalIdentityProvider:
    """Built-in accounts: scrypt passwords, Clock-driven lockout, uniform failures."""

    name = "local"

    def __init__(
        self,
        *,
        users: UserStore,
        config: IdentityConfig,
        clock: Clock,
        ids: IdFactory,
        tokens: TokenSource,
        audit: AuditSink,
    ) -> None:
        self._users = users
        self._cfg = config
        self._clock = clock
        self._ids = ids
        self._tokens = tokens
        self._audit = audit
        self._lock = threading.RLock()
        # Used so unknown / unusable accounts cost the same work as a real verification.
        self._dummy: PasswordHash = hash_password("unused-placeholder", config.scrypt, tokens)

    def set_password(self, user: User, password: str) -> None:
        """Store a new password hash (policy checked) and clear any lockout."""
        self._cfg.password_policy.check(password, login=user.login)
        stored = hash_password(password, self._cfg.scrypt, self._tokens)
        with self._lock:
            self._users.set_credential(
                Credential(user_id=user.id, password=stored, changed_at=self._clock.now())
            )

    def has_password(self, user_id: str) -> bool:
        return self._users.get_credential(user_id) is not None

    def clear_lockout(self, user_id: str) -> None:
        with self._lock:
            cred = self._users.get_credential(user_id)
            if cred is not None and (cred.failed_attempts or cred.locked_until):
                self._users.set_credential(cred.evolve(failed_attempts=0, locked_until=None))

    def verify_current(self, user: User, password: str) -> bool:
        cred = self._users.get_credential(user.id)
        return (
            verify_password(password, cred.password if cred else self._dummy) and cred is not None
        )

    def authenticate(self, presented: Mapping[str, str]) -> User:
        login_raw = presented.get("login", "")
        password = presented.get("password", "")
        login = normalise_login(login_raw) if isinstance(login_raw, str) else None
        if not isinstance(password, str):
            password = ""
        too_long = len(password) > self._cfg.password_policy.max_length
        user = self._users.find_by_login(login) if login else None
        cred = self._users.get_credential(user.id) if user else None
        # Always do exactly one scrypt verification, whatever the account state.
        matched = verify_password(
            password[: self._cfg.password_policy.max_length], cred.password if cred else self._dummy
        )
        now = self._clock.now()
        with self._lock:
            cred = self._users.get_credential(user.id) if user else None
            if user is None or cred is None:
                self._fail(user, login_raw, "invalid_credentials")
                raise invalid_credentials()
            locked = cred.locked_until is not None and cred.locked_until > now
            if locked:
                self._fail(user, login_raw, "locked")
                raise invalid_credentials()
            failures = cred.failed_attempts if cred.locked_until is None else 0
            if not matched or too_long or user.status is not UserStatus.ACTIVE:
                reason = "disabled" if user.status is not UserStatus.ACTIVE else "bad_password"
                if user.status is UserStatus.ACTIVE:
                    failures += 1
                    if failures >= self._cfg.max_failed_attempts:
                        until = now + timedelta(seconds=self._cfg.lockout_seconds)
                        self._users.set_credential(
                            cred.evolve(failed_attempts=failures, locked_until=until)
                        )
                        self._event(
                            user,
                            "identity.account_lock",
                            AuditOutcome.SUCCESS,
                            {"failed_attempts": failures},
                        )
                    else:
                        self._users.set_credential(
                            cred.evolve(failed_attempts=failures, locked_until=None)
                        )
                self._fail(user, login_raw, reason)
                raise invalid_credentials()
            if cred.failed_attempts or cred.locked_until:
                self._users.set_credential(cred.evolve(failed_attempts=0, locked_until=None))
            return user

    def _fail(self, user: User | None, login_raw: str, reason: str) -> None:
        subject = (
            user.id
            if user
            else "unknown_" + hashlib.sha256(login_raw.encode("utf-8", "replace")).hexdigest()[:16]
        )
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor="anonymous",
                action="identity.sign_in",
                subject_type="user",
                subject_id=subject,
                tenant=user.tenants[0] if user else None,
                correlation_id=self._ids.new_id("cor"),
                outcome=AuditOutcome.FAILURE,
                details={"reason": reason},
            )
        )

    def _event(self, user: User, action: str, outcome: AuditOutcome, details: dict) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=user.id,
                action=action,
                subject_type="user",
                subject_id=user.id,
                tenant=user.tenants[0],
                correlation_id=self._ids.new_id("cor"),
                outcome=outcome,
                details=details,
            )
        )
