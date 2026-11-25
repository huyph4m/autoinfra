"""The curated shipped catalog: acceptance 7 and content integrity (invariants 8, 9).

Acceptance 7 resolves every shipped test case against a matching shipped-style topology
fixture with the T11 stand-in manifests. The content tests prove the catalog is intent and
metadata only (no payloads, commands or secrets) and that every binding rule maps to an
approved adapter the registry can supply.
"""

from __future__ import annotations

import pytest

from cyberrange.domain import FixedClock, SequentialIdFactory, find_forbidden_content
from cyberrange.testcases import ResolutionStatus, ResolveRequest, load_default_catalog
from cyberrange.testcases.fixtures import stimulus_manifests

from . import _fixtures as fx

_FAMILIES = {"ips_ngfw", "ids", "edr", "database_firewall"}


def _case_ids() -> list[str]:
    catalog = load_default_catalog(clock=FixedClock(fx.DEFAULT_EPOCH), ids=SequentialIdFactory())
    return [r.test_case.id for r in catalog.latest()]


def test_shipped_count_is_in_the_mvp_range(catalog) -> None:
    """Plan §13 MVP: ten to twenty curated test cases (we ship 15)."""
    assert 10 <= len(catalog) <= 20


def test_shipped_catalog_covers_all_four_families(catalog) -> None:
    families = {r.test_case.scenario_family for r in catalog.latest()}
    assert families == _FAMILIES


@pytest.mark.parametrize("case_id", _case_ids())
def test_every_shipped_test_case_loads_validates_and_resolves(make_resolver, catalog, case_id):
    """Acceptance 7: each shipped case resolves against its matching topology fixture."""
    tc = catalog.get(case_id).test_case
    rev = fx.approved(fx.topology_for(tc.scenario_family, tc.control_class.value))
    res = make_resolver().resolve(
        ResolveRequest(test_case_id=case_id, topology_revision=rev, requested_by="evaluator")
    )
    assert res.status is ResolutionStatus.RESOLVED, (
        case_id,
        [(r.code, r.reason) for r in res.rejections],
        [(u.requirement_id, u.reason) for u in res.unmet],
    )
    assert res.plan.adapters  # at least one engine selected
    assert res.plan.test_case.content_hash == tc.compute_hash()


def test_shipped_content_is_metadata_only_no_secrets_or_commands(catalog) -> None:
    """Invariant 8: no secret or command content anywhere in the authored catalog."""
    for revision in catalog.latest():
        forbidden = find_forbidden_content(revision.test_case.to_data())
        assert forbidden == [], (revision.test_case.id, forbidden)


def test_binding_rule_candidates_all_map_to_an_approved_adapter(catalog) -> None:
    """Every shipped binding rule's preferred/fallbacks resolve to a known adapter name."""
    available = {m.name for m in stimulus_manifests()}
    for rule in catalog.binding_rules:
        assert set(rule.candidates) <= available, (rule.id, rule.candidates)


def test_every_requirement_is_covered_by_a_binding_rule(catalog) -> None:
    """No silent gap: each shipped requirement matches at least one binding rule."""
    rules = catalog.binding_rules
    for revision in catalog.latest():
        tc = revision.test_case
        for req in tc.requirements:
            assert any(rule.matches(req, tc) for rule in rules), (tc.id, req.id)
