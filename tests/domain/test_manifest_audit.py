"""RunManifest and AuditEvent: immutability (acceptance 4), hashing, invariants, sinks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pydantic
import pytest

from cyberrange.domain import (
    ApprovalRecord,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    DomainValidationError,
    FixedClock,
    ImmutableError,
    InvariantViolationError,
    ManifestSignature,
    NullAuditSink,
    RecordingAuditSink,
    RunManifest,
    SecretRef,
    SequentialIdFactory,
)

from .conftest import HASH_A

MakeManifest = Callable[..., RunManifest]


def error_types(exc: DomainValidationError) -> set[str]:
    return {e["type"] for e in exc.details["errors"]}


# --------------------------------------------------------------------------- acceptance 4


@pytest.mark.parametrize(
    "field,value",
    [
        ("seed", 7),
        ("run_id", "run_999999"),
        ("approvals", ()),
        ("signature", None),
        ("tenant", "tenant-b"),
        ("parameters", {}),
    ],
)
def test_run_manifest_attribute_assignment_raises(
    make_manifest: MakeManifest, field: str, value: Any
) -> None:
    manifest = make_manifest()
    with pytest.raises(pydantic.ValidationError):
        setattr(manifest, field, value)
    with pytest.raises(pydantic.ValidationError):
        delattr(manifest, field)


def test_run_manifest_nested_contents_are_immutable(make_manifest: MakeManifest) -> None:
    manifest = make_manifest()
    before = manifest.compute_hash()
    with pytest.raises(pydantic.ValidationError):
        manifest.limits.max_duration_seconds = 10**6  # type: ignore[misc]
    with pytest.raises(pydantic.ValidationError):
        manifest.topology.content_hash = HASH_A  # type: ignore[misc]
    with pytest.raises(ImmutableError):
        manifest.parameters["rate_scale"] = 10  # type: ignore[index]
    with pytest.raises(AttributeError):
        manifest.adapters.append(manifest.adapters[0])  # type: ignore[attr-defined]
    with pytest.raises(TypeError):
        manifest.parameters["streams"][0] = 9  # type: ignore[index]
    assert manifest.compute_hash() == before


def test_audit_event_is_immutable(clock: FixedClock, ids: SequentialIdFactory) -> None:
    event = AuditEvent.new(
        clock=clock,
        ids=ids,
        actor="svc-inventory",
        action="reservation.create",
        subject_type="reservation",
        subject_id="res_000001",
        tenant="tenant-a",
        correlation_id="cor_000001",
        details={"locks": ["ips-01"], "nested": {"k": 1}},
    )
    for field, value in [
        ("actor", "mallory"),
        ("outcome", AuditOutcome.DENIED),
        ("timestamp", clock.now()),
        ("details", {}),
    ]:
        with pytest.raises(pydantic.ValidationError):
            setattr(event, field, value)
    with pytest.raises(ImmutableError):
        event.details["extra"] = 1  # type: ignore[index]
    with pytest.raises(ImmutableError):
        event.details["nested"]["k"] = 2  # type: ignore[index]
    with pytest.raises(AttributeError):
        event.details["locks"].append("x")  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- manifest rules


def test_manifest_hash_and_round_trip(make_manifest: MakeManifest) -> None:
    manifest = make_manifest()
    again = RunManifest.from_json(manifest.to_json())
    assert again == manifest and again.compute_hash() == manifest.compute_hash()
    assert RunManifest.from_yaml(manifest.to_yaml()) == manifest
    assert manifest.evolve(seed=43).compute_hash() != manifest.compute_hash()


def test_approvals_bind_to_content_hash(make_manifest: MakeManifest, approve: Any) -> None:
    manifest = make_manifest()
    approved = manifest.with_approvals(ApprovalRecord.parse(approve(manifest)))
    # Approvals and signature are outside the approved content.
    assert approved.compute_hash() == manifest.compute_hash()
    assert approved.signing_hash() != manifest.signing_hash()
    # Changing any pinned field voids the approval: the manifest no longer validates.
    with pytest.raises(DomainValidationError) as info:
        approved.evolve(seed=43)
    assert "approval_hash_mismatch" in error_types(info.value)


def test_signature_is_excluded_from_hashes_it_covers(make_manifest: MakeManifest) -> None:
    manifest = make_manifest()
    sig = ManifestSignature(
        algorithm="hmac-sha256",
        key_ref=SecretRef(ref="secret://platform/run-signing"),
        value="ab" * 32,
    )
    signed = manifest.with_signature(sig)
    assert signed.signing_hash() == manifest.signing_hash()
    assert signed.compute_hash() == manifest.compute_hash()
    assert signed != manifest
    with pytest.raises(DomainValidationError):
        ManifestSignature.parse({"algorithm": "hmac-sha256", "key_ref": "raw-key", "value": "ab"})


@pytest.mark.parametrize(
    "overrides,code",
    [
        ({"safety_class": "prohibited"}, "prohibited_safety_class"),
        ({"targets": []}, "named_target_required"),
        ({"safety_class": "live_fire_poc"}, "stop_authority_required"),
        (
            {"profiles": [{"adapter": "caldera", "name": "x", "version": "1"}]},
            "profile_adapter_not_pinned",
        ),
        ({"limits": {"max_duration_seconds": 3 * 3600}}, "limits_exceed_window"),
        ({"adapters": []}, "too_short"),
        ({"parameters": {"api_token": "plain"}}, "secret_requires_ref"),
        ({"parameters": {"exec": "x"}}, "provider_command_forbidden"),
        ({"run_id": "res_000001"}, "value_error"),
        ({"created_at": "2026-01-01T00:00:00"}, "timezone_aware"),
    ],
)
def test_manifest_invariants(make_manifest: MakeManifest, overrides: dict, code: str) -> None:
    with pytest.raises(DomainValidationError) as info:
        make_manifest(**overrides)
    assert code in error_types(info.value)


def test_manifest_duplicate_adapter_and_phase_order(make_manifest: MakeManifest) -> None:
    base = make_manifest()
    data = base.to_data()
    data["adapters"] = [data["adapters"][0], data["adapters"][0]]
    with pytest.raises(DomainValidationError) as info:
        RunManifest.parse(data)
    assert "duplicate_adapter" in error_types(info.value)
    data = base.to_data()
    data["schedule"]["phases"].reverse()
    with pytest.raises(DomainValidationError) as info:
        RunManifest.parse(data)
    assert "phase_order" in error_types(info.value)


def test_live_fire_with_stop_authority_is_accepted(make_manifest: MakeManifest) -> None:
    manifest = make_manifest(safety_class="live_fire_poc", stop_authority="range-lead")
    assert manifest.stop_authority == "range-lead"


# --------------------------------------------------------------------------- audit


def test_audit_event_rules(clock: FixedClock, ids: SequentialIdFactory) -> None:
    def make(**kw: Any) -> AuditEvent:
        base: dict[str, Any] = dict(
            clock=clock,
            ids=ids,
            actor="svc",
            action="run.start",
            subject_type="run",
            subject_id="run_000001",
            tenant="tenant-a",
            correlation_id="cor_000001",
        )
        base.update(kw)
        return AuditEvent.new(**base)

    event = make()
    assert event.id == "evt_000001" and event.timestamp == clock.now()
    assert event.outcome is AuditOutcome.SUCCESS
    assert AuditEvent.from_json(event.to_json()) == event
    assert make(tenant=None).tenant is None  # platform-scoped
    for bad in [
        {"action": "Start"},
        {"action": "run"},
        {"correlation_id": "nope"},
        {"details": {"password": "x"}},
        {"details": {"k": object()}},
    ]:
        with pytest.raises(DomainValidationError):
            make(**bad)


def test_sinks(clock: FixedClock, ids: SequentialIdFactory) -> None:
    rec, null = RecordingAuditSink(), NullAuditSink()
    assert isinstance(rec, AuditSink) and isinstance(null, AuditSink)

    def emit(i: int) -> None:
        event = AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="svc",
            action="reservation.create",
            subject_type="reservation",
            subject_id=f"res_{i}",
            tenant="tenant-a",
            correlation_id=f"cor_{i % 2}",
            outcome=AuditOutcome.FAILURE if i % 3 == 0 else AuditOutcome.SUCCESS,
        )
        rec.emit(event)
        null.emit(event)

    threads = [threading.Thread(target=emit, args=(i,)) for i in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(rec.events) == 30 and len(set(rec.actions())) == 1
    assert len(rec.find(correlation_id="cor_0")) == 15
    assert len(rec.find(outcome=AuditOutcome.FAILURE)) == 10
    assert rec.find(tenant="tenant-b") == ()
    with pytest.raises(InvariantViolationError):
        rec.emit({"action": "x"})  # type: ignore[arg-type]


def test_model_copy_cannot_bypass_manifest_invariants(
    make_manifest: MakeManifest, approve: Any
) -> None:
    manifest = make_manifest()
    approved = manifest.with_approvals(ApprovalRecord.parse(approve(manifest)))
    with pytest.raises(DomainValidationError) as info:
        approved.model_copy(update={"seed": 7})
    assert "approval_hash_mismatch" in error_types(info.value)
    with pytest.raises(DomainValidationError) as info:
        manifest.model_copy(update={"safety_class": "prohibited"})
    assert "prohibited_safety_class" in error_types(info.value)
    assert manifest.model_copy(update={"seed": 7}).seed == 7
    assert approved.model_copy(deep=True) == approved
    assert hash(approved) == hash(approved.model_copy())


def test_audit_details_accept_flags_and_counts(clock: FixedClock, ids: SequentialIdFactory) -> None:
    event = AuditEvent.new(
        clock=clock,
        ids=ids,
        actor="svc-access",
        action="access.teardown",
        subject_type="tunnel",
        subject_id="tun_000001",
        tenant="tenant-a",
        correlation_id="cor_000001",
        details={
            "credentials_revoked": True,
            "token_count": 3,
            "commands_executed": 2,
            "operation": "withdraw_routes",
        },
    )
    assert event.details["credentials_revoked"] is True
    with pytest.raises(DomainValidationError):
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="svc",
            action="access.issue",
            subject_type="grant",
            subject_id="grt_1",
            tenant="tenant-a",
            correlation_id="cor_000001",
            details={"config": "https://u:fake@gw.local"},
        )
