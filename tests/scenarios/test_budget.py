"""Carried from the T44 review: a total validation budget per scenario.

Schema patterns with up to three overlapping quantifiers are accepted by T44 and cost about a
second per match on a 256-character value; a scenario with many such fields would run for
minutes. The scenario service estimates the worst-case total before any validation runs and
refuses what exceeds the budget."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from cyberrange.domain import NodeDefinition, StaticDefinitionLookup, Topology
from cyberrange.scenarios import (
    VALIDATION_BUDGET,
    ScenarioStatus,
    ValidationBudgetError,
    check_validation_budget,
    count_quantifiers,
    match_work,
    node_work,
)
from cyberrange.topology.definitions import pattern_is_safe

from .conftest import ALICE, PORTS, World, build, document

# three overlapping quantifiers, unanchored: the T44 review's slow case
SLOW = "[a-z]*[a-z]*[a-z]*[0-9]"
# the same shape, anchored and matching: linear for a value that matches
ANCHORED = "^[a-z]*[a-z]*[a-z]*$"
SLOW_VALUE = "a" * 256  # fails to match SLOW: the worst case for the matcher


def pattern_definition(pattern: str = SLOW) -> NodeDefinition:
    return NodeDefinition.parse(
        {
            "id": "acme-slow",
            "version": "1.0.0",
            "display_name": "Slow",
            "category": "network",
            "kind": "router",
            "ports": PORTS,
            "parameter_schema": {
                "type": "object",
                "properties": {
                    "tag": {"type": "string", "pattern": pattern},
                    "tags": {"type": "array", "items": {"type": "string", "pattern": pattern}},
                    "inner": {
                        "type": "object",
                        "properties": {"code": {"type": "string", "pattern": pattern}},
                    },
                },
            },
            "engine": {"name": "simulated", "entry_point": "iac/main.yaml"},
            "status": "approved",
        }
    )


def slow_node(definition: NodeDefinition, node_id: str, value: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": node_id,
        "type": "router",
        "role": "forwarding",
        "ports": PORTS,
        "definition": definition.pin().to_data(),
        "config": {"tag": value, **extra},
    }


def topology(definition: NodeDefinition, nodes: list[dict[str, Any]]) -> Topology:
    return Topology.parse({"name": "slow", "tenant": "acme", "nodes": nodes})


def timed_validation(world: World, doc: dict[str, Any]) -> float:
    started = time.monotonic()
    try:
        world.service.create_from_document(ALICE, title="slow", document=doc)
    finally:
        elapsed = time.monotonic() - started
    return elapsed


# ------------------------------------------------------------------- the estimate


def test_quantifier_counts_are_an_upper_bound_that_ignores_escapes_and_classes() -> None:
    assert count_quantifiers("^[a-z0-9-]+$") == 1
    assert count_quantifiers(SLOW) == 3
    assert count_quantifiers(r"a\*b\+") == 0
    assert count_quantifiers("[*+?]x") == 0
    assert count_quantifiers("a{1,3}b{2}") == 2
    assert count_quantifiers("(?:ab)c") == 0
    assert count_quantifiers("a{x}") == 0
    assert count_quantifiers("literal") == 0


def test_the_estimate_grows_with_the_value_length_and_the_quantifier_count() -> None:
    assert pattern_is_safe(SLOW)
    assert match_work(SLOW, 256) == 256**4  # unanchored: retried from every offset
    assert match_work(ANCHORED, 256) == 256**3
    assert match_work("^[a-z0-9-]+$", 256) == 256
    assert match_work(SLOW, 10) < match_work(SLOW, 100) < match_work(SLOW, 256)
    # what T44 refuses to run costs nothing: unsafe patterns, and values over the input cap
    assert not pattern_is_safe("(a+)+$") and match_work("(a+)+$", 50) == 0
    assert match_work(SLOW, 257) == 0
    # an alternation is not treated as anchored
    assert match_work("^a|b*b*b*c", 64) == 64 ** (3 + 1)


def test_an_ordinary_scenario_costs_a_tiny_fraction_of_the_budget() -> None:
    definition = pattern_definition("^[a-z][a-z0-9_-]*$")
    nodes = [slow_node(definition, f"n{i}", "host" * 8) for i in range(100)]
    work = sum(
        node_work(topology(definition, nodes), StaticDefinitionLookup([definition])).values()
    )
    assert 0 < work < VALIDATION_BUDGET // 1000


def test_only_fields_validation_would_evaluate_count() -> None:
    definition = pattern_definition()
    lookup = StaticDefinitionLookup([definition])
    other = {"id": "p1", "type": "router", "role": "forwarding", "ports": PORTS}
    nodes = [
        slow_node(definition, "a", SLOW_VALUE),
        slow_node(definition, "b", "x" * 300),  # over the input cap: refused, not run
        {**other, "config": {}},  # no pin
    ]
    work = node_work(topology(definition, nodes), lookup)
    assert work == {"a": 256**4}
    unresolved = pattern_definition().evolve(version="9.9.9")
    assert node_work(topology(unresolved, [slow_node(unresolved, "c", SLOW_VALUE)]), lookup) == {}
    assert node_work(topology(definition, nodes), None) == {}


def test_nested_object_and_array_fields_are_counted() -> None:
    definition = pattern_definition()
    cfg = {"tags": ["a" * 10, "b" * 20], "inner": {"code": "c" * 30}}
    work = node_work(
        topology(definition, [slow_node(definition, "n", "d" * 5, **cfg)]),
        StaticDefinitionLookup([definition]),
    )["n"]
    assert work == sum(match_work(SLOW, n) for n in (5, 10, 20, 30))


# --------------------------------------------------- the budget on a whole scenario


def test_many_expensive_fields_are_refused_fast_instead_of_running_for_minutes(tmp_path) -> None:
    definition = pattern_definition()
    w = build(tmp_path, "memory", definitions=StaticDefinitionLookup([definition]))
    # one 256-character field alone costs about a second to refuse by matching; 40 of them
    # would be most of a minute. The budget refuses the scenario without matching any.
    nodes = [slow_node(definition, f"n{i}", SLOW_VALUE) for i in range(40)]
    started = time.monotonic()
    with pytest.raises(ValidationBudgetError) as exc:
        w.service.create_from_document(ALICE, title="slow", document=document(*nodes))
    assert time.monotonic() - started < 2.0
    assert exc.value.code == "validation_budget_exceeded"
    details = exc.value.details
    assert details["budget"] == VALIDATION_BUDGET and details["estimated_work"] > VALIDATION_BUDGET
    assert len(details["heaviest_nodes"]) == 10
    assert w.service.list(ALICE) == () and w.revision_store.list() == ()  # nothing was started
    assert SLOW_VALUE not in str(exc.value.to_dict())
    refused = [e for e in w.audit.events if e.action == "scenario.create"]
    assert refused and refused[-1].details["reason"] == "validation_budget_exceeded"


def test_the_budget_is_per_scenario_not_per_field(tmp_path) -> None:
    definition = pattern_definition()
    w = build(tmp_path, "memory", definitions=StaticDefinitionLookup([definition]))
    one = 128**4  # a field of 128 characters
    fits = int(VALIDATION_BUDGET // one)
    ok = [slow_node(definition, f"n{i}", "a" * 127 + "1") for i in range(fits)]
    over = [*ok, slow_node(definition, "extra", "a" * 127 + "1")]
    assert match_work(SLOW, 128) == one
    assert check_validation_budget(
        topology(definition, ok), StaticDefinitionLookup([definition])
    ) <= (VALIDATION_BUDGET)
    with pytest.raises(ValidationBudgetError):
        w.service.create_from_document(ALICE, title="x", document=document(*over))


def test_a_scenario_with_many_cheap_pattern_fields_validates_within_the_budget(tmp_path) -> None:
    definition = pattern_definition()
    w = build(tmp_path, "memory", definitions=StaticDefinitionLookup([definition]))
    # 200 nodes x 3 pattern fields of 12 characters: far below the budget, and quick
    nodes = [
        slow_node(
            definition,
            f"n{i}",
            "a" * 11 + "1",
            tags=["b" * 11 + "2"],
            inner={"code": "c" * 11 + "3"},
        )
        for i in range(200)
    ]
    elapsed = timed_validation(w, document(*nodes))
    assert elapsed < 5.0
    scenario = w.service.list(ALICE)[0].scenario
    assert scenario.status is ScenarioStatus.DRAFT
    report = w.revisions.get(scenario.draft_revision_id).validation
    assert report is not None and report.ok


def test_a_scenario_just_under_the_budget_still_validates(tmp_path) -> None:
    definition = pattern_definition(ANCHORED)  # anchored: cheap to really match
    w = build(tmp_path, "memory", definitions=StaticDefinitionLookup([definition]))
    nodes = [slow_node(definition, f"n{i}", "a" * 256) for i in range(20)]
    assert sum(
        node_work(topology(definition, nodes), StaticDefinitionLookup([definition])).values()
    ) < (VALIDATION_BUDGET)
    assert timed_validation(w, document(*nodes)) < 5.0


@pytest.mark.parametrize("operation", ["save_draft", "submit", "approve", "validate"])
def test_every_validating_path_checks_the_budget_first(tmp_path, operation: str) -> None:
    """A scenario stored under a roomier budget (an operator raised it, or it predates the
    budget) is still refused by the default budget on every path that would validate it:
    saving, submitting, approving and the diagnostics endpoint estimate before they match."""
    from cyberrange.scenarios import ScenarioService

    definition = pattern_definition()
    lookup = StaticDefinitionLookup([definition])
    roomy = build(tmp_path, "memory", definitions=lookup, validation_budget=10**30)
    nodes = [slow_node(definition, f"n{i}", "a" * 255 + "1") for i in range(12)]  # fast to match
    scenario = roomy.create(document=document(*nodes))
    if operation == "approve":
        roomy.service.submit(ALICE, scenario.id)
    strict = ScenarioService(
        store=roomy.store,
        revisions=roomy.revisions,
        clock=roomy.clock,
        ids=roomy.ids,
        audit=roomy.audit,
        definitions=lookup,
    )
    calls = {
        "save_draft": lambda: strict.save_draft(
            ALICE, scenario.id, document(*nodes), expected_version=1
        ),
        "submit": lambda: strict.submit(ALICE, scenario.id),
        "approve": lambda: strict.approve(ALICE, scenario.id),
        "validate": lambda: strict.validate(ALICE, scenario.id),
    }
    started = time.monotonic()
    with pytest.raises(ValidationBudgetError):
        calls[operation]()
    assert time.monotonic() - started < 2.0
    assert roomy.service.get(ALICE, scenario.id).scenario.version == (
        2 if operation == "approve" else 1
    )  # nothing changed


def test_the_slow_case_is_really_slow() -> None:
    """The slow case really is slow: guards the test constants against drifting away from
    what the budget is meant to prevent (generous bound, on the matcher only)."""
    started = time.monotonic()
    assert re.search(SLOW, "a" * 256) is None
    assert time.monotonic() - started > 0.02


@pytest.mark.parametrize(
    "operation", ["validate", "validate_data", "submit", "update_draft", "approve"]
)
def test_the_revision_service_guards_every_validating_path(tmp_path, operation: str) -> None:
    """The guard lives in the shared validation entry point, so the plain revision service
    (the legacy /topologies and /revisions routes) refuses an over-budget topology on its own,
    quickly and without changing the stored draft."""
    from cyberrange.topology import RevisionService, StaticApprovalLookup

    definition = pattern_definition()
    lookup = StaticDefinitionLookup([definition])
    roomy = build(tmp_path, "memory", definitions=lookup, validation_budget=10**30)
    nodes = [slow_node(definition, f"n{i}", "a" * 255 + "1") for i in range(12)]  # fast to match
    scenario = roomy.create(document=document(*nodes))
    draft_id = scenario.draft_revision_id
    strict = RevisionService(
        store=roomy.revision_store,
        approvals=StaticApprovalLookup(),
        clock=roomy.clock,
        ids=roomy.ids,
        audit=roomy.audit,
        definitions=lookup,
    )
    doc = document(*nodes)
    topo = Topology.parse({**doc, "tenant": "acme"})
    calls = {
        "validate": lambda: strict.validate(topo),
        "validate_data": lambda: strict.validate_data({**doc, "tenant": "acme"}),
        "submit": lambda: strict.submit(topo, actor="alice"),
        "update_draft": lambda: strict.update_draft(draft_id, topo, actor="alice"),
        "approve": lambda: strict.approve(draft_id, actor="alice"),
    }
    started = time.monotonic()
    with pytest.raises(ValidationBudgetError) as exc:
        calls[operation]()
    assert time.monotonic() - started < 2.0
    assert exc.value.code == "validation_budget_exceeded"
    assert strict.get(draft_id).is_draft
    assert len(roomy.revision_store.list()) == 1  # nothing was added
