"""Strict YAML/JSON loading and pydantic error translation.

Loaders are fail-closed: YAML uses the safe loader (no object construction), and both
YAML and JSON reject duplicate mapping keys instead of silently keeping the last one.
"""

from __future__ import annotations

import json
from collections.abc import Hashable
from typing import Any

import pydantic
import yaml

from cyberrange.domain.common.errors import DomainValidationError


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


def load_yaml(text: str) -> Any:
    """Parse YAML safely; duplicate keys and syntax errors raise ``DomainValidationError``."""
    try:
        return yaml.load(text, Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        raise DomainValidationError(f"invalid YAML: {exc}", code="yaml_syntax") from exc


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


def load_json(text: str | bytes) -> Any:
    """Parse JSON; duplicate keys, NaN/Infinity and syntax errors are rejected."""

    def _no_constants(name: str) -> Any:
        raise DomainValidationError(f"non-finite JSON number {name}", code="json_non_finite")

    try:
        return json.loads(
            text, object_pairs_hook=_reject_duplicate_pairs, parse_constant=_no_constants
        )
    except json.JSONDecodeError as exc:
        raise DomainValidationError(f"invalid JSON: {exc}", code="json_syntax") from exc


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
