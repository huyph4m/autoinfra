"""A total validation budget per topology (task T47, carried from the T44 review).

Enforced in :func:`~cyberrange.topology.validation.validate_topology`, the one entry point
every validating path shares (revision submit, draft update, approve, ``validate_data``, the
scenario service).


Schema ``pattern`` values are author supplied regular expressions evaluated by Python's
backtracking ``re``. T44 admits only patterns of at most three quantifiers over single atoms
and values of at most 256 characters, which makes one match polynomial, but a polynomial can
still be large: an unanchored pattern with three overlapping quantifiers costs about a second
on a 256-character value, and a scenario can carry hundreds of such fields. This module
bounds the **total**: before a scenario is validated, the worst-case work of every pattern
evaluation validation would perform is estimated and summed, and a scenario over
:data:`VALIDATION_BUDGET` is refused (``validation_budget_exceeded``) before any of them runs.

The estimate is pessimistic and deterministic. For a pattern with ``q`` quantifiers matched
against a value of ``n`` characters the work is ``n ** q`` when the pattern is anchored at the
start and ``n ** (q + 1)`` otherwise (the matcher retries from every offset). One unit is
about a quarter of a nanosecond on a current CPU, so the budget is a few seconds of worst-case
matching; patterns with one quantifier (``^[a-z0-9-]+$``) cost almost nothing, so ordinary
scenarios are nowhere near it. Only fields that validation would really evaluate count: a node
whose pin does not resolve to an approved definition is not evaluated (it already has an error
diagnostic), and an unsafe pattern is refused by T44 without being run.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from cyberrange.domain import DomainValidationError, SecretRef, Topology
from cyberrange.topology.definitions import (
    MAX_PATTERN_INPUT,
    DefinitionSource,
    lookup_for,
    pattern_is_safe,
)


class ValidationBudgetError(DomainValidationError):
    """The topology would cost more to validate than the per-topology budget allows."""

    default_code = "validation_budget_exceeded"


VALIDATION_BUDGET = 2**33
"""Total worst-case work units one scenario may cost to validate (about two seconds)."""

_BRACE = re.compile(r"\{\d{0,4}(,\d{0,4})?\}")


def count_quantifiers(pattern: str) -> int:
    """An upper bound on the quantifiers in ``pattern`` (escapes and classes skipped; a lazy
    ``?`` counts too, which only over-estimates)."""
    count = 0
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
        elif ch == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
        elif ch == "(" and pattern.startswith("(?:", i):
            i += 3
        elif ch in "*+?":
            count += 1
            i += 1
        elif ch == "{":
            match = _BRACE.match(pattern, i)
            if match:
                count += 1
                i = match.end()
            else:
                i += 1
        else:
            i += 1
    return count


def match_work(pattern: str, length: int) -> int:
    """Worst-case work units of matching ``pattern`` against a value of ``length`` characters
    (zero when T44 would refuse to run it)."""
    if length > MAX_PATTERN_INPUT or not pattern_is_safe(pattern):
        return 0
    exponent = max(1, count_quantifiers(pattern))
    anchored = pattern.startswith("^") and "|" not in pattern
    return max(1, length) ** (exponent + (0 if anchored else 1))


def _value_work(schema: Mapping[str, Any], value: Any) -> int:
    if isinstance(value, SecretRef):
        return 0
    total = 0
    if isinstance(value, str):
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            total += match_work(pattern, len(value))
    elif isinstance(value, Mapping):
        properties = schema.get("properties", {})
        if isinstance(properties, Mapping):
            for name, inner in value.items():
                spec = properties.get(name)
                if isinstance(spec, Mapping):
                    total += _value_work(spec, inner)
    elif isinstance(value, list | tuple):
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for item in value:
                total += _value_work(item_schema, item)
    return total


def node_work(topology: Topology, source: DefinitionSource | None) -> dict[str, int]:
    """Estimated work per node (only nodes with a non-zero estimate), by node ID."""
    lookup = lookup_for(source, topology.tenant)
    if lookup is None:
        return {}
    work: dict[str, int] = {}
    for node in topology.nodes:
        if node.definition is None:
            continue
        resolution = lookup.resolve(node.definition)
        if not resolution.usable or resolution.definition is None:
            continue
        cost = _value_work(resolution.definition.parameter_schema, node.config)
        if cost:
            work[node.id] = cost
    return work


def check_validation_budget(
    topology: Topology, source: DefinitionSource | None, *, budget: int = VALIDATION_BUDGET
) -> int:
    """The scenario's estimated total work, or ``ValidationBudgetError`` when it exceeds
    ``budget``. Costs one definition lookup per pinned node and no pattern matching."""
    work = node_work(topology, source)
    total = sum(work.values())
    if total > budget:
        heaviest = sorted(work, key=lambda node: (-work[node], node))[:10]
        raise ValidationBudgetError(
            "the scenario's parameter patterns would cost more to validate than the budget "
            "allows; shorten the values or the patterns' reach",
            details={"budget": budget, "estimated_work": total, "heaviest_nodes": heaviest},
        )
    return total
