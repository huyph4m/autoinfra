"""Artifact store: content verification, tenant segregation, disposal (AC1, AC2, AC7)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.domain import (
    AuditOutcome,
    FixedClock,
    SequentialIdFactory,
)
from cyberrange.evidence import (
    ArtifactDisposedError,
    ArtifactKind,
    ArtifactNotFoundError,
    EvidenceIntegrityError,
    FilesystemArtifactStore,
    InMemoryArtifactStore,
    RetentionHoldError,
)

from .conftest import Env, new_artifact


def test_put_then_read_roundtrips_and_records_hash(env: Env) -> None:
    stored = env.store.put(new_artifact(), b"the quick brown fox")
    assert stored.size_bytes == len(b"the quick brown fox")
    assert env.store.read("tenant-a", stored.id) == b"the quick brown fox"
    env.store.verify("tenant-a", stored.id)  # does not raise


def test_put_is_idempotent_on_identical_content(env: Env) -> None:
    first = env.store.put(new_artifact(), b"same")
    second = env.store.put(new_artifact(), b"same")
    assert first.id == second.id
    assert len(env.store.list("tenant-a")) == 1


def test_content_addressing_dedupes_identical_bytes(env: Env) -> None:
    a = env.store.put(new_artifact(name="a.json"), b"shared-bytes")
    b = env.store.put(new_artifact(name="b.json"), b"shared-bytes")
    assert a.id != b.id
    assert a.content_hash == b.content_hash
    assert env.store.read("tenant-a", a.id) == env.store.read("tenant-a", b.id)


# ---- AC1: stored artifacts verify; a modified file on disk is detected on read ----


def test_modified_file_on_disk_is_detected_on_read(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(
        tmp_path / "store", clock=FixedClock(), ids=SequentialIdFactory()
    )
    stored = store.put(new_artifact(), b"genuine evidence")
    blob = next((tmp_path / "store" / "tenant-a" / "blobs").glob("*.bin"))
    blob.write_bytes(b"tampered evidence")  # same length would still differ by hash
    with pytest.raises(EvidenceIntegrityError) as excinfo:
        store.read("tenant-a", stored.id)
    assert excinfo.value.code == "evidence_integrity"
    with pytest.raises(EvidenceIntegrityError):
        store.verify("tenant-a", stored.id)


def test_in_memory_corruption_is_detected_on_read() -> None:
    store = InMemoryArtifactStore(clock=FixedClock(), ids=SequentialIdFactory())
    stored = store.put(new_artifact(), b"genuine")
    # Reach into the private blob map to simulate a bit-flip in the backing store.
    store._blobs["tenant-a"][stored.content_hash] = b"forged!!"
    with pytest.raises(EvidenceIntegrityError):
        store.read("tenant-a", stored.id)


# ---- AC2: tenant segregation ----


def test_tenant_cannot_read_or_list_other_tenants_artifacts(env: Env) -> None:
    a = env.store.put(new_artifact(tenant="tenant-a", name="a.json"), b"A secret")
    env.store.put(new_artifact(tenant="tenant-b", name="b.json"), b"B secret")

    # Tenant B cannot see or read tenant A's artifact.
    assert [s.name for s in env.store.list("tenant-a")] == ["a.json"]
    assert [s.name for s in env.store.list("tenant-b")] == ["b.json"]
    with pytest.raises(ArtifactNotFoundError):
        env.store.get("tenant-b", a.id)
    with pytest.raises(ArtifactNotFoundError):
        env.store.read("tenant-b", a.id)


def test_list_filters_by_reservation_and_kind(env: Env) -> None:
    env.store.put(new_artifact(name="g.json", kind="ground_truth"), b"g")
    env.store.put(new_artifact(name="d.json", kind="dut_evidence"), b"d")
    env.store.put(new_artifact(name="o.json", reservation_id="res_000002"), b"o")
    assert len(env.store.list("tenant-a")) == 3
    assert len(env.store.list("tenant-a", reservation_id="res_000001")) == 2
    only_dut = env.store.list("tenant-a", kind=ArtifactKind.DUT_EVIDENCE)
    assert [s.name for s in only_dut] == ["d.json"]


# ---- AC7: disposal leaves a tombstone, retention hold is honoured ----


def test_disposal_leaves_a_tombstone_and_removes_content(env: Env) -> None:
    stored = env.store.put(new_artifact(), b"disposable")
    tombstone = env.store.dispose("tenant-a", stored.id, reason="retention expired", actor="ops")
    assert tombstone.artifact_id == stored.id
    assert tombstone.content_hash == stored.content_hash
    assert tombstone.disposed_by == "ops"
    # Metadata survives as a tombstone; the content is gone (never silently; it is recorded).
    assert env.store.tombstone("tenant-a", stored.id) == tombstone
    with pytest.raises(ArtifactDisposedError):
        env.store.read("tenant-a", stored.id)
    assert env.store.get("tenant-a", stored.id).disposed is True
    assert env.store.list("tenant-a") == ()
    assert len(env.store.list("tenant-a", include_disposed=True)) == 1


def test_disposal_is_refused_under_retention_hold(env: Env) -> None:
    stored = env.store.put(new_artifact(retention_hold=True), b"held evidence")
    with pytest.raises(RetentionHoldError) as excinfo:
        env.store.dispose("tenant-a", stored.id, reason="cleanup", actor="ops")
    assert excinfo.value.code == "retention_hold"
    # Content is untouched.
    assert env.store.read("tenant-a", stored.id) == b"held evidence"
    assert env.store.tombstone("tenant-a", stored.id) is None


def test_disposal_keeps_shared_blob_for_other_live_artifact(env: Env) -> None:
    a = env.store.put(new_artifact(name="a.json"), b"shared")
    b = env.store.put(new_artifact(name="b.json"), b"shared")
    env.store.dispose("tenant-a", a.id, reason="dup", actor="ops")
    # b still references the same content hash, so its content must remain readable.
    assert env.store.read("tenant-a", b.id) == b"shared"


def test_dispose_emits_audit_events(env: Env) -> None:
    stored = env.store.put(new_artifact(), b"x")
    env.store.dispose("tenant-a", stored.id, reason="done", actor="ops")
    actions = env.audit.actions()
    assert "evidence.artifact.store" in actions
    assert "evidence.artifact.dispose" in actions
    disposed = env.audit.find(action="evidence.artifact.dispose")
    assert disposed[0].outcome is AuditOutcome.SUCCESS
    assert disposed[0].correlation_id == "cor_000001"
