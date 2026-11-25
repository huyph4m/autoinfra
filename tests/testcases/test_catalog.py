"""Catalog loading, immutable revisioning and the approved-content-only guard.

The shipped catalog is approved content only (invariant 9): the authored-content loader
refuses a ``prohibited`` test case. The in-memory catalog is deliberately *not* gated, so a
test can build a prohibited case and prove the resolver's policy gate — not the catalog —
refuses it (see ``test_resolver.py``).
"""

from __future__ import annotations

import pytest

from cyberrange.domain import (
    ConflictError,
    FixedClock,
    NotFoundError,
    PolicyDeniedError,
    SafetyClass,
    SequentialIdFactory,
)
from cyberrange.testcases import (
    TestCaseCatalog as Catalog,
)
from cyberrange.testcases import (
    default_binding_rules_text,
    load_catalog,
    load_default_catalog,
)

PROHIBITED_YAML = """
test_cases:
  - id: tcs_prohibited
    title: Prohibited
    objective: must never be authored
    scenario_family: ips_ngfw
    control_class: ips
    safety_class: prohibited
    requirements:
      - id: req
        input_kind: traffic_profile
        source_role: generator
        destination_role: traffic_sink
    variants:
      - id: default
        title: Default
"""


def test_default_catalog_loads_15_cases_and_5_rules(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    assert len(catalog) == 15
    assert len(catalog.binding_rules) == 5
    for revision in catalog.latest():
        assert revision.number == 1
        assert revision.content_hash == revision.test_case.compute_hash()


def test_catalog_revisioning_is_monotonic_and_immutable(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    base = catalog.get("tcs_ipsBaselineHttp").test_case
    v2 = base.evolve(objective="revised objective")
    revision = catalog.add(v2, clock=clock, ids=ids, created_by="editor")
    assert revision.number == 2
    assert catalog.get("tcs_ipsBaselineHttp").number == 2  # latest
    assert catalog.get("tcs_ipsBaselineHttp", 1).test_case.objective != "revised objective"
    assert tuple(r.number for r in catalog.revisions("tcs_ipsBaselineHttp")) == (1, 2)


def test_get_unknown_test_case_raises_not_found(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    with pytest.raises(NotFoundError):
        catalog.get("tcs_missing")
    with pytest.raises(NotFoundError):
        catalog.get("tcs_ipsBaselineHttp", 99)


def test_constructor_rejects_duplicate_revision_number(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    rev1 = catalog.get("tcs_ipsBaselineHttp")
    with pytest.raises(ConflictError):
        Catalog(revisions=(rev1, rev1))


def test_constructor_rejects_non_monotonic_revision(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    base = catalog.get("tcs_ipsBaselineHttp").test_case
    rev2 = catalog.add(base.evolve(objective="v2"), clock=clock, ids=ids, created_by="editor")
    with pytest.raises(ConflictError):
        Catalog(revisions=(rev2,))  # number 2 with no predecessor


def test_duplicate_binding_rule_id_rejected(clock: FixedClock, ids: SequentialIdFactory) -> None:
    rule = load_default_catalog(clock=clock, ids=ids).binding_rules[0]
    with pytest.raises(ConflictError):
        Catalog(binding_rules=(rule, rule))


def test_authored_content_guard_refuses_prohibited_yaml(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    with pytest.raises(PolicyDeniedError) as info:
        load_catalog(PROHIBITED_YAML, default_binding_rules_text(), clock=clock, ids=ids)
    assert info.value.code == "prohibited_content"
    assert info.value.details["test_cases"] == ["tcs_prohibited"]


def test_in_memory_catalog_allows_prohibited_case(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    # Relaxed on purpose: the resolver's policy gate refuses prohibited, not the catalog.
    catalog = load_default_catalog(clock=clock, ids=ids)
    base = catalog.get("tcs_ipsBaselineHttp").test_case
    prohibited = base.evolve(id="tcs_inmemProhibited", safety_class=SafetyClass.PROHIBITED)
    in_memory = Catalog(binding_rules=catalog.binding_rules)
    revision = in_memory.add(prohibited, clock=clock, ids=ids, created_by="test")
    assert revision.test_case.safety_class is SafetyClass.PROHIBITED


def test_shipped_catalog_has_no_prohibited_case(
    clock: FixedClock, ids: SequentialIdFactory
) -> None:
    catalog = load_default_catalog(clock=clock, ids=ids)
    assert all(r.test_case.safety_class is not SafetyClass.PROHIBITED for r in catalog.latest())
