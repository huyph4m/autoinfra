"""Control-class, target-OS and volume compatibility in the resolver (T25; plan 6.2 step 2).

Acceptance 1: an IDS or NGFW case on an IPS-only topology (and vice versa) is rejected with
``control_class_mismatch``; compatible pairs still resolve.
Acceptance 2: a Windows-only requirement on a Linux-only target set is rejected with
``target_os_mismatch`` before any run.
Acceptance 3: an over-volume binding never reaches a plan; it falls through or is
NEEDS_AUTHORING.
"""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.domain import ControlClass
from cyberrange.testcases import (
    BindingPredicate,
    BindingRule,
    ResolutionStatus,
    ResolveRequest,
)
from cyberrange.testcases import TestCase as CaseModel
from cyberrange.testcases import TestCaseCatalog as Catalog
from cyberrange.testcases.fixtures import approve, build_stimulus_registry

from . import _fixtures as fx


def _resolve(resolver, case_id, topology, **kw):
    return resolver.resolve(
        ResolveRequest(
            test_case_id=case_id,
            topology_revision=fx.approved(topology),
            requested_by="evaluator",
            **kw,
        )
    )


def _codes(resolution) -> list[str]:
    return [r.code for r in resolution.rejections]


# --- Acceptance 1: control class ---------------------------------------------------------

CASE_FOR = {
    ControlClass.IPS: "tcs_ipsBaselineHttp",
    ControlClass.IDS: "tcs_idsBaselineVisibility",
    ControlClass.FIREWALL_NGFW: "tcs_ngfwAppidMix",
    ControlClass.DATABASE_FIREWALL: "tcs_dbfwBaselineSql",
    ControlClass.EDR: "tcs_edrDiscovery",
}
TOPOLOGY_FOR = {
    ControlClass.IPS: fx.ips_topology,
    ControlClass.IDS: fx.ids_topology,
    ControlClass.FIREWALL_NGFW: fx.ngfw_topology,
    ControlClass.DATABASE_FIREWALL: fx.dbfw_topology,
    ControlClass.EDR: fx.edr_topology,
}


@pytest.mark.parametrize("case_class", list(ControlClass), ids=lambda c: c.value)
@pytest.mark.parametrize("topology_class", list(ControlClass), ids=lambda c: f"on-{c.value}")
def test_every_case_class_and_topology_class_pair(
    make_resolver, case_class: ControlClass, topology_class: ControlClass
) -> None:
    """Only a case on a topology of its own control class resolves; any other pair is
    rejected with control_class_mismatch naming the required and present classes."""
    res = _resolve(make_resolver(), CASE_FOR[case_class], TOPOLOGY_FOR[topology_class]())
    if case_class is topology_class:
        assert res.status is ResolutionStatus.RESOLVED
        assert any("control class" in line for line in res.plan.bindings[0].rationale)
    else:
        assert res.status is ResolutionStatus.REJECTED
        assert res.plan is None
        mismatch = next(r for r in res.rejections if r.code == "control_class_mismatch")
        assert mismatch.details["required"] == case_class.value
        assert topology_class.value in mismatch.details["present"]


def test_ids_and_ngfw_cases_are_rejected_on_an_ips_range(make_resolver) -> None:
    for case_id in ("tcs_idsScanDetection", "tcs_ngfwEnforcementBlock"):
        res = _resolve(make_resolver(), case_id, fx.ips_topology())
        assert res.status is ResolutionStatus.REJECTED, case_id
        assert "control_class_mismatch" in _codes(res)


def test_topology_with_no_control_node_is_rejected(make_resolver) -> None:
    """Fail closed: unknown control class is never a default allow."""
    base = fx.ips_topology()
    nodes = tuple(n.evolve(control_class=None) for n in base.nodes)
    res = _resolve(make_resolver(), "tcs_ipsBaselineHttp", base.evolve(nodes=nodes))
    assert res.status is ResolutionStatus.REJECTED
    mismatch = next(r for r in res.rejections if r.code == "control_class_mismatch")
    assert mismatch.details["present"] == ()


def test_inspection_node_must_be_of_the_case_control_class(make_resolver) -> None:
    """A topology that merely contains an IPS node somewhere does not qualify when the node
    that inspects the case's flow is a different control."""
    base = fx.ips_topology()
    nodes = tuple(
        n.evolve(control_class=ControlClass.FIREWALL_NGFW)
        if n.id == "dut"
        else n.evolve(control_class=ControlClass.IPS)
        if n.id == "sensor"
        else n
        for n in base.nodes
    )
    res = _resolve(make_resolver(), "tcs_ipsBaselineHttp", base.evolve(nodes=nodes))
    assert res.status is ResolutionStatus.REJECTED
    mismatch = next(r for r in res.rejections if r.code == "control_class_mismatch")
    assert mismatch.details["inspection_node"] == "dut"
    assert mismatch.details["present"] == ("firewall_ngfw",)


# --- Acceptance 2: target OS --------------------------------------------------------------


def _edr_with_os(*systems: str | None):
    base = fx.edr_topology()
    by_id = dict(zip(("ep1", "ep2"), systems, strict=True))
    nodes = tuple(n.evolve(os=by_id[n.id]) if n.id in by_id else n for n in base.nodes)
    return base.evolve(nodes=nodes)


def test_windows_only_case_is_rejected_on_linux_only_targets(make_resolver) -> None:
    res = _resolve(make_resolver(), "tcs_edrPersistence", _edr_with_os("linux", "linux"))
    assert res.status is ResolutionStatus.REJECTED
    assert res.plan is None
    mismatch = next(r for r in res.rejections if r.code == "target_os_mismatch")
    assert mismatch.details["required"] == ("windows",)
    assert mismatch.details["present"] == ("linux",)


def test_target_with_unknown_os_never_satisfies_an_os_requirement(make_resolver) -> None:
    res = _resolve(make_resolver(), "tcs_edrPersistence", _edr_with_os(None, None))
    assert res.status is ResolutionStatus.REJECTED
    mismatch = next(r for r in res.rejections if r.code == "target_os_mismatch")
    assert mismatch.details["present"] == ("unknown",)


def test_mixed_os_targets_resolve_and_bind_only_the_matching_node(make_resolver) -> None:
    res = _resolve(make_resolver(), "tcs_edrPersistence", _edr_with_os("windows", "linux"))
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.destination_nodes == ("ep1",)
    assert any("target OS windows satisfied by node(s) ep1" in r for r in binding.rationale)


def test_os_agnostic_requirement_binds_every_target(make_resolver) -> None:
    res = _resolve(make_resolver(), "tcs_edrDiscovery", _edr_with_os("windows", "linux"))
    assert res.status is ResolutionStatus.RESOLVED
    assert res.plan.bindings[0].destination_nodes == ("ep1", "ep2")


# --- Acceptance 3: implied volume ---------------------------------------------------------


def _traffic_case(*, rate_pps: int, duration_seconds: int, **req: Any) -> CaseModel:
    return CaseModel.parse(
        {
            "id": "tcs_volumeCase",
            "title": "Volume",
            "objective": "o",
            "scenario_family": "ips_ngfw",
            "control_class": "ips",
            "safety_class": "standard_training",
            "requirements": [
                {
                    "id": "req_volume",
                    "input_kind": "traffic_profile",
                    "source_role": "generator",
                    "destination_role": "traffic_sink",
                    "require_inspection": True,
                    "capabilities": ["traffic.stateful"],
                    "rate_pps": rate_pps,
                    "duration_seconds": duration_seconds,
                    **req,
                }
            ],
            "variants": [{"id": "default", "title": "Default"}],
        }
    )


def _catalog(case: CaseModel, clock, ids, *, preferred: str, fallbacks: tuple[str, ...] = ()):
    rule = BindingRule(
        id="br-test-volume",
        predicate=BindingPredicate(input_kind="traffic_profile"),
        preferred=preferred,
        fallbacks=fallbacks,
    )
    catalog = Catalog(binding_rules=[rule])
    catalog.add(case, clock=clock, ids=ids, created_by="test")
    return catalog


def _registry(clock, ids, *, secondary_ceiling: int | None = None):
    registry = build_stimulus_registry(clock=clock, ids=ids, include=("trex",))
    if secondary_ceiling is not None:
        registry.register(
            approve(fx.secondary_trex(max_volume_bytes=secondary_ceiling), clock=clock, ids=ids),
            site=None,
        )
    return registry


def test_volume_within_the_adapter_ceiling_resolves(make_resolver, clock, ids) -> None:
    case = _traffic_case(rate_pps=20000, duration_seconds=120)  # 3.6e9 < TRex 1e10
    resolver = make_resolver(catalog=_catalog(case, clock, ids, preferred="trex"))
    res = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    assert res.status is ResolutionStatus.RESOLVED


def test_over_volume_binding_is_needs_authoring_never_a_plan(make_resolver, clock, ids) -> None:
    case = _traffic_case(rate_pps=100_000, duration_seconds=1000)  # 1.5e11 > 1e10
    resolver = make_resolver(catalog=_catalog(case, clock, ids, preferred="trex"))
    res = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    (unmet,) = res.unmet
    (rejected,) = unmet.rejected
    assert rejected.code == "volume_exceeded"
    assert "150000000000" in rejected.reason


def test_tool_type_without_a_volume_model_fails_closed(
    make_resolver, clock, ids, monkeypatch
) -> None:
    from cyberrange.testcases import volume

    monkeypatch.delitem(volume.VOLUME_MODELS, "traffic_generator")
    case = _traffic_case(rate_pps=1000, duration_seconds=60)
    resolver = make_resolver(catalog=_catalog(case, clock, ids, preferred="trex"))
    res = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.plan is None
    assert res.unmet[0].rejected[0].code == "volume_unverifiable"


def test_requested_volume_budget_below_the_implied_volume_is_rejected(
    make_resolver, clock, ids
) -> None:
    case = _traffic_case(rate_pps=1000, duration_seconds=60, volume_bytes=1_000_000)  # 9e7
    resolver = make_resolver(catalog=_catalog(case, clock, ids, preferred="trex"))
    res = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    assert res.status is ResolutionStatus.NEEDS_AUTHORING
    assert res.unmet[0].rejected[0].code == "volume_exceeded"


def test_over_volume_preferred_engine_falls_through_to_the_next_candidate(
    make_resolver, clock, ids
) -> None:
    case = _traffic_case(rate_pps=20000, duration_seconds=120)  # 3.6e9
    catalog = _catalog(case, clock, ids, preferred="trex-secondary", fallbacks=("trex",))
    resolver = make_resolver(
        catalog=catalog, registry=_registry(clock, ids, secondary_ceiling=1_000_000_000)
    )
    res = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    assert res.status is ResolutionStatus.RESOLVED
    binding = res.plan.bindings[0]
    assert binding.adapter.name == "trex"
    assert binding.fallback_used is True
    assert any(
        c.adapter == "trex-secondary" and c.code == "volume_exceeded" for c in binding.rejected
    )


def test_volume_uses_the_variant_duration(make_resolver, clock, ids) -> None:
    """The engine runs for the plan's stimulus window, so a longer variant can exceed it."""
    case = CaseModel.parse(
        {
            **_traffic_case(rate_pps=20000, duration_seconds=120).model_dump(mode="json"),
            "variants": [
                {"id": "default", "title": "Default"},
                {"id": "long", "title": "Long", "duration_seconds": 600},  # 1.8e10
            ],
        }
    )
    resolver = make_resolver(catalog=_catalog(case, clock, ids, preferred="trex"))
    ok = _resolve(resolver, "tcs_volumeCase", fx.ips_topology())
    long = _resolve(resolver, "tcs_volumeCase", fx.ips_topology(), variant_id="long")
    assert ok.status is ResolutionStatus.RESOLVED
    assert long.status is ResolutionStatus.NEEDS_AUTHORING


def test_every_shipped_case_still_passes_the_volume_check(make_resolver, catalog) -> None:
    for revision in catalog.latest():
        case = revision.test_case
        res = _resolve(make_resolver(), case.id, fx.topology_for_case(case))
        for unmet in res.unmet:
            assert all(c.code != "volume_exceeded" for c in unmet.rejected), case.id
