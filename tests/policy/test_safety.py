"""Acceptance 3: each safety class enforces exactly its plan §11 rule."""

from __future__ import annotations

import itertools
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    DomainValidationError,
    PolicyDeniedError,
    Role,
    SafetyClass,
)
from cyberrange.policy import (
    SAFETY_FLOORS,
    Approval,
    ApprovalService,
    Effect,
    PolicyEngine,
    SafetyContext,
)

from .conftest import TENANT, make_principal

SUBJECT = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
CHARTER = "sha256:" + "c" * 64
MATRIX = "sha256:" + "d" * 64
NOW = DEFAULT_EPOCH + timedelta(hours=1)

_counter = itertools.count(1)


def approval(role: Role, approver: str | None = None, **overrides: Any) -> Approval:
    n = next(_counter)
    data: dict[str, Any] = {
        "id": f"apr_{n:06d}",
        "request_id": "apq_000001",
        "tenant": TENANT,
        "approver": approver or f"approver-{role.value}",
        "approver_role": role,
        "subject_hash": SUBJECT,
        "decided_at": NOW - timedelta(minutes=5),
        "expires_at": NOW + timedelta(hours=1),
    }
    data.update(overrides)
    return Approval(**data)


def ctx(safety_class: SafetyClass, **overrides: Any) -> SafetyContext:
    full: dict[str, Any] = {
        "subject_type": "stimulus_plan",
        "subject_id": "spl_1",
        "subject_hash": SUBJECT,
        "tenant": TENANT,
        "safety_class": safety_class,
        "requested_by": "requester",
    }
    if safety_class is SafetyClass.STANDARD_TRAINING:
        full |= {"range_isolated": True, "rate_pps": 1000}
    if safety_class is SafetyClass.CONTROLLED_VALIDATION:
        full |= {"targets": ("web-1",), "duration_seconds": 600}
    if safety_class is SafetyClass.LIVE_FIRE_POC:
        full |= {
            "targets": ("enclave-web",),
            "duration_seconds": 3600,
            "charter_hash": CHARTER,
            "charter_approved": True,
            "route_matrix_hash": MATRIX,
            "route_matrix_approved": True,
            "stop_authority": "poc-lead",
            "active_operator": "ops-1",
        }
    full.update(overrides)
    return SafetyContext(**full)


EXACT_ROLES = {
    SafetyClass.STANDARD_TRAINING: (Role.TEMPLATE_OWNER,),
    SafetyClass.CONTROLLED_VALIDATION: (Role.RANGE_OPERATOR, Role.TEST_OWNER),
    SafetyClass.LIVE_FIRE_POC: (Role.NETWORK_APPROVER, Role.SECURITY_APPROVER),
}

PRECONDITIONS = {
    SafetyClass.STANDARD_TRAINING: [
        ({"range_isolated": False}, "safety.standard_training.isolated_range"),
        ({"rate_pps": None}, "safety.standard_training.normal_rate_limits"),
        ({"rate_pps": 100_001}, "safety.standard_training.rate_limit"),
    ],
    SafetyClass.CONTROLLED_VALIDATION: [
        ({"targets": ()}, "safety.controlled_validation.named_target"),
        ({"duration_seconds": None}, "safety.controlled_validation.bounded_duration"),
        ({"duration_seconds": 14_401}, "safety.controlled_validation.duration_limit"),
    ],
    SafetyClass.LIVE_FIRE_POC: [
        ({"charter_hash": None, "charter_approved": False}, "safety.live_fire_poc.poc_charter"),
        ({"charter_approved": False}, "safety.live_fire_poc.poc_charter"),
        ({"route_matrix_hash": None}, "safety.live_fire_poc.route_matrix"),
        ({"route_matrix_approved": False}, "safety.live_fire_poc.route_matrix"),
        ({"stop_authority": None}, "safety.live_fire_poc.stop_authority"),
        ({"active_operator": None}, "safety.live_fire_poc.operator_visibility"),
        ({"targets": ()}, "safety.live_fire_poc.named_target"),
        ({"duration_seconds": None}, "safety.live_fire_poc.bounded_duration"),
    ],
}


@pytest.mark.parametrize("safety_class", list(EXACT_ROLES))
def test_exact_roles_approve(engine: PolicyEngine, safety_class: SafetyClass) -> None:
    roles = EXACT_ROLES[safety_class]
    assert engine.required_approver_roles(safety_class) == roles
    decision = engine.evaluate_safety(ctx(safety_class), [approval(r) for r in roles], at=NOW)
    assert decision.effect is Effect.ALLOW, decision.reasons
    assert decision.rule_ids[0] == f"safety.{safety_class.value}"


@pytest.mark.parametrize("safety_class", list(EXACT_ROLES))
def test_each_missing_role_is_reported(engine: PolicyEngine, safety_class: SafetyClass) -> None:
    roles = EXACT_ROLES[safety_class]
    for missing in roles:
        given = [approval(r) for r in roles if r is not missing]
        decision = engine.evaluate_safety(ctx(safety_class), given, at=NOW)
        assert decision.effect is Effect.APPROVAL_REQUIRED
        assert decision.required_approver_roles == (missing,)
    none = engine.evaluate_safety(ctx(safety_class), [], at=NOW)
    assert none.required_approver_roles == roles


@pytest.mark.parametrize("safety_class", list(EXACT_ROLES))
def test_other_roles_do_not_substitute(engine: PolicyEngine, safety_class: SafetyClass) -> None:
    """Every approver role outside the class's set, together, still does not approve."""
    others = [r for r in Role if r not in EXACT_ROLES[safety_class]]
    decision = engine.evaluate_safety(ctx(safety_class), [approval(r) for r in others], at=NOW)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert decision.required_approver_roles == EXACT_ROLES[safety_class]
    assert "approval.wrong_role" in decision.rule_ids


@pytest.mark.parametrize(
    ("safety_class", "change", "rule_id"),
    [(c, ch, rid) for c, items in PRECONDITIONS.items() for ch, rid in items],
)
def test_preconditions_deny_even_with_approvals(
    engine: PolicyEngine, safety_class: SafetyClass, change: dict[str, Any], rule_id: str
) -> None:
    approvals = [approval(r) for r in EXACT_ROLES[safety_class]]
    decision = engine.evaluate_safety(ctx(safety_class, **change), approvals, at=NOW)
    assert decision.effect is Effect.DENY
    assert rule_id in decision.rule_ids


def test_standard_training_needs_no_target_or_charter(engine: PolicyEngine) -> None:
    """Exactly its rule: standard training is not burdened with higher-class demands."""
    context = ctx(SafetyClass.STANDARD_TRAINING)
    assert context.targets == () and context.duration_seconds is None
    assert context.charter_hash is None and context.stop_authority is None
    decision = engine.evaluate_safety(context, [approval(Role.TEMPLATE_OWNER)], at=NOW)
    assert decision.allowed


def test_controlled_validation_needs_no_charter(engine: PolicyEngine) -> None:
    approvals = [approval(r) for r in EXACT_ROLES[SafetyClass.CONTROLLED_VALIDATION]]
    decision = engine.evaluate_safety(ctx(SafetyClass.CONTROLLED_VALIDATION), approvals, at=NOW)
    assert decision.allowed


def test_same_person_cannot_fill_two_roles(engine: PolicyEngine) -> None:
    approvals = [
        approval(Role.SECURITY_APPROVER, approver="pat"),
        approval(Role.NETWORK_APPROVER, approver="pat"),
    ]
    decision = engine.evaluate_safety(ctx(SafetyClass.LIVE_FIRE_POC), approvals, at=NOW)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert len(decision.required_approver_roles) == 1
    assert "approval.duplicate_approver" in decision.rule_ids


def test_distinct_approver_assignment_finds_a_valid_matching(engine: PolicyEngine) -> None:
    """pat approved as both roles, quinn only as security: pat must count as network."""
    approvals = [
        approval(Role.SECURITY_APPROVER, approver="pat"),
        approval(Role.NETWORK_APPROVER, approver="pat"),
        approval(Role.SECURITY_APPROVER, approver="quinn"),
    ]
    decision = engine.evaluate_safety(ctx(SafetyClass.LIVE_FIRE_POC), approvals, at=NOW)
    assert decision.allowed, decision.reasons


ALL_ROLES_ONE_PERSON_EACH = [approval(r, approver=f"p-{r.value}") for r in Role]


@pytest.mark.parametrize("size", range(len(Role) + 1))
def test_prohibited_is_denied_for_every_role_combination(engine: PolicyEngine, size: int) -> None:
    for combo in itertools.combinations(ALL_ROLES_ONE_PERSON_EACH, size):
        decision = engine.evaluate_safety(ctx(SafetyClass.PROHIBITED), list(combo), at=NOW)
        assert decision.effect is Effect.DENY
        assert decision.rule_ids == ("safety.prohibited",)


def test_prohibited_has_no_approver_roles_and_cannot_be_requested(
    engine: PolicyEngine, service: ApprovalService
) -> None:
    with pytest.raises(DomainValidationError):
        engine.required_approver_roles(SafetyClass.PROHIBITED)
    requester = make_principal("requester", Role.TRAINER)
    with pytest.raises(PolicyDeniedError) as info:
        service.request(
            requester=requester,
            subject_type="stimulus_plan",
            subject_id="spl_1",
            subject_hash=SUBJECT,
            correlation_id="cor_1",
            safety_class=SafetyClass.PROHIBITED,
            required_roles=(Role.SECURITY_APPROVER, Role.NETWORK_APPROVER),
        )
    assert info.value.code == "prohibited_safety_class"


def test_approvals_for_other_content_do_not_count(engine: PolicyEngine) -> None:
    approvals = [approval(Role.TEMPLATE_OWNER, subject_hash=OTHER)]
    decision = engine.evaluate_safety(ctx(SafetyClass.STANDARD_TRAINING), approvals, at=NOW)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert "approval.subject_changed" in decision.rule_ids


def test_floors_match_plan() -> None:
    assert {c: tuple(sorted(r)) for c, (r, _) in SAFETY_FLOORS.items()} == EXACT_ROLES
