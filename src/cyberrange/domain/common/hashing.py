"""Canonical JSON and content hashing.

``canonical_json`` renders a value as compact JSON with sorted keys so that semantically
equal inputs produce identical bytes regardless of key order. ``canonical_hash`` is the
SHA-256 of that text, formatted ``sha256:<64 hex>``.

Supported values: ``None``, ``bool``, ``int``, finite ``float``, ``str``, enums (by value),
timezone-aware ``datetime`` (normalised to UTC, microsecond precision), ``date``,
``timedelta`` (seconds), ``Decimal``/``UUID``/``ipaddress`` objects (by ``str``),
mappings with string keys, lists/tuples (order kept), sets/frozensets (sorted), and
pydantic models. Anything else is rejected rather than guessed at.

Pydantic models are rendered field by field (by field name, not alias). A model class may
declare ``hash_exclude: ClassVar[frozenset[str]]`` naming fields that are not part
of its content (e.g. canvas layout hints, a signature over the content).
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any

from pydantic import BaseModel, StringConstraints

from cyberrange.domain.common.clock import ensure_utc
from cyberrange.domain.common.errors import DomainValidationError

HASH_ALGORITHM = "sha256"
CONTENT_HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"
_CONTENT_HASH_RE = re.compile(CONTENT_HASH_PATTERN)

ContentHash = Annotated[str, StringConstraints(pattern=CONTENT_HASH_PATTERN)]
"""A ``sha256:<hex>`` digest string."""

_IP_TYPES = (
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
)


def _unsupported(value: object, path: str) -> DomainValidationError:
    return DomainValidationError(
        f"value of type {type(value).__name__} at {path or '<root>'} has no canonical form",
        code="not_canonicalizable",
        details={"path": path, "type": type(value).__name__},
    )


def _normalize(value: Any, path: str, exclude: frozenset[str]) -> Any:
    # Order matters: bool before int, Enum before str (StrEnum is a str).
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return _normalize(value.value, path, frozenset())
    if isinstance(value, int | str):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _unsupported(value, path)
        return value
    if isinstance(value, datetime):
        return ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (Decimal, uuid.UUID, *_IP_TYPES)):
        return str(value)
    if isinstance(value, BaseModel):
        model_exclude = getattr(type(value), "hash_exclude", frozenset()) | exclude
        return {
            name: _normalize(getattr(value, name), f"{path}.{name}" if path else name, frozenset())
            for name in sorted(type(value).model_fields)
            if name not in model_exclude
        }
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            k = key.value if isinstance(key, Enum) else key
            if not isinstance(k, str):
                raise DomainValidationError(
                    f"mapping key {key!r} at {path or '<root>'} is not a string",
                    code="not_canonicalizable",
                    details={"path": path},
                )
            if k in exclude:
                continue
            out[k] = _normalize(item, f"{path}.{k}" if path else k, frozenset())
        return out
    if isinstance(value, list | tuple):
        return [_normalize(v, f"{path}[{i}]", frozenset()) for i, v in enumerate(value)]
    if isinstance(value, set | frozenset):
        items = [_normalize(v, f"{path}[]", frozenset()) for v in value]
        return sorted(items, key=_dumps)
    raise _unsupported(value, path)


def _dumps(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def canonical_json(obj: Any, *, exclude: Iterable[str] = ()) -> str:
    """Compact, key-sorted JSON for ``obj``.

    ``exclude`` drops top-level keys/fields (in addition to a model's
    ``hash_exclude``).
    """
    return _dumps(_normalize(obj, "", frozenset(exclude)))


def hash_bytes(data: bytes) -> str:
    """``sha256:<hex>`` of raw bytes (e.g. artifact content)."""
    return f"{HASH_ALGORITHM}:{hashlib.sha256(data).hexdigest()}"


def canonical_hash(obj: Any, *, exclude: Iterable[str] = ()) -> str:
    """``sha256:<hex>`` of :func:`canonical_json` of ``obj``."""
    return hash_bytes(canonical_json(obj, exclude=exclude).encode("utf-8"))


def is_content_hash(value: str) -> bool:
    """True if ``value`` is a well-formed ``sha256:<hex>`` string."""
    return bool(_CONTENT_HASH_RE.match(value))


def derive_key(namespace: str, *parts: Any) -> str:
    """A deterministic key (e.g. an idempotency key) from a namespace and parts.

    ``derive_key("plan-step", plan_hash, "create-segment", "seg-a")`` always returns the
    same ``<namespace>:<32 hex>`` string for the same inputs.
    """
    if not re.match(r"^[a-z][a-z0-9_.-]*$", namespace):
        raise DomainValidationError(
            f"invalid key namespace {namespace!r}", code="invalid_key_namespace"
        )
    digest = hashlib.sha256(canonical_json([namespace, *parts]).encode("utf-8")).hexdigest()
    return f"{namespace}:{digest[:32]}"
