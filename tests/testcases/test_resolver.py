"""Resolver behaviour and the seven T12 acceptance criteria (plan §6.2, §10.3 steps 1-5).

The resolver never names a tool itself: it resolves each binding-rule candidate against the
capability manifests in the adapter registry (here the real T11 manifests), so these tests prove
selection, not hard-coded tool choices. Each test's docstring cites the acceptance criterion
it covers.
"""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.adapters import InputKind
from cyberrange.domain import (
    DEFAULT_EPOCH,
    EgressPolicy,
    EgressRule,
    FixedClock,
    NodeRole,
    NotFoundError,
    RunPhase,
    SafetyClass,
    SequentialIdFactory,
    TransportProtocol,
)
from cyberrange.policy import PolicyDecision
from cyberrange.testcases import (
    BindingPredicate,
    BindingRule,
    ResolutionStatus,
    ResolveRequest,
    StimulusResolver,
)
from cyberrange.testcases import (
    TestCase as CaseModel,
)
from cyberrange.testcases import (
    TestCaseCatalog as Catalog,
)
from cyberrange.testcases.fixtures import approve, build_stimulus_registry
from cyberrange.topology import StaticApprovalLookup

from . import _fixtures as fx
from .conftest import registry_in_order


def _req(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"id": "req", "input_kind": "traffic_profile"}
    data.update(kw)
    return data


def _case(**kw: Any) -> CaseModel:
    data: dict[str, Any] = {
        "id": "tcs_x",
        "title": "X",
        "objective": "o",
        "scenario_family": "ips_ngfw",
        "control_class": "ips",
        "safety_class": "standard_training",
        "requirements": [_req()],
        "variants": [{"id": "default", "title": "Default"}],
    }
    data.update(kw)
    return CaseModel.parse(data)


def _catalog_with(case: CaseModel, clock: FixedClock, ids: SequentialIdFactory) -> Catalog:
    base = fx_default_catalog(clock, ids)
    catalog = Catalog(binding_rules=base.binding_rules)
    catalog.add(case, clock=clock, ids=ids, created_by="test")
    return catalog


def fx_default_catalog(clock: FixedClock, ids: SequentialIdFactory) -> Catalog:
    from cyberrange.testcases import load_default_catalog

    return load_default_catalog(clock=clock, ids=ids)


def _resolve(resolver, test_case_id, topology_revision, **kw):
    return resolver.resolve(
        ResolveRequest(
            test_case_id=test_case_id,
            topology_revision=topology_revision,
            requested_by="evaluator",
            **kw,
        )
    )


# --- Acceptance 1: determinism, independent of registry insertion order ----------------


def test_resolution_is_deterministic(make_resolver) -> None:
    """Acceptance 1: identical inputs give an identical plan hash."""
    rev = fx.approved(fx.ips_topology())
    h1 = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev).plan.compute_hash()
    h2 = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev).plan.compute_hash()
    assert h1 == h2


def test_resolution_independent_of_registry_insertion_order(make_resolver) -> None:
    """Acceptance 1: registry insertion order does not change the plan hash."""
    rev = fx.approved(fx.ips_topology())
    names = ["trex", "ostinato", "atomic-red-team", "caldera"]
    reg_a = registry_in_order(names)
    reg_b = registry_in_order(list(reversed(names)))
    h_a = _resolve(make_resolver(registry=reg_a), "tcs_ipsBaselineHttp", rev).plan.compute_hash()
    h_b = _resolve(make_resolver(registry=reg_b), "tcs_ipsBaselineHttp", rev).plan.compute_hash()
    assert h_a == h_b


# --- Acceptance 2: every §6.3 binding row selects its preferred engine, explained -------

# (test case, expected binding rule, expected preferred engine) — one per §6.3 row.
_ROWS = [
    ("tcs_ipsBaselineHttp", "br-high-rate-network", "trex"),  # row 1 (traffic_profile)
    ("tcs_ipsMalformedHeader", "br-precise-packet-craft", "ostinato"),  # row 2 (crafted_stream)
    ("tcs_edrDiscovery", "br-endpoint-behavior", "atomic-red-team"),  # row 3 (attack_technique)
    ("tcs_edrEndpointAction", "br-endpoint-action", "atomic-red-team"),  # row 3 (endpoint_action)
    ("tcs_edrAdversary", "br-adversary-emulation", "caldera"),  # row 4 (adversary)
    ("tcs_ipsPcapReplay", "br-replay-universal", "trex"),  # row 5 (universal/replay)
]


@pytest.mark.parametrize(("case_id", "rule_id", "engine_name"), _ROWS)
def test_binding_row_selects_preferred_engine(
    make_resolver, catalog, case_id, rule_id, engine_name
):
    """Acceptance 2: each §6.3 row picks its preferred engine and explains why."""
    tc = catalog.get(case_id).test_case
    rev = fx.approved(fx.topology_for_case(tc))
    res = _resolve(make_resolver(), case_id, rev)
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.binding_rule == rule_id
    assert binding.adapter.name == engine_name
    assert binding.preferred == engine_name
    assert binding.fallback_used is False
    assert binding.override_used is False
    assert any(rule_id in r and "preferred" in r for r in binding.rationale)


def test_resolved_plan_has_the_full_timing_and_telemetry_shape(make_resolver) -> None:
    """Acceptance 2 (plan §6.2 step 4/5): the plan exposes phases, caps, telemetry, pins."""
    rev = fx.approved(fx.ips_topology())
    plan = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev).plan
    assert tuple(p.phase for p in plan.phases) == (
        RunPhase.BASELINE,
        RunPhase.STIMULUS,
        RunPhase.RECOVERY,
        RunPhase.COOLDOWN,
    )
    assert plan.limits.max_rate_pps == 20000
    assert plan.limits.max_duration_seconds == sum(p.duration_seconds for p in plan.phases)
    assert set(plan.expected_telemetry) == {"flow", "ips_alert"}
    assert [a.name for a in plan.adapters] == ["trex"]


def test_multi_requirement_bundle_composes(make_resolver, clock, ids) -> None:
    """Plan §6.2 step 3 / §10.3 step 4: several requirements compose a multi-tool bundle."""
    case = _case(
        id="tcs_bundle",
        requirements=[
            _req(
                id="r_baseline",
                input_kind="traffic_profile",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["traffic.stateful"],
                rate_pps=50000,
                duration_seconds=120,
            ),
            _req(
                id="r_craft",
                input_kind="crafted_stream",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["packet.craft"],
                rate_pps=2000,
                duration_seconds=90,
            ),
        ],
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_bundle", rev)
    assert res.status is ResolutionStatus.RESOLVED
    assert len(res.plan.bindings) == 2
    assert {a.name for a in res.plan.adapters} == {"trex", "ostinato"}


# --- Acceptance 3: no silent fallback; a recorded fallback ------------------------------


def _fallback_catalog(
    case: CaseModel,
    clock: FixedClock,
    ids: SequentialIdFactory,
    *,
    preferred: str = "trex",
    fallback: str = "trex-secondary",
) -> Catalog:
    """A catalog with one test-local rule ordering the real TRex and a second engine.

    The shipped rules name no fallback (no two shipped tools accept the same input kind),
    so fallback ordering is exercised with ``fx.secondary_trex`` (the real TRex manifest,
    renamed) under a rule local to the test.
    """
    rule = BindingRule(
        id="br-test-fallback",
        predicate=BindingPredicate(input_kind=InputKind.TRAFFIC_PROFILE),
        preferred=preferred,
        fallbacks=(fallback,),
    )
    catalog = Catalog(binding_rules=[rule])
    catalog.add(case, clock=clock, ids=ids, created_by="test")
    return catalog


def _two_engine_registry(
    clock: FixedClock,
    ids: SequentialIdFactory,
    *,
    primary: bool = True,
    secondary_rate: tuple[int, int] = (0, 1_000_000),
):
    registry = build_stimulus_registry(clock=clock, ids=ids, include=("trex",) if primary else ())
    registry.register(
        approve(fx.secondary_trex(rate_pps=secondary_rate), clock=clock, ids=ids), site=None
    )
    return registry


def _stateful_case(*, rate_pps: int = 20000, **kw: Any) -> CaseModel:
    return _case(
        id="tcs_fallbackCase",
        requirements=[
            _req(
                id="req_stateful",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["traffic.stateful"],
                rate_pps=rate_pps,
                duration_seconds=120,
            )
        ],
        **kw,
    )


def test_needs_authoring_when_only_eligible_adapter_removed(make_resolver, clock, ids) -> None:
    """Acceptance 3: removing the only eligible adapter yields NEEDS_AUTHORING, no plan."""
    # br-precise-packet-craft has preferred=ostinato with no fallback.
    registry = build_stimulus_registry(
        clock=clock, ids=ids, include=("trex", "atomic-red-team", "caldera")
    )
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(registry=registry), "tcs_ipsMalformedHeader", rev)
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    unmet = res.unmet[0]
    assert unmet.requirement_id == "req_header_variation"
    assert unmet.binding_rule == "br-precise-packet-craft"
    assert any(c.adapter == "ostinato" and c.code == "not_registered" for c in unmet.rejected)


def test_fallback_used_and_recorded_when_preferred_removed(make_resolver, clock, ids) -> None:
    """Acceptance 3: removing a preferred engine with an approved fallback uses & records it."""
    catalog = _fallback_catalog(_stateful_case(), clock, ids)
    registry = _two_engine_registry(clock, ids, primary=False)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog, registry=registry), "tcs_fallbackCase", rev)
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.adapter.name == "trex-secondary"
    assert binding.preferred == "trex"
    assert binding.fallback_used is True
    assert any(c.adapter == "trex" and c.code == "not_registered" for c in binding.rejected)
    assert any("fell back" in r for r in binding.rationale)


def test_shipped_rules_declare_no_fallback_so_a_missing_engine_needs_authoring(
    make_resolver, clock, ids
) -> None:
    """No silent fallback: with TRex gone the pcap case is NEEDS_AUTHORING, even though
    Ostinato is registered and approved (it does not accept a PCAP and is never substituted)."""
    registry = build_stimulus_registry(
        clock=clock, ids=ids, include=("ostinato", "atomic-red-team", "caldera")
    )
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(registry=registry), "tcs_ipsPcapReplay", rev)
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    assert res.unmet[0].requirement_id == "req_pcap_replay"
    assert any(c.adapter == "trex" and c.code == "not_registered" for c in res.unmet[0].rejected)


# --- Acceptance 4: a topology lacking the role or inspection path is rejected -----------


def test_missing_role_rejected(make_resolver) -> None:
    """Acceptance 4: a topology without the required role is rejected with the reason."""
    # The EDR discovery case needs an 'endpoint'; the IPS topology has none.
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(), "tcs_edrDiscovery", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert res.plan is None
    rejection = next(r for r in res.rejections if r.code == "missing_role")
    assert "endpoint" in rejection.reason


def test_missing_inspection_path_rejected(make_resolver) -> None:
    """Acceptance 4: a topology missing the required inspection flow is rejected."""
    rev = fx.approved(fx.ips_topology().evolve(expected_flows=()))
    res = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert any(r.code == "missing_inspection_path" for r in res.rejections)


# --- Acceptance 5: authorized compatible override --------------------------------------


def test_override_outside_eligible_set_rejected(make_resolver, audit) -> None:
    """Acceptance 5: an override outside the eligible set is a REJECTED, audited resolution."""
    rev = fx.approved(fx.ips_topology())
    res = _resolve(
        make_resolver(audit=audit),
        "tcs_ipsPcapReplay",
        rev,
        overrides={"req_pcap_replay": "caldera"},
    )
    assert res.status is ResolutionStatus.REJECTED
    assert res.plan is None
    rejection = res.rejections[0]
    assert rejection.code == "override_not_eligible"
    assert rejection.details["requested"] == "caldera"
    assert rejection.details["eligible"] == ("trex",)
    events = audit.find(action="testcase.resolve")
    assert len(events) == 1
    assert events[0].details["rejections"] == ("override_not_eligible",)


def test_override_for_unknown_requirement_rejected(make_resolver, audit) -> None:
    """Fail closed: an override keyed by a non-requirement id is rejected, never ignored."""
    rev = fx.approved(fx.ips_topology())
    res = _resolve(
        make_resolver(audit=audit),
        "tcs_ipsPcapReplay",
        rev,
        overrides={"nonexistent": "caldera"},
    )
    assert res.status is ResolutionStatus.REJECTED
    assert res.plan is None
    rejection = res.rejections[0]
    assert rejection.code == "unknown_requirement_override"
    assert rejection.subject == "nonexistent"
    assert rejection.details["requirements"] == ("req_pcap_replay",)
    assert len(audit.find(action="testcase.resolve")) == 1


def test_valid_override_recorded_in_plan(make_resolver, clock, ids) -> None:
    """Acceptance 5: a valid override selects from the eligible set and is recorded."""
    catalog = _fallback_catalog(_stateful_case(), clock, ids)
    registry = _two_engine_registry(clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(
        make_resolver(catalog=catalog, registry=registry),
        "tcs_fallbackCase",
        rev,
        overrides={"req_stateful": "trex-secondary"},
    )
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.adapter.name == "trex-secondary"
    assert binding.override_used is True
    assert res.plan.uses_override is True
    assert any("override" in r for r in binding.rationale)


# --- Acceptance 6: approval-required plans; prohibited refused --------------------------


def test_approval_required_plan_is_flagged_with_decision(make_resolver, catalog) -> None:
    """Acceptance 6: a case whose safety class needs approval is flagged, decision attached."""
    tc = catalog.get("tcs_ngfwEnforcementBlock").test_case
    assert tc.safety_class is SafetyClass.CONTROLLED_VALIDATION
    rev = fx.approved(fx.ngfw_topology())
    plan = _resolve(make_resolver(), "tcs_ngfwEnforcementBlock", rev).plan
    assert plan.needs_approval is True
    assert isinstance(plan.approval_requirement, PolicyDecision)
    assert plan.approval_requirement.needs_approval is True
    assert isinstance(plan.safety_decision, PolicyDecision)
    assert plan.approval_requirement.required_approver_roles  # non-empty approver set


def test_prohibited_safety_class_refused_by_policy(make_resolver, clock, ids) -> None:
    """Acceptance 6: a prohibited test case is refused by the resolver's policy gate."""
    case = _case(
        id="tcs_prohibited",
        safety_class="prohibited",
        requirements=[
            _req(
                id="req",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["traffic.stateful"],
            )
        ],
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_prohibited", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert res.plan is None
    rejection = next(r for r in res.rejections if r.code == "safety_denied")
    assert isinstance(rejection.decision, PolicyDecision)
    assert rejection.decision.denied is True


# --- Egress note (T03 review nit 1) and fail-closed inputs ------------------------------


def test_broad_egress_allowance_surfaces_as_rejection_not_exception(make_resolver) -> None:
    """A policy egress denial is an explained rejection, never a raised exception."""
    # /16 passes T04 authoring (min /8) but fails the policy minimum (/24).
    broad = EgressPolicy(
        default_action="deny",
        allow=(
            EgressRule(
                id="eg1",
                destination="10.0.0.0/16",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                source_node="sink",
                justification="deliberately broad allowance to exercise the policy minimum",
            ),
        ),
    )
    rev = fx.approved(fx.ips_topology().evolve(egress=broad))
    res = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev)
    assert res.status is ResolutionStatus.REJECTED
    rejection = next(r for r in res.rejections if r.code == "egress_denied")
    assert isinstance(rejection.decision, PolicyDecision)


def test_unapproved_topology_is_rejected(make_resolver) -> None:
    """Fail closed (invariant 1): a draft (unapproved) topology does not resolve."""
    rev = fx.draft(fx.ips_topology())
    res = _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert any(r.code == "topology_not_approved" for r in res.rejections)


def test_resolve_emits_audit_event(make_resolver, audit) -> None:
    """Any resolution outcome emits a testcase.resolve audit event (CLAUDE.md audit rule)."""
    rev = fx.approved(fx.ips_topology())
    resolver = make_resolver(audit=audit)
    _resolve(resolver, "tcs_ipsBaselineHttp", rev)
    events = audit.find(action="testcase.resolve")
    assert len(events) == 1
    assert events[0].subject_id == "tcs_ipsBaselineHttp"


# --- Variant overrides are checked against adapter eligibility --------------------------


def _replay_case(**kw: Any) -> CaseModel:
    return _case(
        id="tcs_replayVariants",
        requirements=[
            _req(
                id="req_replay",
                input_kind="pcap",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["pcap.replay"],
                rate_pps=20000,
                duration_seconds=120,
            )
        ],
        **kw,
    )


def test_variant_rate_outside_preferred_range_falls_back(make_resolver, clock, ids) -> None:
    """A variant rate outside the preferred adapter's range uses the recorded fallback."""
    case = _stateful_case(
        rate_pps=500,
        variants=[
            {"id": "default", "title": "Default"},
            {"id": "fast", "title": "Fast", "rate_pps": 20000},
        ],
    )
    # The preferred engine is the narrow-range secondary; real TRex is the fallback.
    catalog = _fallback_catalog(case, clock, ids, preferred="trex-secondary", fallback="trex")
    registry = _two_engine_registry(clock, ids, secondary_rate=(0, 1000))
    rev = fx.approved(fx.ips_topology())
    resolver = make_resolver(catalog=catalog, registry=registry)
    base = _resolve(resolver, "tcs_fallbackCase", rev)
    assert base.plan.bindings[0].adapter.name == "trex-secondary"
    res = _resolve(resolver, "tcs_fallbackCase", rev, variant_id="fast")
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.adapter.name == "trex"
    assert binding.fallback_used is True
    assert binding.rate_ceiling_pps == 20000
    assert any(
        c.adapter == "trex-secondary" and c.code == "rate_unsupported" for c in binding.rejected
    )


def test_variant_rate_above_capacity_needs_authoring(make_resolver, clock, ids) -> None:
    """A variant rate above every candidate's capacity is NEEDS_AUTHORING naming the requirement."""
    case = _replay_case(
        variants=[
            {"id": "default", "title": "Default"},
            {"id": "huge", "title": "Huge", "rate_pps": 50_000_000},
        ]
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_replayVariants", rev, variant_id="huge")
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    unmet = res.unmet[0]
    assert unmet.requirement_id == "req_replay"
    codes = {c.adapter: c.code for c in unmet.rejected}
    assert codes["trex"] in {"rate_unsupported", "capacity_exceeded"}


def test_variant_duration_above_adapter_range_needs_authoring(make_resolver, clock, ids) -> None:
    """A variant duration beyond the preferred adapter's range is never bound to it."""
    case = _replay_case(
        variants=[
            {"id": "default", "title": "Default"},
            {"id": "long", "title": "Long", "duration_seconds": 100_000},
        ]
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_replayVariants", rev, variant_id="long")
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    assert res.unmet[0].requirement_id == "req_replay"
    assert all(c.code == "duration_unsupported" for c in res.unmet[0].rejected)


def test_unknown_variant_raises_stable_error(make_resolver) -> None:
    """An unknown variant id raises a CyberRangeError with a stable code."""
    rev = fx.approved(fx.ips_topology())
    with pytest.raises(NotFoundError) as info:
        _resolve(make_resolver(), "tcs_ipsBaselineHttp", rev, variant_id="nope")
    assert info.value.code == "variant_not_found"


# --- Gate ordering, topology problems and ineligible candidates -------------------------


def test_prohibited_refused_as_prohibited_even_with_unmet_requirement(
    make_resolver, clock, ids
) -> None:
    """The safety-class gate runs before binding: prohibited is never NEEDS_AUTHORING."""
    case = _case(
        id="tcs_prohibitedUnmet",
        safety_class="prohibited",
        requirements=[
            _req(
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["no_such_capability"],
            )
        ],
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_prohibitedUnmet", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert [r.code for r in res.rejections] == ["safety_denied"]
    assert res.rejections[0].decision.denied is True


def test_endpoint_target_not_range_owned_rejected(make_resolver) -> None:
    """An endpoint requirement against a node not flagged range_owned is rejected."""
    topo = fx.edr_topology()
    topo = topo.evolve(
        nodes=tuple(
            n.evolve(range_owned=False) if n.role is NodeRole.ENDPOINT else n for n in topo.nodes
        )
    )
    res = _resolve(make_resolver(), "tcs_edrDiscovery", fx.approved(topo))
    assert res.status is ResolutionStatus.REJECTED
    assert any(r.code == "target_not_range_owned" for r in res.rejections)


def test_unapproved_image_makes_topology_invalid(make_resolver, clock, ids, engine) -> None:
    """A topology that fails T04 validation is rejected as topology_invalid."""
    rev = fx.approved(fx.ips_topology())
    resolver = StimulusResolver(
        catalog=fx_default_catalog(clock, ids),
        registry=build_stimulus_registry(clock=clock, ids=ids),
        policy=engine,
        clock=clock,
        ids=ids,
        approvals=StaticApprovalLookup(),  # nothing approved
    )
    res = _resolve(resolver, "tcs_ipsBaselineHttp", rev)
    assert res.status is ResolutionStatus.REJECTED
    assert any(r.code == "topology_invalid" for r in res.rejections)


def test_missing_approvals_lookup_fails_closed(clock, ids, engine) -> None:
    """With no approvals lookup supplied validation still runs and nothing is approved."""
    resolver = StimulusResolver(
        catalog=fx_default_catalog(clock, ids),
        registry=build_stimulus_registry(clock=clock, ids=ids),
        policy=engine,
        clock=clock,
        ids=ids,
    )
    res = _resolve(resolver, "tcs_ipsBaselineHttp", fx.approved(fx.ips_topology()))
    assert res.status is ResolutionStatus.REJECTED
    assert any(r.code == "topology_invalid" for r in res.rejections)


def test_registered_but_ineligible_candidate_is_rejected_with_reason(
    make_resolver, clock, ids
) -> None:
    """A registered adapter lacking a required capability is not used and names why."""
    case = _case(
        id="tcs_needsStateful",
        requirements=[
            _req(
                id="req_stateful",
                input_kind="crafted_stream",
                source_role="generator",
                destination_role="traffic_sink",
                require_inspection=True,
                capabilities=["packet.craft", "traffic.stateful"],
            )
        ],
    )
    catalog = _catalog_with(case, clock, ids)
    rev = fx.approved(fx.ips_topology())
    res = _resolve(make_resolver(catalog=catalog), "tcs_needsStateful", rev)
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    unmet = res.unmet[0]
    assert unmet.requirement_id == "req_stateful"
    assert any(c.code == "capability_missing" for c in unmet.rejected)


def test_externally_connected_topology_is_not_range_isolated() -> None:
    """range_isolated is derived from the topology: an egress allowance means not isolated."""
    topo = fx.ips_topology()
    assert StimulusResolver._range_isolated(topo) is True
    allow = EgressPolicy(
        allow=(
            EgressRule(
                id="eg1",
                destination="10.0.0.0/24",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                source_node="sink",
                justification="narrow allowance used to check isolation derivation",
            ),
        )
    )
    assert StimulusResolver._range_isolated(topo.evolve(egress=allow)) is False


# --- Safety subject hash binds to the final plan; range_isolated is derived -------------


class _SpyPolicy:
    """Delegates to a real PolicyEngine and records every SafetyContext it evaluates."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.contexts: list[Any] = []

    def evaluate_safety(self, context, approvals, **kw):
        self.contexts.append(context)
        return self._inner.evaluate_safety(context, approvals, **kw)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


def _spy_resolver(clock, ids, engine, spy_cls=_SpyPolicy):
    spy = spy_cls(engine)
    resolver = StimulusResolver(
        catalog=fx_default_catalog(clock, ids),
        registry=build_stimulus_registry(clock=clock, ids=ids),
        policy=spy,
        clock=clock,
        ids=ids,
        approvals=fx.lookup(),
    )
    return resolver, spy


def _shipped_ids() -> list[str]:
    from cyberrange.domain import FixedClock as _Clock
    from cyberrange.testcases import load_default_catalog

    cat = load_default_catalog(clock=_Clock(DEFAULT_EPOCH), ids=SequentialIdFactory())
    return sorted(r.test_case_id for r in cat.latest())


@pytest.mark.parametrize("case_id", _shipped_ids())
def test_safety_subject_hash_equals_final_plan_hash(clock, ids, engine, case_id) -> None:
    """The hash the safety decision/approval binds to is exactly the final plan's hash."""
    resolver, spy = _spy_resolver(clock, ids, engine)
    tc = resolver._catalog.get(case_id).test_case
    rev = fx.approved(fx.topology_for_case(tc))
    res = _resolve(resolver, case_id, rev)
    assert res.status is ResolutionStatus.RESOLVED
    assert len(spy.contexts) == 1
    assert spy.contexts[0].subject_hash == res.plan.compute_hash()
    assert spy.contexts[0].subject_id == res.plan.id
    assert spy.contexts[0].range_isolated is True


def test_egress_allowing_topology_is_not_range_isolated_in_safety_context(
    clock, ids, engine
) -> None:
    """The SafetyContext carries range_isolated=False and policy refuses the plan."""
    allow = EgressPolicy(
        allow=(
            EgressRule(
                id="eg1",
                destination="10.0.0.0/24",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                source_node="sink",
                justification="narrow allowance used to check isolation derivation",
            ),
        )
    )
    resolver, spy = _spy_resolver(clock, ids, engine)
    rev = fx.approved(fx.ips_topology().evolve(egress=allow))
    res = _resolve(resolver, "tcs_ipsBaselineHttp", rev)
    assert len(spy.contexts) == 1
    assert spy.contexts[0].range_isolated is False
    assert res.status is ResolutionStatus.REJECTED
    rejection = next(r for r in res.rejections if r.code == "safety_denied")
    assert "isolated" in rejection.reason
