"""Identity records. Passwords and tokens appear only as hashes."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints, field_validator

from cyberrange.domain import DomainModel, Name, UtcDatetime
from cyberrange.identity.passwords import PasswordHash

LOGIN_PATTERN = r"^[a-z0-9][a-z0-9_.@+-]{0,62}$"
_LOGIN_RE = re.compile(LOGIN_PATTERN)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

LoginName = Annotated[str, StringConstraints(pattern=LOGIN_PATTERN)]


def normalise_login(login: str) -> str | None:
    """Lower-cased login, or ``None`` when it cannot be a login at all."""
    value = login.strip().lower()
    return value if _LOGIN_RE.match(value) else None


def _check_email(value: str | None) -> str | None:
    if value is not None and (len(value) > 254 or not _EMAIL_RE.match(value)):
        raise ValueError("invalid e-mail address")
    return value


Email = Annotated[str | None, AfterValidator(_check_email)]


class UserStatus(StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    DISABLED = "disabled"


class User(DomainModel):
    id: Annotated[str, StringConstraints(pattern=r"^usr_[A-Za-z0-9]{1,64}$")]
    login: LoginName
    display_name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    email: Email = None
    tenants: tuple[Name, ...] = Field(min_length=1)
    status: UserStatus
    platform_admin: bool = False
    created_at: UtcDatetime
    last_sign_in_at: UtcDatetime | None = None
    last_activity_at: UtcDatetime | None = None

    @field_validator("tenants")
    @classmethod
    def _sorted_unique(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(values)))

    def in_tenant(self, tenant: str) -> bool:
        return tenant in self.tenants


class Credential(DomainModel):
    """Password hash plus lockout state for one user."""

    user_id: str
    password: PasswordHash
    failed_attempts: int = 0
    locked_until: UtcDatetime | None = None
    changed_at: UtcDatetime


class TokenPurpose(StrEnum):
    INVITATION = "invitation"
    RESET = "reset"


class TokenRecord(DomainModel):
    """A single-use invitation or reset token, by hash only."""

    id: str
    user_id: str
    purpose: TokenPurpose
    token_hash: str
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    consumed_at: UtcDatetime | None = None
    superseded_at: UtcDatetime | None = None

    def usable_at(self, now: datetime) -> bool:
        return self.consumed_at is None and self.superseded_at is None and now < self.expires_at


class Session(DomainModel):
    id: Annotated[str, StringConstraints(pattern=r"^ssn_[A-Za-z0-9]{1,64}$")]
    user_id: str
    token_hash: str
    created_at: UtcDatetime
    absolute_expires_at: UtcDatetime
    last_active_at: UtcDatetime
    revoked_at: UtcDatetime | None = None
