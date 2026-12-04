"""Secret stores: resolving a ``secret://`` reference to a value (task T46, decision D11).

A connection holds only a reference. The value lives in an operator-managed store that this
platform can read but never write (a UI that accepts a secret needs an encrypted store and a
dependency, not decided). ``SecretStore.resolve(ref, version)`` returns the value for one
**version** of the secret; a rotation moves a connection to the next version while operations
that started with the previous one finish with it.

Shipped stores
    :class:`EnvSecretStore` - ``CR_SECRET_<REF>_PASSWORD`` (version 1) and
    ``CR_SECRET_<REF>_V<n>_PASSWORD`` (version ``n`` >= 2), the existing
    ``cyberrange.providers.esxi.credentials.env_var_names`` convention.
    :class:`FileSecretStore` - the same names as files in a directory (a mounted secret
    volume); size-limited, never follows a path derived from the reference.
    :class:`InMemorySecretStore` - tests.
    :class:`ChainSecretStore` - the first store that has the value wins.

Every failure is a :class:`SecretUnresolvedError` (code ``secret_unresolved``) that names the
reference and the variable or file *names* tried, never a value.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.connections.errors import SecretUnresolvedError
from cyberrange.domain import SecretRef
from cyberrange.providers.esxi.credentials import env_var_names

MAX_SECRET_BYTES = 64 * 1024


@runtime_checkable
class SecretStore(Protocol):
    def resolve(self, ref: SecretRef, version: int = 1) -> str:
        """The value of ``version`` of ``ref``; raises :class:`SecretUnresolvedError`."""
        ...


def secret_variable(ref: SecretRef, version: int = 1) -> str:
    """The variable (or file) name holding ``version`` of ``ref``."""
    _user, password = env_var_names(ref)
    if version <= 1:
        return password
    return f"{password.removesuffix('_PASSWORD')}_V{version}_PASSWORD"


def _unresolved(ref: SecretRef, version: int, tried: list[str], why: str) -> SecretUnresolvedError:
    return SecretUnresolvedError(
        f"secret reference {ref} (version {version}) could not be resolved: {why}",
        code="secret_unresolved",
        details={"ref": str(ref), "version": version, "tried": sorted(tried), "reason": why},
    )


_SEGMENT = re.compile(r"[a-z0-9]+")
_ENCODED_TENANT = re.compile(r"h(?:[0-9a-f]{2})+")
_VERSION_SEGMENT = re.compile(r"v[0-9]+")
TENANT_NAMESPACE = "tenants"


def tenant_segment(tenant: str) -> str:
    """The one path segment naming ``tenant`` in a ``secret://tenants/<segment>/...`` reference.

    Injective: a tenant ID made only of ``[a-z0-9]`` (and not shaped like an encoding) is its
    own segment; any other tenant ID is ``h`` plus the hex of its UTF-8 bytes. Plain segments
    never start ``h`` + even-length hex, so the two forms cannot meet, and ``acme``,
    ``acme-x`` and ``acme_x`` get three unrelated segments."""
    if _SEGMENT.fullmatch(tenant) and not _ENCODED_TENANT.fullmatch(tenant):
        return tenant
    return "h" + tenant.encode("utf-8").hex()


def reference_segments(ref: SecretRef) -> tuple[str, ...] | None:
    """The path segments of an *accepted* connection reference, or ``None``.

    Accepted means every segment is non-empty ``[a-z0-9]+`` (so ``.``, ``..``, empty
    segments, hyphens, underscores and dots are all refused). With that charset the store
    key (:func:`secret_variable`: upper-cased, separators collapsed to ``_``) has exactly one
    separator kind and maps back to one path, so no two accepted references share a key.

    A *final* segment of the form ``v<n>`` is refused as well: the store key of version ``n``
    of ``.../name`` is ``..._NAME_V<n>_PASSWORD``, which is also the key of version 1 of
    ``.../name/v<n>``, so such a reference could alias another credential version."""
    segments = tuple(str(ref).removeprefix("secret://").split("/"))
    if all(_SEGMENT.fullmatch(seg) for seg in segments) and not _VERSION_SEGMENT.fullmatch(
        segments[-1]
    ):
        return segments
    return None


def unresolved_reference(
    ref: SecretRef, version: int = 1, reason: str = "variable is not set"
) -> SecretUnresolvedError:
    """The error a reference nobody provisioned gives (also used for foreign references, so
    the two cannot be told apart)."""
    return _unresolved(ref, version, [secret_variable(ref, version)], reason)


class EnvSecretStore:
    """Values from environment variables (read at call time)."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ

    def resolve(self, ref: SecretRef, version: int = 1) -> str:
        env = os.environ if self._environ is None else self._environ
        name = secret_variable(ref, version)
        value = env.get(name, "")
        if not value:
            raise _unresolved(ref, version, [name], "variable is not set")
        return value


class FileSecretStore:
    """Values from files named like the variables, under ``root`` (a mounted secret volume)."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root)

    def resolve(self, ref: SecretRef, version: int = 1) -> str:
        name = secret_variable(ref, version)  # [A-Z0-9_] only: cannot escape ``root``
        path = self._root / name
        try:
            if not path.is_file():
                raise _unresolved(ref, version, [name], "file does not exist")
            if path.stat().st_size > MAX_SECRET_BYTES:
                raise _unresolved(ref, version, [name], "file is too large")
            value = path.read_text(encoding="utf-8").rstrip("\r\n")
        except SecretUnresolvedError:
            raise
        except (OSError, UnicodeDecodeError):
            raise _unresolved(ref, version, [name], "file is not readable") from None
        if not value:
            raise _unresolved(ref, version, [name], "file is empty")
        return value


class InMemorySecretStore:
    """Test store: ``{(ref, version): value}``."""

    def __init__(self, values: Mapping[tuple[str, int], str] | None = None) -> None:
        self._values = dict(values or {})

    def put(self, ref: str, value: str, version: int = 1) -> None:
        self._values[(ref, version)] = value

    def resolve(self, ref: SecretRef, version: int = 1) -> str:
        value = self._values.get((str(ref), version), "")
        if not value:
            raise _unresolved(ref, version, [secret_variable(ref, version)], "no such secret")
        return value


class ChainSecretStore:
    """The first store that resolves the reference wins; if none does, the error names every
    place tried."""

    def __init__(self, *stores: SecretStore) -> None:
        if not stores:
            raise ValueError("a secret store chain needs at least one store")
        self._stores = stores

    def resolve(self, ref: SecretRef, version: int = 1) -> str:
        tried: list[str] = []
        for store in self._stores:
            try:
                return store.resolve(ref, version)
            except SecretUnresolvedError as exc:
                tried.extend(str(t) for t in exc.details.get("tried", ()))
        raise _unresolved(ref, version, sorted(set(tried)), "no configured store has it")
