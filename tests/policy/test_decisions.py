"""Acceptance 6: decisions carry reasons, rule IDs and the bundle version/hash, and are
deterministic (identical input gives an identical decision)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    AuditOutcome,
    EgressRule,
    FixedClock,
    QuotaRequest,
    RecordingAuditSink,
    Role,
    SafetyClass,
    SequentialIdFactory,
)
from cyberrange.policy import (
    Action,
    DecisionKind,
    Effect,
    EgressContext,
    EgressRequest,
    PolicyDecision,
    PolicyEngine,
    SafetyContext,
    decision_audit_event,
    default_bundle_text,
    load_bundle,
)

from .conftest import INSIDE, TENANT, make_principal, make_reservation, make_resource

HASH = "sha256:" + "e" * 64


def all_kinds(engine: PolicyEngine) -> list[PolicyDecision]:
    trainee = make_principal("alice", Role.TRAINEE)
    reservation = make_reservation(grants=(("alice", Role.TRAINEE),))
    rule = EgressRule(
        id="r", destination="198.51.100.0/24", protocol="tcp", ports=(443,), justification="x"
    )
    egress_ctx = EgressContext(tenant=TENANT, approved=(rule,))
    safety = SafetyContext(
        subject_type="stimulus_plan",
        subject_id="spl_1",
        subject_hash=HASH,
        tenant=TENANT,
        safety_class=SafetyClass.STANDARD_TRAINING,
        requested_by="alice",
        range_isolated=True,
        rate_pps=10,
    )
    return [
        engine.authorize(trainee, Action.RANGE_CONNECT, make_resource(reservation), at=INSIDE),
        engine.authorize(trainee, Action.RANGE_RECONCILE, make_resource(reservation), at=INSIDE),
        engine.evaluate_safety(safety, at=INSIDE),
        engine.evaluate_safety(safety.evolve(safety_class=SafetyClass.PROHIBITED), at=INSIDE),
        engine.evaluate_egress(
            EgressRequest(tenant=TENANT, destination="198.51.100.0/24", protocol="tcp", port=443),
            egress_ctx,
        ),
        engine.evaluate_egress(
            EgressRequest(tenant=TENANT, destination="0.0.0.0/0", protocol="tcp", port=443),
            egress_ctx,
        ),
        engine.evaluate_quota(
            make_principal("tom", Role.TRAINER), QuotaRequest(vcpu=1), tenant=TENANT
        ),
    ]


def test_every_decision_is_explained_and_versioned(engine: PolicyEngine) -> None:
    decisions = all_kinds(engine)
    assert {d.kind for d in decisions} == {
        DecisionKind.AUTHORIZATION,
        DecisionKind.SAFETY,
        DecisionKind.EGRESS,
        DecisionKind.QUOTA,
    }
    assert {d.effect for d in decisions} == set(Effect)
    for decision in decisions:
        assert decision.reasons and all(decision.reasons)
        assert decision.rule_ids
        assert decision.policy.version == "2026.11.0"
        assert decision.policy.content_hash == engine.bundle.compute_hash()
        assert decision.input_hash.startswith("sha256:")


def test_identical_input_gives_identical_decision() -> None:
    first = all_kinds(PolicyEngine(load_bundle(default_bundle_text())))
    second = all_kinds(PolicyEngine(load_bundle(default_bundle_text())))
    assert first == second
    assert [d.compute_hash() for d in first] == [d.compute_hash() for d in second]


def test_different_input_changes_input_hash(engine: PolicyEngine) -> None:
    trainee = make_principal("alice", Role.TRAINEE)
    resource = make_resource(make_reservation(grants=(("alice", Role.TRAINEE),)))
    a = engine.authorize(trainee, Action.RANGE_CONNECT, resource, at=INSIDE)
    b = engine.authorize(trainee, Action.RANGE_CONNECT, resource, at=INSIDE + timedelta(1))
    assert a.input_hash != b.input_hash


def test_bundle_version_is_stamped() -> None:
    text = default_bundle_text().replace('version: "2026.11.0"', 'version: "2026.12.0"')
    engine = PolicyEngine(load_bundle(text))
    for decision in all_kinds(engine):
        assert decision.policy.version == "2026.12.0"


def test_decision_is_frozen(engine: PolicyEngine) -> None:
    decision = all_kinds(engine)[0]
    with pytest.raises(Exception):  # noqa: B017 - pydantic frozen error
        decision.effect = Effect.DENY  # type: ignore[misc]


def test_decision_audit_event(engine: PolicyEngine) -> None:
    denied = all_kinds(engine)[1]
    sink = RecordingAuditSink()
    sink.emit(
        decision_audit_event(
            denied,
            clock=FixedClock(DEFAULT_EPOCH),
            ids=SequentialIdFactory(),
            actor="alice",
            tenant=TENANT,
            correlation_id="cor_1",
        )
    )
    (event,) = sink.events
    assert event.action == "policy.authorization"
    assert event.outcome is AuditOutcome.DENIED
    assert tuple(event.details["rule_ids"]) == denied.rule_ids
    assert event.details["policy_hash"] == engine.ref.content_hash
