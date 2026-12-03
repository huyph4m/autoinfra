"""Strict YAML/JSON loading and pydantic error translation.

Loaders are fail-closed: YAML uses the safe loader (no object construction), rejects
anchors and aliases (they expand exponentially) before anything is constructed, and both
YAML and JSON reject documents over a byte limit before parsing and duplicate mapping keys
instead of silently keeping the last one.
"""

from __future__ import annotations

import json
from collections.abc import Hashable
from typing import Any

import pydantic
import yaml

from cyberrange.domain.common.errors import DomainValidationError

DEFAULT_MAX_DOCUMENT_BYTES = 1024 * 1024
"""Default size limit (1 MiB) for a YAML or JSON document, checked before parsing."""


def check_document_size(text: str | bytes, max_bytes: int) -> None:
    """Reject ``text`` if its UTF-8 size exceeds ``max_bytes``; never echoes content."""
    if max_bytes < 0:
        raise ValueError("max_bytes must be non-negative")
    size = len(text)
    if isinstance(text, str) and size <= max_bytes:
        size = len(text.encode("utf-8"))  # chars never exceed bytes, so only re-measure here
    if size > max_bytes:
        raise DomainValidationError(
            f"document exceeds the {max_bytes}-byte limit",
            code="document_too_large",
            details={"max_bytes": max_bytes},
        )


def _reject_anchors_and_aliases(text: str) -> None:
    """Scan parser events (no construction) and refuse any anchor or alias."""
    for event in yaml.parse(text, Loader=_StrictSafeLoader):
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            line = event.start_mark.line + 1 if event.start_mark else None
            raise DomainValidationError(
                "YAML anchors and aliases are not allowed",
                code="yaml_alias_forbidden",
                details={"line": line},
            )


class _StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys."""


def _construct_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, Hashable):
            raise DomainValidationError("unhashable YAML mapping key", code="yaml_invalid_key")
        if key in result:
            raise DomainValidationError(
                f"duplicate YAML key {key!r} at line {key_node.start_mark.line + 1}",
                code="yaml_duplicate_key",
                details={"key": str(key), "line": key_node.start_mark.line + 1},
            )
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,  # type: ignore[arg-type]
)


def load_yaml(text: str, *, max_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES) -> Any:
    """Parse YAML safely (``text`` must be ``str``; bytes are rejected).

    Oversized documents, anchors/aliases, duplicate keys and syntax errors raise
    ``DomainValidationError``; size and aliases are checked before construction.
    """
    if not isinstance(text, str):
        raise DomainValidationError("YAML input must be text", code="yaml_invalid_input")
    check_document_size(text, max_bytes)
    try:
        _reject_anchors_and_aliases(text)
        return yaml.load(text, Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        raise DomainValidationError(f"invalid YAML: {exc}", code="yaml_syntax") from exc
    except RecursionError as exc:
        raise DomainValidationError(
            "YAML document is nested too deeply", code="document_too_deep"
        ) from exc


def dump_yaml(data: Any) -> str:
    """Dump plain data (dicts/lists/scalars) as block-style YAML, preserving key order."""
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DomainValidationError(
                f"duplicate JSON key {key!r}", code="json_duplicate_key", details={"key": key}
            )
        result[key] = value
    return result


def load_json(text: str | bytes, *, max_bytes: int = DEFAULT_MAX_DOCUMENT_BYTES) -> Any:
    """Parse JSON; oversized documents, duplicate keys, NaN/Infinity and syntax errors
    are rejected (size before parsing)."""
    check_document_size(text, max_bytes)

    def _no_constants(name: str) -> Any:
        raise DomainValidationError(f"non-finite JSON number {name}", code="json_non_finite")

    try:
        return json.loads(
            text, object_pairs_hook=_reject_duplicate_pairs, parse_constant=_no_constants
        )
    except RecursionError as exc:
        raise DomainValidationError(
            "JSON document is nested too deeply", code="document_too_deep"
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DomainValidationError(f"invalid JSON: {exc}", code="json_syntax") from exc
    except ValueError as exc:  # e.g. an integer literal over the interpreter's digit limit
        raise DomainValidationError("invalid JSON value", code="document_invalid") from exc


def validation_error_from_pydantic(
    exc: pydantic.ValidationError, *, model: str | None = None
) -> DomainValidationError:
    """Translate a pydantic ``ValidationError`` into a ``DomainValidationError``.

    ``details["errors"]`` lists ``{"loc", "type", "msg"}`` per problem. Input values are
    deliberately not copied (they could contain secrets).
    """
    errors = [
        {
            "loc": ".".join(str(part) for part in err.get("loc", ())),
            "type": err.get("type", "value_error"),
            "msg": err.get("msg", ""),
        }
        for err in exc.errors(include_input=False, include_url=False)
    ]
    name = model or exc.title
    summary = "; ".join(f"{e['loc'] or '<root>'}: {e['msg']}" for e in errors)
    return DomainValidationError(
        f"invalid {name}: {summary}",
        code="validation_error",
        details={"model": name, "errors": errors},
    )
