"""T41 acceptance 3: policy-approved launch of the lowest class; higher classes keep §11."""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.domain import DomainValidationError, QuotaRequest, Role, SafetyClass
from cyberrange.policy import (
    LAUNCH_RULE_STANDARD_TRAINING,
    Effect,
    LaunchPolicy,
    PolicyEngine,
    RoleDefinition,
    StaticRoleResolver,
    default_bundle_text,
    load_bundle,
)

from .conftest import TENANT, make_principal
from .test_quotas import QUOTA_YAML
from .test_safety import NOW, OTHER, approval, ctx


def engine_with_quota(resolver: StaticRoleResolver | None = None) -> PolicyEngine:
    text = default_bundle_text()
    head, _, rest = text.partition("quotas:\n")
    roles = rest[rest.index("  roles:") :]
    return PolicyEngine(load_bundle(head + QUOTA_YAML + roles), resolver)


SMALL = QuotaRequest(vcpu=4)
TRAINER = make_principal("tom", Role.TRAINER)


def launch(engine: PolicyEngine, safety_class: SafetyClass, **kw: Any):
    approvals = kw.pop("approvals", ())
    principal = kw.pop("principal", TRAINER)
    requested = kw.pop("requested", SMALL)
    return engine.evaluate_launch(
        principal, ctx(safety_class), requested, approvals, project="proj-x", at=NOW, **kw
    )


def test_lowest_class_within_quota_is_approved_by_rule() -> None:
    decision = launch(engine_with_quota(), SafetyClass.STANDARD_TRAINING)
    assert decision.effect is Effect.ALLOW
    assert decision.rule_ids[0] == LAUNCH_RULE_STANDARD_TRAINING
    assert decision.required_approver_roles == ()


def test_lowest_class_outside_quota_is_denied() -> None:
    engine = engine_with_quota()
    over_role = launch(engine, SafetyClass.STANDARD_TRAINING, requested=QuotaRequest(vcpu=10_000))
    assert over_role.denied and "launch.quota_exceeded" in over_role.rule_ids
    over_project = launch(
        engine, SafetyClass.STANDARD_TRAINING, project_in_use=QuotaRequest(vcpu=19)
    )
    assert over_project.denied and LAUNCH_RULE_STANDARD_TRAINING not in over_project.rule_ids
    # No tenant quota in the default bundle: fail closed.
    assert launch(PolicyEngine.default(), SafetyClass.STANDARD_TRAINING).denied


def test_lowest_class_failing_requirements_is_denied() -> None:
    engine = engine_with_quota()
    decision = engine.evaluate_launch(
        TRAINER,
        ctx(SafetyClass.STANDARD_TRAINING, range_isolated=False),
        SMALL,
        project="proj-x",
        at=NOW,
    )
    assert decision.denied and LAUNCH_RULE_STANDARD_TRAINING not in decision.rule_ids


@pytest.mark.parametrize(
    ("safety_class", "roles"),
    [
        (SafetyClass.CONTROLLED_VALIDATION, {Role.TEST_OWNER, Role.RANGE_OPERATOR}),
        (SafetyClass.LIVE_FIRE_POC, {Role.SECURITY_APPROVER, Role.NETWORK_APPROVER}),
    ],
)
def test_higher_classes_still_need_section_11_approvers(
    safety_class: SafetyClass, roles: set[Role]
) -> None:
    engine = engine_with_quota()
    decision = launch(engine, safety_class)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert set(decision.required_approver_roles) == roles
    assert LAUNCH_RULE_STANDARD_TRAINING not in decision.rule_ids
    given = [approval(r) for r in sorted(roles)]
    assert launch(engine, safety_class, approvals=given).allowed
    # Wrong-subject approvals do not count.
    wrong = [approval(r, subject_hash=OTHER) for r in sorted(roles)]
    assert launch(engine, safety_class, approvals=wrong).effect is Effect.APPROVAL_REQUIRED


def test_prohibited_stays_rejected_for_every_principal() -> None:
    resolver = StaticRoleResolver([RoleDefinition(id="acme.all", permissions=("catalog.view",))])
    engine = engine_with_quota(resolver)
    for who in (TRAINER, make_principal("a", "acme.all"), make_principal("b", "platform_admin")):  # type: ignore[arg-type]
        decision = launch(engine, SafetyClass.PROHIBITED, principal=who)
        assert decision.denied and decision.rule_ids == ("safety.prohibited",)
    all_roles = [approval(r) for r in Role]
    assert launch(engine, SafetyClass.PROHIBITED, approvals=all_roles).denied


def test_custom_role_launch_is_still_by_rule_only_for_lowest_class() -> None:
    # Custom roles have no quota limit and no approver power: quota denies them outright.
    resolver = StaticRoleResolver([RoleDefinition(id="acme.lead", permissions=("run.create",))])
    engine = engine_with_quota(resolver)
    who = make_principal("c", "acme.lead")  # type: ignore[arg-type]
    assert launch(engine, SafetyClass.STANDARD_TRAINING, principal=who).denied
    assert launch(engine, SafetyClass.CONTROLLED_VALIDATION, principal=who).denied


def test_only_lowest_class_can_be_auto_approved_in_a_bundle() -> None:
    for cls in ("controlled_validation", "live_fire_poc", "prohibited"):
        text = default_bundle_text().replace(
            "auto_approve_classes: [standard_training]", f"auto_approve_classes: [{cls}]"
        )
        with pytest.raises(DomainValidationError):
            load_bundle(text)
    off = default_bundle_text().replace("auto_approve_classes: [standard_training]", "{}")
    assert LaunchPolicy().auto_approve_classes == ()
    assert load_bundle(off).launch.auto_approve_classes == ()


def test_decision_is_audited_with_rule_id(clock: Any, audit: Any) -> None:
    from cyberrange.domain import SequentialIdFactory
    from cyberrange.policy import decision_audit_event

    decision = launch(engine_with_quota(), SafetyClass.STANDARD_TRAINING)
    event = decision_audit_event(
        decision,
        clock=clock,
        ids=SequentialIdFactory(),
        actor="tom",
        tenant=TENANT,
        correlation_id="cor_1",
    )
    assert LAUNCH_RULE_STANDARD_TRAINING in event.details["rule_ids"]
