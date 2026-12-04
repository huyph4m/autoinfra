"""Injected randomness for identity: salts and opaque tokens (never ambient randomness)."""

from __future__ import annotations

import hashlib
import secrets
from typing import Protocol, runtime_checkable


@runtime_checkable
class TokenSource(Protocol):
    """Where salts and opaque bearer tokens come from. Production uses the OS CSPRNG."""

    def new_token(self) -> str:
        """A fresh URL-safe token with at least 128 bits of entropy."""
        ...

    def random_bytes(self, count: int) -> bytes: ...


class SecureTokenSource:
    """CSPRNG-backed source (the default). Not deterministic by design."""

    def new_token(self) -> str:
        return secrets.token_urlsafe(32)

    def random_bytes(self, count: int) -> bytes:
        return secrets.token_bytes(count)


def hash_token(token: str) -> str:
    """Storage form of a bearer token: ``sha256:<hex>``.

    Tokens are high-entropy random values, so a plain digest is sufficient (no salt or
    work factor is needed); only this digest is ever stored or logged.
    """
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
