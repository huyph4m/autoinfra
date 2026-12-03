"""Structured node settings: nested objects and lists within depth and size limits (T39).

``Node.config`` accepts scalars, secret references, lists and nested maps. Every depth is
subject to the same screens as the flat configuration of revision 1 (``check_no_secrets``:
credential-named keys need a ``secret://`` reference, command/script-named keys are
refused, key-material values and over-long strings are refused) plus the structural limits
below, which are checked on the raw input *before* validation so a hostile document cannot
cost recursion or memory.

Structured errors (``DomainValidationError`` code ``validation_error``, with the pydantic
error ``type`` in ``details["errors"]``):

* ``settings_too_deep`` - nesting deeper than :data:`MAX_SETTINGS_DEPTH`;
* ``invalid_settings_key`` - a map key (at any depth) that is not a ``Name``; reports the
  path of the containing map, not the key;
* ``settings_too_large`` - more than :data:`MAX_SETTINGS_ENTRIES` entries (map entries plus
  list items, at every depth) or more than :data:`MAX_SETTINGS_BYTES` of canonical JSON.

Only the limit and a path/count are reported, never a value.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field
from pydantic_core import PydanticCustomError

from cyberrange.domain.common import (
    ConfigScalar,
    FrozenMap,
    Name,
    SecretRef,
    check_no_secrets,
)
from cyberrange.domain.common.model import NAME_PATTERN

_NAME_RE = re.compile(NAME_PATTERN)

MAX_SETTINGS_DEPTH = 6
"""Maximum nesting of maps/lists. The top-level map is depth 1."""
MAX_SETTINGS_ENTRIES = 1000
"""Maximum total map entries plus list items, at every depth."""
MAX_SETTINGS_BYTES = 64 * 1024
"""Maximum size of the settings as compact JSON (UTF-8 bytes)."""

type NodeSetting = Annotated[
    ConfigScalar | SecretRef | tuple[NodeSetting, ...] | FrozenMap[Name, NodeSetting],
    Field(union_mode="left_to_right"),
]
"""A node setting value: scalar, secret reference, list, or nested map (keys are ``Name``).
Left-to-right, so ``{"ref": "secret://..."}`` is always a :class:`SecretRef`."""


def _children(value: Any) -> list[Any]:
    if isinstance(value, Mapping):
        return list(value.values())
    if isinstance(value, list | tuple):
        return list(value)
    return []


def check_settings_limits(data: Any) -> Any:
    """Pydantic before-validator enforcing the depth and size limits, iteratively."""
    if not isinstance(data, Mapping):
        return data  # type errors are reported by the field's own validation
    entries = 0
    stack: list[tuple[Any, int, str]] = [(data, 1, "")]
    while stack:
        value, depth, path = stack.pop()
        if isinstance(value, Mapping | list | tuple):
            if depth > MAX_SETTINGS_DEPTH:
                raise PydanticCustomError(
                    "settings_too_deep",
                    "settings nest deeper than {limit} levels",
                    {"limit": MAX_SETTINGS_DEPTH},
                )
            if isinstance(value, Mapping):
                for key in sorted(value, key=str):
                    if not isinstance(key, str) or not _NAME_RE.match(key):
                        raise PydanticCustomError(
                            "invalid_settings_key",
                            "settings keys must match {pattern} (at {path})",
                            {"pattern": NAME_PATTERN, "path": path or "<root>"},
                        )
            children = _children(value)
            entries += len(children)
            if entries > MAX_SETTINGS_ENTRIES:
                raise PydanticCustomError(
                    "settings_too_large",
                    "settings hold more than {limit} entries",
                    {"limit": MAX_SETTINGS_ENTRIES},
                )
            if isinstance(value, Mapping):
                stack.extend((v, depth + 1, f"{path}.{k}" if path else k) for k, v in value.items())
            else:
                stack.extend((c, depth + 1, f"{path}[{i}]") for i, c in enumerate(children))
    try:
        size = len(json.dumps(data, default=_size_of_other, separators=(",", ":")).encode())
    except (TypeError, ValueError):
        return data  # not JSON-measurable; field validation rejects it with its own error
    if size > MAX_SETTINGS_BYTES:
        raise PydanticCustomError(
            "settings_too_large",
            "settings are larger than {limit} bytes",
            {"limit": MAX_SETTINGS_BYTES},
        )
    return data


def _size_of_other(value: Any) -> Any:
    if isinstance(value, SecretRef):
        return {"ref": value.ref}
    raise TypeError(type(value).__name__)


NodeSettings = Annotated[
    FrozenMap[Name, NodeSetting],
    BeforeValidator(check_settings_limits),
    AfterValidator(check_no_secrets),
]
"""Field type for ``Node.config``: nested, deeply immutable, limited and screened."""
