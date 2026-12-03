"""Checking a node against the node definition it pins (T44; decision D7, invariants 10, 11).

A node may pin a definition by ID, version and digest (``Node.definition``). This module
resolves the pin through a :class:`~cyberrange.domain.DefinitionLookup` and judges the node
against the resolved definition. Everything is pure and side-effect free, and it is shared
by the topology validator (which turns the findings into diagnostics) and by the compiler
(which refuses to compile on any of them before it reserves anything), so the two can never
disagree.

Findings (:class:`DefinitionIssue`), each naming the node and the field or port it applies
to - the designer marks them on the canvas and in the node details panel:

* ``definition_unknown`` - nothing is registered under that ID and version, the caller may
  not see it, or no definition registry is configured (fail closed);
* ``definition_unapproved`` - draft or in review (only approved definitions run);
* ``definition_deprecated`` - a deprecated version is refused for new work;
* ``definition_digest_mismatch`` - the registered content differs from the pinned digest;
* ``definition_kind_mismatch`` - the node's type is not the definition's kind;
* ``definition_parameter_invalid`` - ``Node.config`` is outside the definition's parameter
  schema (a missing required value, a wrong type, a value outside the bounds, an unknown
  property where the schema forbids them, ...);
* ``definition_port_undeclared`` - the node has a port the definition does not declare;
* ``definition_port_type_mismatch`` - a declared port with a different type.

Nothing is ever substituted: a pin that does not resolve to an approved, digest-matching
definition produces findings and no definition.

Parameter schemas are evaluated by :func:`check_against_schema`, a small evaluator for the
documented subset (``cyberrange.domain.definition``). Messages state the violated constraint
and the path, never the offending value (values may be sensitive). Schema ``pattern`` values
are author supplied regular expressions, and Python's ``re`` backtracks, so patterns are only
evaluated when :func:`pattern_is_safe` accepts them (an allow-listed subset: at most
:data:`MAX_QUANTIFIERS` quantifiers of every kind, each on a single atom; no quantified
groups, backreferences or look-around) and the value is at most :data:`MAX_PATTERN_INPUT`
characters; anything else is refused rather than risked.
"""

from __future__ import annotations

import ipaddress
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from cyberrange.domain import (
    DefinitionLookup,
    DefinitionResolution,
    DefinitionResolutionStatus,
    Node,
    NodeDefinition,
    SecretRef,
    canonical_hash,
)

DefinitionSource = DefinitionLookup | Callable[..., DefinitionLookup]
"""A lookup, or a factory that builds the lookup for one tenant (tenant-scoped reads,
invariant 16). The factory is called as ``factory(tenant=<tenant>)``, so
``DefinitionRegistry.lookup`` is one."""

MAX_QUANTIFIERS = 3
MAX_REPEAT = 1000
MAX_PATTERN_INPUT = 256
MAX_ISSUES = 100

_STATUS_CODE = {
    DefinitionResolutionStatus.UNKNOWN: "definition_unknown",
    DefinitionResolutionStatus.UNAPPROVED: "definition_unapproved",
    DefinitionResolutionStatus.DEPRECATED: "definition_deprecated",
    DefinitionResolutionStatus.DIGEST_MISMATCH: "definition_digest_mismatch",
}

DEFINITION_CODES: dict[str, str] = {
    "definition_unknown": "the pinned node definition is not registered (or not visible)",
    "definition_unapproved": "the pinned node definition version is a draft or in review",
    "definition_deprecated": "the pinned node definition version is deprecated",
    "definition_digest_mismatch": "the pinned digest does not match the registered definition",
    "definition_kind_mismatch": "the node's type is not the kind of its definition",
    "definition_parameter_invalid": "a parameter value is outside the definition's schema",
    "definition_port_undeclared": "the node has a port its definition does not declare",
    "definition_port_type_mismatch": "a node port's type differs from the declared port",
}
"""Every code this module can report: ``code -> summary``."""


@dataclass(frozen=True)
class DefinitionIssue:
    """One finding. ``field`` is a path inside the node (``definition``, ``type``,
    ``config.hostname``); ``port`` is set for port findings."""

    code: str
    node: str
    message: str
    field: str | None = None
    port: str | None = None


@dataclass(frozen=True)
class NodeCheck:
    """The outcome of checking one node: the findings and, when the pin resolved to an
    approved definition, that definition (even if the node has other findings)."""

    node: str
    issues: tuple[DefinitionIssue, ...]
    definition: NodeDefinition | None

    @property
    def ok(self) -> bool:
        return not self.issues and self.definition is not None


def lookup_for(source: DefinitionSource | None, tenant: str) -> DefinitionLookup | None:
    """The lookup to use for ``tenant`` (``None`` when no registry is configured)."""
    if source is None:
        return None
    if isinstance(source, DefinitionLookup):
        return source
    return source(tenant=tenant)


def check_node(node: Node, tenant: str, source: DefinitionSource | None) -> NodeCheck | None:
    """Judge ``node`` against its pinned definition; ``None`` for a node without a pin."""
    pin = node.definition
    if pin is None:
        return None
    lookup = lookup_for(source, tenant)
    if lookup is None:
        return NodeCheck(
            node.id,
            (
                DefinitionIssue(
                    "definition_unknown",
                    node.id,
                    f"node {node.id!r} pins definition {pin.id!r} {pin.version}, but no node "
                    "definition registry is configured",
                    field="definition",
                ),
            ),
            None,
        )
    resolution = lookup.resolve(pin)
    return check_resolution(node, resolution)


def check_resolution(node: Node, resolution: DefinitionResolution) -> NodeCheck:
    """Judge ``node`` against an already resolved pin."""
    pin = node.definition
    assert pin is not None
    if not resolution.usable or resolution.definition is None:
        code = _STATUS_CODE.get(resolution.status, "definition_unknown")
        return NodeCheck(
            node.id,
            (
                DefinitionIssue(
                    code,
                    node.id,
                    f"node {node.id!r} pins definition {pin.id!r} {pin.version}, which is "
                    f"{resolution.status.value.replace('_', ' ')}",
                    field="definition",
                ),
            ),
            None,
        )
    definition = resolution.definition
    issues: list[DefinitionIssue] = []
    if node.type is not definition.kind:
        issues.append(
            DefinitionIssue(
                "definition_kind_mismatch",
                node.id,
                f"node {node.id!r} is a {node.type.value} but definition {definition.id!r} "
                f"defines a {definition.kind.value}",
                field="type",
            )
        )
    for port in node.ports:
        declared = next((p for p in definition.ports if p.id == port.id), None)
        ref = f"{node.id}:{port.id}"
        if declared is None:
            issues.append(
                DefinitionIssue(
                    "definition_port_undeclared",
                    node.id,
                    f"port {ref} is not declared by definition {definition.id!r} "
                    f"{definition.version}",
                    field=f"ports.{port.id}",
                    port=ref,
                )
            )
        elif declared.type is not port.type:
            issues.append(
                DefinitionIssue(
                    "definition_port_type_mismatch",
                    node.id,
                    f"port {ref} is a {port.type.value} port but definition "
                    f"{definition.id!r} declares it as {declared.type.value}",
                    field=f"ports.{port.id}",
                    port=ref,
                )
            )
    for found in check_against_schema(
        definition.parameter_schema, node.config, "config", root=True
    ):
        issues.append(
            DefinitionIssue(
                "definition_parameter_invalid",
                node.id,
                f"node {node.id!r}: {found.reason} at {found.path}",
                field=found.path,
            )
        )
    return NodeCheck(node.id, tuple(issues), definition)


# ------------------------------------------------------------------ parameter schema


@dataclass(frozen=True)
class SchemaIssue:
    path: str
    reason: str


def to_plain(value: Any) -> Any:
    """Mappings to dicts, sequences to lists, secret references to their ``secret://``
    string: plain JSON-like data (used for plan inputs and comparisons)."""
    if isinstance(value, SecretRef):
        return value.ref
    if isinstance(value, Mapping):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [to_plain(v) for v in value]
    return value


def effective_parameters(schema: Mapping[str, Any], values: Mapping[str, Any]) -> dict[str, Any]:
    """The node's parameter values with the schema's declared top-level defaults filled in
    for absent properties (plain data, sorted by name). Run only on validated values."""
    out = {str(k): to_plain(v) for k, v in values.items()}
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        for name in sorted(properties, key=str):
            spec = properties[name]
            if name not in out and isinstance(spec, Mapping) and "default" in spec:
                out[str(name)] = to_plain(spec["default"])
    return dict(sorted(out.items()))


def check_against_schema(
    schema: Mapping[str, Any], value: Any, path: str = "", *, root: bool = False
) -> list[SchemaIssue]:
    """Every way ``value`` falls outside ``schema`` (the documented subset), in a stable
    order. ``root`` evaluates the top level as an object even when the schema omits
    ``type`` (node parameters are always a map)."""
    issues: list[SchemaIssue] = []
    _check(schema, value, path, issues, root)
    return issues[:MAX_ISSUES]


def _same(a: Any, b: Any) -> bool:
    try:
        return canonical_hash(to_plain(a)) == canonical_hash(to_plain(b))
    except Exception:
        return False


def _is_integer(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value) and value.is_integer()


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and math.isfinite(value)


_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str | SecretRef),
    "integer": _is_integer,
    "number": _is_number,
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list | tuple),
    "object": lambda v: isinstance(v, Mapping),
}


def _check(
    schema: Mapping[str, Any], value: Any, path: str, issues: list[SchemaIssue], root: bool
) -> None:
    if len(issues) >= MAX_ISSUES:
        return
    where = path or "<root>"
    wanted = schema.get("type", "object" if root else None)
    if wanted is not None and not _TYPE_CHECKS[wanted](value):
        issues.append(SchemaIssue(where, f"expected {wanted}"))
        return
    if isinstance(value, SecretRef):
        # a credential is a reference; only its presence and an enum/const can be judged
        if "enum" in schema or "const" in schema:
            issues.append(SchemaIssue(where, "a secret reference is not an allowed value"))
        return
    if "enum" in schema and not any(_same(value, option) for option in schema["enum"]):
        issues.append(SchemaIssue(where, "not one of the allowed values"))
    if "const" in schema and not _same(value, schema["const"]):
        issues.append(SchemaIssue(where, "not the required constant value"))
    if _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            issues.append(SchemaIssue(where, f"below the minimum of {schema['minimum']}"))
        if "maximum" in schema and value > schema["maximum"]:
            issues.append(SchemaIssue(where, f"above the maximum of {schema['maximum']}"))
    if isinstance(value, str):
        _check_string(schema, value, where, issues)
    elif isinstance(value, list | tuple):
        if "minItems" in schema and len(value) < schema["minItems"]:
            issues.append(SchemaIssue(where, f"fewer than {schema['minItems']} items"))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            issues.append(SchemaIssue(where, f"more than {schema['maxItems']} items"))
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for index, item in enumerate(value):
                _check(item_schema, item, f"{path}[{index}]", issues, False)
    elif isinstance(value, Mapping):
        properties = schema.get("properties", {})
        for name in schema.get("required", ()):
            if name not in value:
                issues.append(SchemaIssue(f"{path}.{name}" if path else name, "required"))
        for name in sorted(value, key=str):
            here = f"{path}.{name}" if path else str(name)
            if name in properties:
                _check(properties[name], value[name], here, issues, False)
            elif schema.get("additionalProperties", True) is False:
                issues.append(SchemaIssue(here, "not a declared parameter"))


def _check_string(
    schema: Mapping[str, Any], value: str, where: str, issues: list[SchemaIssue]
) -> None:
    if "minLength" in schema and len(value) < schema["minLength"]:
        issues.append(SchemaIssue(where, f"shorter than {schema['minLength']} characters"))
    if "maxLength" in schema and len(value) > schema["maxLength"]:
        issues.append(SchemaIssue(where, f"longer than {schema['maxLength']} characters"))
    pattern = schema.get("pattern")
    if pattern is not None:
        if not pattern_is_safe(pattern) or len(value) > MAX_PATTERN_INPUT:
            issues.append(SchemaIssue(where, "cannot be checked against an unsafe pattern"))
        elif re.search(pattern, value) is None:
            issues.append(SchemaIssue(where, "does not match the required pattern"))
    fmt = schema.get("format")
    if fmt is not None and not _FORMATS[fmt](value):
        issues.append(SchemaIssue(where, f"not a valid {fmt}"))


_ESCAPE_CLASSES = frozenset("dDwWsS")
_BRACE = re.compile(r"\{(\d{0,4})(,(\d{0,4}))?\}")


def pattern_is_safe(pattern: str) -> bool:
    """Accept only a small allow-listed regex subset (fail closed, see the module doc).

    Allowed: literals, ``.``, ``^``, ``$``, escaped punctuation and ``\\d \\w \\s`` (and
    their negations), character classes, groups (capturing or ``(?:...)``) with ``|``, and
    quantifiers (``* + ? {m} {m,n} {m,} {,n} {,}``, optionally lazy) applied **only to a
    single atom**. Every quantifier counts toward :data:`MAX_QUANTIFIERS`, bounded ones
    included, and a brace count above :data:`MAX_REPEAT` is refused. A quantified group,
    a backreference, look-around, an inline flag, a possessive quantifier or any unknown
    escape is refused. With at most three quantifiers over single atoms the matcher is at
    worst polynomial, and the value length is capped (:data:`MAX_PATTERN_INPUT`) before
    matching.
    """
    quantifiers = 0
    depth = 0
    quantifiable = False  # the previous token is a single atom a quantifier may follow
    quantified = False  # the previous token was a quantifier (a ``?`` may then be lazy)
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            nxt = pattern[i + 1] if i + 1 < n else ""
            if not nxt or (nxt.isalnum() and nxt not in _ESCAPE_CLASSES):
                return False  # backreference, \A, \Z, \g, unknown or dangling escape
            quantifiable, quantified = True, False
            i += 2
        elif ch == "[":
            end = _class_end(pattern, i)
            if end is None:
                return False
            quantifiable, quantified = True, False
            i = end
        elif ch == "(":
            if pattern.startswith("(?", i):
                if not pattern.startswith("(?:", i):
                    return False  # look-around, named groups, conditionals, inline flags
                i += 3
            else:
                i += 1
            depth += 1
            quantifiable = quantified = False
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return False
            quantifiable = quantified = False  # a group is never quantifiable
            i += 1
        elif ch in "|^$":
            quantifiable = quantified = False
            i += 1
        elif ch in "*+?{":
            width = 1
            if ch == "{":
                match = _BRACE.match(pattern, i)
                if match is None or (match.group(1) == "" and match.group(2) is None):
                    quantifiable, quantified = True, False  # a literal brace
                    i += 1
                    continue
                width = match.end() - i
                if any(g and int(g) > MAX_REPEAT for g in (match.group(1), match.group(3))):
                    return False
            if quantified and ch == "?":
                quantified = False  # lazy modifier
                i += 1
                continue
            if quantified or not quantifiable:
                return False  # stacked/possessive quantifier, or nothing (or a group) to repeat
            quantifiers += 1
            if quantifiers > MAX_QUANTIFIERS:
                return False
            quantifiable, quantified = False, True
            i += width
        else:
            quantifiable, quantified = True, False
            i += 1
    return depth == 0


def _class_end(pattern: str, start: int) -> int | None:
    """Index just past the character class opening at ``start`` (``None`` if malformed or
    it uses an escape the screen does not know)."""
    i = start + 1
    if i < len(pattern) and pattern[i] == "^":
        i += 1
    if i < len(pattern) and pattern[i] == "]":
        i += 1
    while i < len(pattern):
        ch = pattern[i]
        if ch == "]":
            return i + 1
        if ch == "[":
            return None  # nested set (a future-warning construct in re)
        if ch == "\\":
            nxt = pattern[i + 1] if i + 1 < len(pattern) else ""
            if not nxt or (nxt.isalnum() and nxt not in _ESCAPE_CLASSES):
                return None
            i += 2
            continue
        i += 1
    return None


def _hostname(value: str) -> bool:
    if not 1 <= len(value) <= 253:
        return False
    labels = value.rstrip(".").split(".")
    return all(re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", lab) for lab in labels)


def _parses(kind: Callable[[str], Any]) -> Callable[[str], bool]:
    def check(value: str) -> bool:
        try:
            kind(value)
        except ValueError:
            return False
        return True

    return check


def _uri(value: str) -> bool:
    if len(value) > 2048 or any(c.isspace() or ord(c) < 0x20 for c in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", parts.scheme)) and bool(parts.netloc)


_FORMATS: dict[str, Callable[[str], bool]] = {
    "ipv4": _parses(ipaddress.IPv4Address),
    "ipv6": _parses(ipaddress.IPv6Address),
    "cidr": _parses(lambda v: ipaddress.ip_network(v, strict=False)),
    "hostname": _hostname,
    "uri": _uri,
}
