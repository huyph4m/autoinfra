"""The curated shipped catalog: acceptance 7 and content integrity (invariants 2, 8, 9).

Acceptance 7 resolves every shipped test case against a matching shipped-style topology
fixture with the real T11 stimulus manifests (there are no stand-ins). The content tests
prove the catalog is intent and metadata only (no payloads, commands or secrets), that every
binding rule maps to an adapter the registry can supply, and that every profile, technique,
adversary and planner named is on the corresponding T11 allowlist, so shipped content cannot
drift from the adapters. T22 acceptance 4 (a multi-tool bundle) is proven here too; the
end-to-end run of every case is in ``tests/runs/test_catalog_runs.py``.
"""

from __future__ import annotations

import pytest

from cyberrange.adapters import InputKind
from cyberrange.domain import FixedClock, SequentialIdFactory, find_forbidden_content
from cyberrange.stimulus import STIMULUS_VERSION
from cyberrange.stimulus import atomic as atomic_tool
from cyberrange.stimulus import caldera as caldera_tool
from cyberrange.stimulus import ostinato as ostinato_tool
from cyberrange.stimulus import trex as trex_tool
from cyberrange.testcases import ResolutionStatus, ResolveRequest, load_default_catalog
from cyberrange.testcases.fixtures import stimulus_manifests

from . import _fixtures as fx

_FAMILIES = {"ips_ngfw", "ids", "edr", "database_firewall"}


def _case_ids() -> list[str]:
    catalog = load_default_catalog(clock=FixedClock(fx.DEFAULT_EPOCH), ids=SequentialIdFactory())
    return [r.test_case.id for r in catalog.latest()]


def test_shipped_count_is_in_the_mvp_range(catalog) -> None:
    """Plan §13 MVP: ten to twenty curated test cases (we ship 17)."""
    assert 10 <= len(catalog) <= 20


def test_shipped_catalog_covers_all_four_families(catalog) -> None:
    families = {r.test_case.scenario_family for r in catalog.latest()}
    assert families == _FAMILIES


@pytest.mark.parametrize("case_id", _case_ids())
def test_every_shipped_test_case_loads_validates_and_resolves(make_resolver, catalog, case_id):
    """Acceptance 7: each shipped case resolves against its matching topology fixture."""
    tc = catalog.get(case_id).test_case
    rev = fx.approved(fx.topology_for_case(tc))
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


def test_the_manifests_are_the_real_t11_ones_not_stand_ins() -> None:
    """T22 acceptance 2: the registry source is the four real sealed T11 manifests."""
    real = {
        m.name: m
        for m in (
            trex_tool.trex_manifest(),
            ostinato_tool.ostinato_manifest(),
            atomic_tool.atomic_manifest(),
            caldera_tool.caldera_manifest(),
        )
    }
    shipped = {m.name: m for m in stimulus_manifests()}
    assert set(shipped) == {"trex", "ostinato", "atomic-red-team", "caldera"}
    assert {n: m.content_hash() for n, m in shipped.items()} == {
        n: m.content_hash() for n, m in real.items()
    }
    assert {m.version for m in shipped.values()} == {STIMULUS_VERSION}


def test_every_requirement_tag_is_a_real_manifest_capability(catalog) -> None:
    """No stand-in vocabulary: each required capability tag is declared by a real manifest."""
    declared = {tag for m in stimulus_manifests() for tag in m.capabilities}
    for revision in catalog.latest():
        for req in revision.test_case.requirements:
            assert set(req.capabilities) <= declared, (revision.test_case.id, req.id)


def test_profiles_techniques_and_adversaries_are_on_the_t11_allowlists(catalog) -> None:
    """Shipped content names only identifiers the T11 adapters approve (invariants 2, 9)."""
    profiles = {
        InputKind.TRAFFIC_PROFILE: trex_tool.APPROVED_PROFILES,
        InputKind.PCAP: trex_tool.APPROVED_PROFILES,
        InputKind.CRAFTED_STREAM: ostinato_tool.APPROVED_PROFILES,
    }
    for revision in catalog.latest():
        for req in revision.test_case.requirements:
            where = (revision.test_case.id, req.id)
            if req.input_kind in profiles:
                assert req.profile in profiles[req.input_kind], where
            if req.input_kind in (InputKind.ATTACK_TECHNIQUE, InputKind.ENDPOINT_ACTION):
                assert req.technique_ids, where
                for technique_id in req.technique_ids:
                    technique = atomic_tool.APPROVED_TECHNIQUES[technique_id]
                    assert set(req.target_os) <= set(technique.os), (where, technique_id)
                    if technique.requires_snapshot:
                        assert req.snapshot_required, (where, technique_id)
            if req.input_kind is InputKind.ADVERSARY_PROFILE:
                adversary = caldera_tool.APPROVED_ADVERSARIES[req.adversary_profile]
                assert req.planner in caldera_tool.APPROVED_PLANNERS, where
                assert req.planner in adversary.planners, where


def test_shipped_catalog_has_a_multi_requirement_multi_tool_bundle(make_resolver, catalog) -> None:
    """T22 acceptance 4: at least one shipped case bundles two or more tools."""
    bundles = []
    for revision in catalog.latest():
        tc = revision.test_case
        if len(tc.requirements) < 2:
            continue
        rev = fx.approved(fx.topology_for_case(tc))
        res = make_resolver().resolve(
            ResolveRequest(test_case_id=tc.id, topology_revision=rev, requested_by="evaluator")
        )
        assert res.status is ResolutionStatus.RESOLVED
        if len({a.name for a in res.plan.adapters}) >= 2:
            bundles.append((tc.id, sorted(a.name for a in res.plan.adapters)))
    assert ("tcs_bundleIpsEdr", ["atomic-red-team", "ostinato", "trex"]) in bundles


def test_every_shipped_case_binds_without_fallback_or_override(make_resolver, catalog) -> None:
    """Every shipped case binds its preferred engine: no silent fallback, no override."""
    for revision in catalog.latest():
        tc = revision.test_case
        rev = fx.approved(fx.topology_for_case(tc))
        res = make_resolver().resolve(
            ResolveRequest(test_case_id=tc.id, topology_revision=rev, requested_by="evaluator")
        )
        assert res.status is ResolutionStatus.RESOLVED, tc.id
        assert not res.plan.uses_fallback and not res.plan.uses_override, tc.id
