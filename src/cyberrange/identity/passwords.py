"""Password policy and scrypt hashing (stdlib only).

Parameters are stored with every credential so they can be raised later without
invalidating existing hashes. Defaults follow the OWASP minimum for scrypt
(N=2**15 would be preferable on fast hardware; N=2**14, r=8, p=1 is the documented floor):
N=16384, r=8, p=1, 32-byte key, 16-byte per-user salt. Comparison is constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import unicodedata
from typing import Annotated

from pydantic import Field, StringConstraints

from cyberrange.domain import DomainModel, DomainValidationError
from cyberrange.identity.tokens import TokenSource

_HEX = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]+$")]


class ScryptParams(DomainModel):
    n: int = Field(default=2**14, ge=2**4, le=2**20)
    r: int = Field(default=8, ge=1, le=32)
    p: int = Field(default=1, ge=1, le=16)
    key_length: int = Field(default=32, ge=16, le=128)
    salt_length: int = Field(default=16, ge=16, le=64)

    @property
    def maxmem(self) -> int:
        return 128 * self.n * self.r * (self.p + 2) + 1024 * 1024


class PasswordHash(DomainModel):
    """A derived key and everything needed to verify against it. Never the password."""

    algorithm: str = "scrypt"
    n: int
    r: int
    p: int
    salt: _HEX
    digest: _HEX


class PasswordPolicy(DomainModel):
    min_length: int = Field(default=12, ge=8, le=128)
    max_length: int = Field(default=256, ge=16, le=1024)
    min_character_classes: int = Field(default=3, ge=1, le=4)

    def violations(self, password: str, *, login: str | None = None) -> tuple[str, ...]:
        """Stable codes for every rule broken. Never echoes the password."""
        found: list[str] = []
        if len(password) < self.min_length:
            found.append("too_short")
        if len(password) > self.max_length:
            found.append("too_long")
        classes = sum(
            (
                any(c.islower() for c in password),
                any(c.isupper() for c in password),
                any(c.isdigit() for c in password),
                any(not c.isalnum() for c in password),
            )
        )
        if classes < self.min_character_classes:
            found.append("too_few_character_classes")
        if login and len(login) >= 3 and login.lower() in password.lower():
            found.append("contains_login")
        return tuple(found)

    def check(self, password: str, *, login: str | None = None) -> None:
        problems = self.violations(password, login=login)
        if problems:
            raise DomainValidationError(
                "password does not meet the policy",
                code="password_policy",
                details={"violations": list(problems)},
            )


def _normalise(password: str) -> bytes:
    return unicodedata.normalize("NFKC", password).encode("utf-8")


def _derive(password: str, salt: bytes, n: int, r: int, p: int, key_length: int) -> bytes:
    maxmem = 128 * n * r * (p + 2) + 1024 * 1024
    return hashlib.scrypt(
        _normalise(password), salt=salt, n=n, r=r, p=p, dklen=key_length, maxmem=maxmem
    )


def hash_password(password: str, params: ScryptParams, source: TokenSource) -> PasswordHash:
    salt = source.random_bytes(params.salt_length)
    digest = _derive(password, salt, params.n, params.r, params.p, params.key_length)
    return PasswordHash(n=params.n, r=params.r, p=params.p, salt=salt.hex(), digest=digest.hex())


def verify_password(password: str, stored: PasswordHash) -> bool:
    expected = bytes.fromhex(stored.digest)
    actual = _derive(
        password, bytes.fromhex(stored.salt), stored.n, stored.r, stored.p, len(expected)
    )
    return hmac.compare_digest(actual, expected)
