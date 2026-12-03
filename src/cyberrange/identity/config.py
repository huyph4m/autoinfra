"""Identity configuration (all durations in seconds)."""

from __future__ import annotations

from pydantic import Field

from cyberrange.domain import DomainModel
from cyberrange.identity.passwords import PasswordPolicy, ScryptParams


class IdentityConfig(DomainModel):
    password_policy: PasswordPolicy = Field(default_factory=PasswordPolicy)
    scrypt: ScryptParams = Field(default_factory=ScryptParams)
    max_failed_attempts: int = Field(default=5, ge=1, le=100)
    lockout_seconds: int = Field(default=900, ge=1)
    session_idle_seconds: int = Field(default=1800, ge=1)
    session_absolute_seconds: int = Field(default=43200, ge=1)
    activity_interval_seconds: int = Field(default=60, ge=1)
    """Last-seen writes (user and session) happen at most once per this interval."""
    invitation_ttl_seconds: int = Field(default=7 * 86400, ge=1)
    reset_ttl_seconds: int = Field(default=3600, ge=1)
