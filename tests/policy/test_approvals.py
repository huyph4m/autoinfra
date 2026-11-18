"""Acceptance 4: self-approval, wrong role, expiry and changed content are all rejected.

Service tests run against both the in-memory and the sqlite store.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    ApprovalStatus,
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    FixedClock,
    NotFoundError,
    PolicyDeniedError,
    RecordingAuditSink,
    Role,
    RunManifest,
    SafetyClass,
    SequentialIdFactory,
)
from cyberrange.policy import (
    ApprovalRequest,
    ApprovalService,
    Effect,
    PolicyEngine,
    SqliteApprovalStore,
    load_default_bundle,
)

from .conftest import OTHER_TENANT, make_principal

V1 = "sha256:" + "1" * 64
V2 = "sha256:" + "2" * 64

REQUESTER = make_principal("rita", Role.TRAINER, Role.TEST_OWNER)
TEST_OWNER = make_principal("otto", Role.TEST_OWNER)
OPERATOR = make_principal("opal", Role.RANGE_OPERATOR)
BOTH = make_principal("bea", Role.TEST_OWNER, Role.RANGE_OPERATOR)


def raise_request(service: ApprovalService, **overrides: Any) -> ApprovalRequest:
    data: dict[str, Any] = {
        "requester": REQUESTER,
        "subject_type": "run_manifest",
        "subject_id": "run_1",
        "subject_hash": V1,
        "correlation_id": "cor_1",
        "safety_class": SafetyClass.CONTROLLED_VALIDATION,
    }
    data.update(overrides)
    return service.request(**data)


def test_happy_path_approves_and_audits(
    service: ApprovalService, audit: RecordingAuditSink
) -> None:
    request = raise_request(service)
    assert request.required_roles == (Role.RANGE_OPERATOR, Role.TEST_OWNER)
    first = service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    decision = service.evaluate(request.id, principal=REQUESTER, subject_hash=V1)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert decision.required_approver_roles == (Role.RANGE_OPERATOR,)
    service.approve(request.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=V1)
    decision = service.evaluate(request.id, principal=REQUESTER, subject_hash=V1)
    assert decision.allowed, decision.reasons
    assert service.get(request.id, principal=REQUESTER).status is ApprovalStatus.APPROVED
    assert first.subject_hash == V1
    assert audit.actions() == ("approval.request", "approval.approve", "approval.approve")
    assert all(e.correlation_id == "cor_1" for e in audit.events)


def test_request_is_idempotent(service: ApprovalService) -> None:
    first = raise_request(service)
    assert raise_request(service) == first
    changed = raise_request(service, subject_hash=V2)
    assert changed.id != first.id
    co_author = make_principal("cora", Role.TRAINER)
    theirs = raise_request(service, requester=co_author)
    assert theirs.id != first.id and theirs.requested_by == "cora"


def test_self_approval_rejected(service: ApprovalService, audit: RecordingAuditSink) -> None:
    request = raise_request(service)
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=REQUESTER, role=Role.TEST_OWNER, subject_hash=V1)
    assert info.value.code == "self_approval_forbidden"
    denied = audit.find(outcome=AuditOutcome.DENIED)
    assert denied and denied[-1].details["reason_code"] == "self_approval_forbidden"
    assert service.approvals(request.id, principal=REQUESTER) == ()


def test_wrong_role_rejected(service: ApprovalService) -> None:
    request = raise_request(service)
    security = make_principal("sam", Role.SECURITY_APPROVER)
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=security, role=Role.SECURITY_APPROVER, subject_hash=V1)
    assert info.value.code == "approver_role_not_required"
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=security, role=Role.TEST_OWNER, subject_hash=V1)
    assert info.value.code == "approver_role_not_held"
    trainee = make_principal("tim", Role.TRAINEE)
    with pytest.raises(PolicyDeniedError):
        service.approve(request.id, approver=trainee, role=Role.TRAINEE, subject_hash=V1)


def test_expired_request_rejected(service: ApprovalService, clock: FixedClock) -> None:
    request = raise_request(service)
    clock.advance(delta=timedelta(days=8))
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    assert info.value.code == "approval_request_expired"
    assert service.get(request.id, principal=REQUESTER).status is ApprovalStatus.EXPIRED


def test_expired_approval_no_longer_counts(service: ApprovalService, clock: FixedClock) -> None:
    request = raise_request(service)
    service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    service.approve(request.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=V1)
    assert service.evaluate(request.id, principal=REQUESTER, subject_hash=V1).allowed
    clock.advance(delta=timedelta(days=1, seconds=1))
    decision = service.evaluate(request.id, principal=REQUESTER, subject_hash=V1)
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert "approval.expired" in decision.rule_ids


def test_changed_content_voids_approval(service: ApprovalService) -> None:
    request = raise_request(service)
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V2)
    assert info.value.code == "approval_subject_changed"
    service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    service.approve(request.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=V1)
    assert service.evaluate(request.id, principal=REQUESTER, subject_hash=V1).allowed
    decision = service.evaluate(request.id, principal=REQUESTER, subject_hash=V2)
    assert decision.denied
    assert decision.rule_ids == ("approval.subject_changed",)


def test_one_approver_one_role(service: ApprovalService) -> None:
    request = raise_request(service)
    service.approve(request.id, approver=BOTH, role=Role.TEST_OWNER, subject_hash=V1)
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=BOTH, role=Role.RANGE_OPERATOR, subject_hash=V1)
    assert info.value.code == "duplicate_approver"


def test_repeat_approval_is_idempotent_and_role_cannot_be_filled_twice(
    service: ApprovalService,
) -> None:
    request = raise_request(service)
    first = service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    again = service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    assert again == first
    other_owner = make_principal("olga", Role.TEST_OWNER)
    with pytest.raises(ConflictError):
        service.approve(request.id, approver=other_owner, role=Role.TEST_OWNER, subject_hash=V1)


def test_cross_tenant_approver_cannot_see_request(service: ApprovalService) -> None:
    request = raise_request(service)
    outsider = make_principal("otto", Role.TEST_OWNER, tenant=OTHER_TENANT)
    with pytest.raises(NotFoundError):
        service.approve(request.id, approver=outsider, role=Role.TEST_OWNER, subject_hash=V1)


def test_reject_and_revoke_close_the_request(service: ApprovalService) -> None:
    request = raise_request(service)
    rejected = service.reject(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, reason="no")
    assert rejected.status is ApprovalStatus.REJECTED
    with pytest.raises(PolicyDeniedError) as info:
        service.approve(request.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=V1)
    assert info.value.code == "approval_request_closed"
    assert service.evaluate(request.id, principal=REQUESTER, subject_hash=V1).denied

    second = raise_request(service, subject_id="run_2")
    service.approve(second.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    service.approve(second.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=V1)
    revoked = service.revoke(second.id, actor=OPERATOR, reason="drift found")
    assert revoked.status is ApprovalStatus.REVOKED
    decision = service.evaluate(second.id, principal=REQUESTER, subject_hash=V1)
    assert decision.denied and decision.rule_ids == ("approval.request_closed",)
    with pytest.raises(PolicyDeniedError):
        service.revoke(second.id, actor=make_principal("tim", Role.TRAINEE))


def test_extra_roles_add_to_safety_roles(service: ApprovalService) -> None:
    request = raise_request(service, required_roles=(Role.SECURITY_APPROVER,))
    assert set(request.required_roles) == {
        Role.TEST_OWNER,
        Role.RANGE_OPERATOR,
        Role.SECURITY_APPROVER,
    }


def test_request_without_roles_is_rejected(service: ApprovalService) -> None:
    with pytest.raises(DomainValidationError):
        raise_request(service, safety_class=None)


def test_request_model_rejects_non_approver_roles_and_prohibited() -> None:
    base: dict[str, Any] = {
        "id": "apq_1",
        "tenant": "t",
        "subject_type": "x",
        "subject_id": "y",
        "subject_hash": V1,
        "required_roles": [Role.TEST_OWNER],
        "requested_by": "r",
        "requested_at": "2026-01-01T00:00:00Z",
        "expires_at": "2026-01-02T00:00:00Z",
        "correlation_id": "cor_1",
        "idempotency_key": "k",
    }
    ApprovalRequest.parse(base)
    with pytest.raises(DomainValidationError):
        ApprovalRequest.parse(base | {"required_roles": [Role.TRAINEE]})
    with pytest.raises(DomainValidationError):
        ApprovalRequest.parse(base | {"safety_class": "prohibited"})


def test_approvals_bind_to_run_manifest_hash(service: ApprovalService) -> None:
    """``Approval.to_record`` produces records the domain manifest accepts only unchanged."""
    from datetime import UTC, datetime

    manifest = RunManifest.parse(
        {
            "run_id": "run_1",
            "tenant": "tenant-a",
            "reservation_id": "res_1",
            "correlation_id": "cor_1",
            "safety_class": "controlled_validation",
            "topology": {"id": "rev_1", "number": 1, "content_hash": V1},
            "test_case": {"id": "tcr_1", "number": 1, "content_hash": V1},
            "stimulus_plan_hash": V1,
            "targets": ["web-1"],
            "adapters": [
                {"name": "trex", "version": "1.0", "family": "traffic_attack", "manifest_hash": V1}
            ],
            "seed": 1,
            "limits": {"max_duration_seconds": 600},
            "policy": service_ref(),
            "schedule": {
                "window": {"start": "2026-01-01T01:00:00Z", "end": "2026-01-01T02:00:00Z"},
                "phases": [{"phase": "stimulus", "duration_seconds": 600}],
            },
            "created_at": datetime(2026, 1, 1, tzinfo=UTC),
        }
    )
    digest = manifest.compute_hash()
    request = raise_request(service, subject_hash=digest)
    a1 = service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=digest)
    a2 = service.approve(
        request.id, approver=OPERATOR, role=Role.RANGE_OPERATOR, subject_hash=digest
    )
    approved = manifest.with_approvals(a1.to_record(), a2.to_record())
    assert len(approved.approvals) == 2
    with pytest.raises(DomainValidationError):
        approved.evolve(seed=2)


def service_ref() -> dict[str, str]:
    ref = load_default_bundle().ref
    return {"version": ref.version, "content_hash": ref.content_hash}


def test_engine_evaluates_stored_requests(service: ApprovalService, engine: PolicyEngine) -> None:
    request = raise_request(service)
    service.approve(request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1)
    approvals = service.approvals(request.id, principal=REQUESTER)
    stored = service.get(request.id, principal=REQUESTER)
    decision = engine.evaluate_approval_request(
        stored, approvals, subject_hash=V1, at=stored.requested_at + timedelta(minutes=1)
    )
    assert decision.required_approver_roles == (Role.RANGE_OPERATOR,)


def test_sqlite_store_survives_reopen_and_blocks_tampering(tmp_path: Any) -> None:
    path = tmp_path / "approvals.db"
    clock = FixedClock()
    store = SqliteApprovalStore(path)
    service = ApprovalService(
        load_default_bundle(),
        store,
        clock=clock,
        ids=SequentialIdFactory(),
        audit=RecordingAuditSink(),
    )
    request = raise_request(service)
    approval = service.approve(
        request.id, approver=TEST_OWNER, role=Role.TEST_OWNER, subject_hash=V1
    )
    store.close()
    reopened = SqliteApprovalStore(path)
    assert reopened.get_request(request.id) == request
    assert reopened.list_approvals(request.id) == (approval,)
    assert reopened.find_open_request(request.idempotency_key) == request
    conn = sqlite3.connect(str(path))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE approvals SET document = '{}'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM approval_requests")
    conn.close()
    reopened.update_request(request.evolve(status=ApprovalStatus.REJECTED))
    with pytest.raises(ConflictError):
        reopened.update_request(request.evolve(status=ApprovalStatus.PENDING))
    conn = sqlite3.connect(str(path))
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE approval_requests SET status = 'pending'")
    conn.close()
    reopened.close()


def test_store_rejects_identity_changes(service: ApprovalService) -> None:
    request = raise_request(service)
    with pytest.raises(ConflictError):
        service.store.update_request(request.evolve(subject_hash=V2))
    with pytest.raises(ConflictError):
        service.store.add_request(request)
    with pytest.raises(NotFoundError):
        service.store.get_request("apq_999")
