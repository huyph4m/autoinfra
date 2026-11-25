"""Catalog and mapping model validation (plan §6.1).

These models are intent and metadata only: a requirement names roles, protocols, capability
tags, ATT&CK technique IDs and profile references — never a tool, payload or command.

``TestCase`` is imported as ``CaseModel`` so pytest does not try to collect the domain
model as a test class.
"""

from __future__ import annotations

from typing import Any

import pydantic
import pytest

from cyberrange.adapters import InputKind
from cyberrange.domain import (
    ControlClass,
    DomainValidationError,
    NodeRole,
    NotFoundError,
    SafetyClass,
    TransportProtocol,
)
from cyberrange.testcases import BindingPredicate, BindingRule, StimulusRequirement
from cyberrange.testcases import TestCase as CaseModel


def _requirement_data(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "req",
        "input_kind": "traffic_profile",
        "source_role": "generator",
        "destination_role": "traffic_sink",
    }
    data.update(kw)
    return data


def _test_case_data(**kw: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "tcs_x",
        "title": "X",
        "objective": "o",
        "scenario_family": "ips_ngfw",
        "control_class": "ips",
        "safety_class": "standard_training",
        "requirements": [_requirement_data()],
        "variants": [{"id": "default", "title": "Default"}],
    }
    data.update(kw)
    return data


def test_requirement_rejects_unsorted_capability_tags() -> None:
    with pytest.raises(DomainValidationError):
        StimulusRequirement.parse(
            {
                "id": "req",
                "input_kind": "traffic_profile",
                "capabilities": ["stateful", "high_rate"],
            }
        )


def test_requirement_rejects_duplicate_tags() -> None:
    with pytest.raises(DomainValidationError):
        StimulusRequirement.parse(
            {"id": "req", "input_kind": "pcap", "capabilities": ["replay", "replay"]}
        )


def test_requirement_rejects_bad_technique_id() -> None:
    with pytest.raises(DomainValidationError):
        StimulusRequirement.parse(
            {"id": "req", "input_kind": "attack_technique", "technique_ids": ["notatech"]}
        )


def test_requirement_is_endpoint_flag() -> None:
    assert StimulusRequirement.parse(_requirement_data(input_kind="endpoint_action")).is_endpoint
    assert StimulusRequirement.parse(_requirement_data(input_kind="adversary_profile")).is_endpoint
    assert not StimulusRequirement.parse(
        _requirement_data(input_kind="traffic_profile")
    ).is_endpoint


def test_requirement_is_frozen() -> None:
    req = StimulusRequirement.parse(_requirement_data())
    with pytest.raises(pydantic.ValidationError):
        req.protocol = TransportProtocol.UDP  # type: ignore[misc]


def test_test_case_required_roles_sorted_and_deduplicated() -> None:
    tc = CaseModel.parse(_test_case_data())
    assert tc.required_roles == (NodeRole.GENERATOR, NodeRole.TRAFFIC_SINK)


def test_test_case_rejects_duplicate_requirement_ids() -> None:
    with pytest.raises(DomainValidationError):
        CaseModel.parse(
            _test_case_data(requirements=[_requirement_data(id="dup"), _requirement_data(id="dup")])
        )


def test_test_case_rejects_duplicate_variant_ids() -> None:
    with pytest.raises(DomainValidationError):
        CaseModel.parse(
            _test_case_data(
                variants=[{"id": "default", "title": "A"}, {"id": "default", "title": "B"}]
            )
        )


def test_test_case_requires_at_least_one_requirement_and_variant() -> None:
    with pytest.raises(DomainValidationError):
        CaseModel.parse(_test_case_data(requirements=[]))
    with pytest.raises(DomainValidationError):
        CaseModel.parse(_test_case_data(variants=[]))


def test_test_case_variant_lookup() -> None:
    tc = CaseModel.parse(
        _test_case_data(
            variants=[
                {"id": "default", "title": "Default"},
                {"id": "peak", "title": "Peak", "rate_pps": 80000},
            ]
        )
    )
    assert tc.default_variant.id == "default"
    assert tc.variant("peak").rate_pps == 80000
    with pytest.raises(NotFoundError) as info:
        tc.variant("missing")
    assert info.value.code == "variant_not_found"


def test_test_case_accepts_every_safety_class_including_prohibited() -> None:
    # The model itself does not gate safety class; the catalog loader (authored content)
    # and the resolver's policy gate do. An in-memory prohibited case is constructible.
    tc = CaseModel.parse(_test_case_data(safety_class="prohibited"))
    assert tc.safety_class is SafetyClass.PROHIBITED


def test_binding_rule_rejects_preferred_in_fallbacks() -> None:
    with pytest.raises(DomainValidationError):
        BindingRule.parse(
            {
                "id": "br",
                "predicate": {"input_kind": "traffic_profile"},
                "preferred": "trex-traffic",
                "fallbacks": ["trex-traffic"],
            }
        )


def test_binding_rule_candidates_are_preferred_then_fallbacks() -> None:
    rule = BindingRule(
        id="br",
        predicate=BindingPredicate(input_kind=InputKind.TRAFFIC_PROFILE),
        preferred="trex-traffic",
        fallbacks=("ostinato",),
    )
    assert rule.candidates == ("trex-traffic", "ostinato")


def test_binding_predicate_matches_on_input_kind_and_capabilities() -> None:
    req_data = _requirement_data(input_kind="crafted_stream", capabilities=["packet_craft"])
    req = StimulusRequirement.parse(req_data)
    tc = CaseModel.parse(_test_case_data(requirements=[req_data]))
    assert BindingPredicate(input_kind=InputKind.CRAFTED_STREAM).matches(req, tc)
    assert not BindingPredicate(input_kind=InputKind.TRAFFIC_PROFILE).matches(req, tc)
    # a predicate capability must be among the requirement's capabilities
    assert BindingPredicate(capabilities=("packet_craft",)).matches(req, tc)
    assert not BindingPredicate(capabilities=("replay",)).matches(req, tc)


def test_binding_predicate_matches_on_control_class_and_family() -> None:
    req = StimulusRequirement.parse(_requirement_data())
    tc = CaseModel.parse(_test_case_data(control_class="ips", scenario_family="ips_ngfw"))
    assert BindingPredicate(control_class=ControlClass.IPS).matches(req, tc)
    assert not BindingPredicate(control_class=ControlClass.EDR).matches(req, tc)
    assert BindingPredicate(scenario_family="ips_ngfw").matches(req, tc)
    assert not BindingPredicate(scenario_family="edr").matches(req, tc)
