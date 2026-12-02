"""T35 items 1-2 at the evidence layer: ``ArtifactStore.ping`` and recovery of refused
artifacts from a verified package (plan §8, invariant 5)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    FixedClock,
    NotFoundError,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.evidence import (
    ArtifactKind,
    EvidencePackage,
    EvidencePackageBuilder,
    EvidenceStoreUnavailableError,
    FilesystemArtifactStore,
    InMemoryArtifactStore,
    NewArtifact,
    PackageVerificationError,
    recover_refused_artifacts,
    verify_package_dir,
    verify_package_zip,
)
from cyberrange.evidence.package import ARTIFACT_DIR, PACKAGE_JSON

from .conftest import Env, make_run_manifest, new_artifact

TENANT = "tenant-a"
RUN = "run_000001"
COR = "cor_000001"
REFUSED = ("ids_alerts.json", "trex_counters.json")


# --------------------------------------------------------------------------- ping


def test_ping_succeeds_on_a_healthy_store_and_leaves_no_trace(env: Env) -> None:
    env.store.put(new_artifact(), b"{}")
    before = env.store.list(TENANT)
    events = len(env.audit.events)
    env.store.ping()
    env.store.ping()
    assert env.store.list(TENANT) == before
    assert len(env.audit.events) == events  # a probe is not evidence and is not audited
    assert env.store.list("_ping", include_disposed=True) == ()


def test_ping_leaves_a_filesystem_store_without_a_probe_blob(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(tmp_path / "s", clock=FixedClock(), ids=SequentialIdFactory())
    store.ping()
    leftovers = [p for p in (tmp_path / "s").rglob("*") if p.is_file()]
    assert leftovers == []


class _SilentWriteMemory(InMemoryArtifactStore):
    """Accepts every write and keeps nothing (a full disk behind a cache, a dead mount)."""

    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        return None


class _SilentWriteFs(FilesystemArtifactStore):
    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        return None


@pytest.mark.parametrize("backend", ["memory", "filesystem"])
def test_ping_fails_for_a_store_that_silently_drops_writes(backend: str, tmp_path: Path) -> None:
    clock, ids = FixedClock(), SequentialIdFactory()
    store = (
        _SilentWriteMemory(clock=clock, ids=ids)
        if backend == "memory"
        else _SilentWriteFs(tmp_path / "s", clock=clock, ids=ids)
    )
    with pytest.raises(EvidenceStoreUnavailableError) as raised:
        store.ping()
    assert raised.value.code == "evidence_store_unavailable"


def test_ping_propagates_a_write_error(tmp_path: Path) -> None:
    class Broken(InMemoryArtifactStore):
        def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
            raise OSError("read-only file system")

    with pytest.raises(OSError):
        Broken(clock=FixedClock(), ids=SequentialIdFactory()).ping()


# --------------------------------------------------------------------------- manifest


def _builder(*, refused: tuple[str, ...] = ()) -> EvidencePackageBuilder:
    builder = EvidencePackageBuilder(
        run_id=RUN,
        tenant=TENANT,
        correlation_id=COR,
        reservation_id="res_000001",
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    builder.add_run_manifest(make_run_manifest())
    builder.add_artifact("trex_counters.json", ArtifactKind.GROUND_TRUTH, b'{"flows": 3}')
    builder.add_artifact("ids_alerts.json", ArtifactKind.DUT_EVIDENCE, b'{"alerts": 1}')
    builder.add_artifact("health.json", ArtifactKind.TARGET_EVIDENCE, b'{"samples": []}')
    for name in refused:
        builder.mark_refused(name)
    return builder


def test_refused_entries_are_marked_in_the_manifest_and_committed_by_the_digest(
    tmp_path: Path,
) -> None:
    package = _builder(refused=REFUSED).export_dir(tmp_path / "p")
    assert package.manifest.refused_by_store == REFUSED
    assert verify_package_dir(tmp_path / "p").ok
    clean = _builder().build()
    assert package.digest != clean.digest  # the marking is part of what the digest commits to

    # removing the marking (or adding one) by hand breaks verification
    path = tmp_path / "p" / PACKAGE_JSON
    data = json.loads(path.read_text("utf-8"))
    data["manifest"]["refused_by_store"] = []
    path.write_text(json.dumps(data), "utf-8")
    assert verify_package_dir(tmp_path / "p").problems == ("package_manifest_invalid",)


def test_marking_an_unknown_artifact_is_refused() -> None:
    with pytest.raises(Exception) as raised:
        _builder().mark_refused("nope.json")
    assert getattr(raised.value, "code", "") == "unknown_artifact"


LEGACY = Path(__file__).parent / "legacy_package"


def test_a_package_written_before_the_marking_existed_still_verifies(tmp_path: Path) -> None:
    """``legacy_package/`` was exported by the pre-T35 code (no ``refused_by_store`` key, digest
    hashed in that shape). It must still load and verify, as a directory and as a zip, and
    a new package without refusals must keep that shape."""
    assert "refused_by_store" not in (LEGACY / PACKAGE_JSON).read_text("utf-8")
    assert verify_package_dir(LEGACY).ok
    loaded = EvidencePackage.from_json((LEGACY / PACKAGE_JSON).read_text("utf-8"))
    assert loaded.manifest.refused_by_store == ()
    zipped = tmp_path / "legacy.zip"
    with zipfile.ZipFile(zipped, "w") as archive:
        archive.write(LEGACY / PACKAGE_JSON, PACKAGE_JSON)
        for member in sorted((LEGACY / ARTIFACT_DIR).iterdir()):
            archive.write(member, f"{ARTIFACT_DIR}/{member.name}")
    assert verify_package_zip(zipped).ok

    _builder().export_dir(tmp_path / "new")
    data = json.loads((tmp_path / "new" / PACKAGE_JSON).read_text("utf-8"))
    assert "refused_by_store" not in data["manifest"]


def test_recovery_on_a_legacy_package_recovers_nothing(env: Env) -> None:
    result = _recover(env, LEGACY)
    assert result.recovered == () and env.store.list(TENANT) == ()


def test_a_zip_package_with_refusals_verifies(tmp_path: Path) -> None:
    _builder(refused=REFUSED).export_zip(tmp_path / "p.zip")
    assert verify_package_zip(tmp_path / "p.zip").ok


# --------------------------------------------------------------------------- recovery


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _recover(env: Env, package_dir: Path, **overrides: Any) -> Any:
    kwargs: dict[str, Any] = {
        "store": env.store,
        "audit": env.audit,
        "clock": env.clock,
        "ids": env.ids,
        "tenant": TENANT,
        "run_id": RUN,
        "correlation_id": COR,
        "actor": "operator-1",
    }
    recorded = EvidencePackage.from_json((package_dir / PACKAGE_JSON).read_text("utf-8"))
    kwargs["expected_package_id"] = recorded.package_id  # what the run would have recorded
    kwargs["expected_digest"] = recorded.digest
    kwargs.update(overrides)
    return recover_refused_artifacts(package_dir, **kwargs)


def _recovery_events(env: Env) -> list[Any]:
    return [e for e in env.audit.events if e.action == "evidence.package.recover"]


def test_recovery_reingests_exactly_the_refused_artifacts_and_leaves_the_package_alone(
    env: Env, tmp_path: Path
) -> None:
    package = _builder(refused=REFUSED).export_dir(tmp_path / "p")
    before = _tree_hash(tmp_path / "p")

    result = _recover(env, tmp_path / "p")

    assert result.recovered == REFUSED and result.already_present == ()
    held = {a.name: a for a in env.store.list(TENANT, run_id=RUN)}
    assert set(held) == set(REFUSED)  # health.json was never refused, so it is not added
    for name in REFUSED:
        entry = package.entry(name)
        assert entry is not None
        assert held[name].content_hash == entry.content_hash
        assert (
            env.store.read(TENANT, held[name].id)
            == (tmp_path / "p" / ARTIFACT_DIR / name).read_bytes()
        )
        assert held[name].retention_hold  # an invalid run's evidence stays under hold
    assert sorted(result.artifact_ids) == sorted(a.id for a in held.values())
    # the package is byte-for-byte untouched, so its digest and verification are unchanged
    assert _tree_hash(tmp_path / "p") == before
    assert verify_package_dir(tmp_path / "p").ok
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.SUCCESS and event.actor == "operator-1"
    assert event.correlation_id == COR and event.subject_id == RUN
    assert event.details["package_digest"] == package.digest
    assert tuple(event.details["recovered"]) == REFUSED


def test_recovery_is_idempotent(env: Env, tmp_path: Path) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    _recover(env, tmp_path / "p")
    stored = env.store.list(TENANT, run_id=RUN)
    again = _recover(env, tmp_path / "p")
    assert again.recovered == () and again.already_present == REFUSED
    assert env.store.list(TENANT, run_id=RUN) == stored  # nothing allocated twice
    assert len(_recovery_events(env)) == 2


def test_a_package_with_nothing_refused_recovers_nothing(env: Env, tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "p")
    result = _recover(env, tmp_path / "p")
    assert result.recovered == () and env.store.list(TENANT) == ()


def test_recovery_never_overwrites_existing_different_bytes(env: Env, tmp_path: Path) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    other = env.store.put(
        NewArtifact.parse(
            {
                "tenant": TENANT,
                "reservation_id": "res_000001",
                "correlation_id": COR,
                "run_id": RUN,
                "name": "trex_counters.json",
                "kind": "ground_truth",
            }
        ),
        b'{"flows": 999}',
    )
    snapshot = env.store.list(TENANT)
    with pytest.raises(ConflictError) as raised:
        _recover(env, tmp_path / "p")
    assert raised.value.code == "recovery_conflict"
    # all-or-nothing: the non-conflicting refused artifact was not written either
    assert env.store.list(TENANT) == snapshot
    assert env.store.read(TENANT, other.id) == b'{"flows": 999}'
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "conflict"


def test_recovery_fails_closed_on_a_hash_mismatch(env: Env, tmp_path: Path) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    (tmp_path / "p" / ARTIFACT_DIR / "ids_alerts.json").write_bytes(b'{"alerts": 0}')
    with pytest.raises(PackageVerificationError) as raised:
        _recover(env, tmp_path / "p")
    assert "altered:ids_alerts.json" in raised.value.details["problems"]
    assert env.store.list(TENANT) == ()
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "package_unverified"


def test_recovery_rechecks_the_bytes_it_ingests_even_if_they_change_after_verification(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defence in depth: a file swapped between verification and ingest is still caught by
    the per-entry hash check, never written."""
    from cyberrange.evidence import recovery

    package_dir = tmp_path / "p"
    _builder(refused=REFUSED).export_dir(package_dir)
    real_verify = recovery.verify_package_dir

    def verify_then_swap(path: Path) -> Any:
        result = real_verify(path)
        (package_dir / ARTIFACT_DIR / "ids_alerts.json").write_bytes(b'{"alerts": 0}')
        return result

    monkeypatch.setattr(recovery, "verify_package_dir", verify_then_swap)
    with pytest.raises(PackageVerificationError) as raised:
        _recover(env, package_dir)
    assert raised.value.details["problems"] == ["altered:ids_alerts.json"]
    assert env.store.list(TENANT) == ()
    (event,) = _recovery_events(env)
    assert event.details["result"] == "hash_mismatch"


def test_recovery_refuses_a_coherent_forgery_that_is_not_the_recorded_package(
    env: Env, tmp_path: Path
) -> None:
    """Change a refused artifact's bytes AND its entry hash AND recompute the digest: the
    package is self-consistent and verifies, but it is not the one the run recorded."""
    from cyberrange.evidence.package import PackageManifest, manifest_digest

    genuine = _builder(refused=REFUSED).export_dir(tmp_path / "p")
    root = tmp_path / "p"
    forged_bytes = b'{"alerts": 999}'
    (root / ARTIFACT_DIR / "ids_alerts.json").write_bytes(forged_bytes)
    doc = json.loads((root / PACKAGE_JSON).read_text("utf-8"))
    entry = next(e for e in doc["manifest"]["entries"] if e["name"] == "ids_alerts.json")
    entry["content_hash"] = "sha256:" + hashlib.sha256(forged_bytes).hexdigest()
    entry["size_bytes"] = len(forged_bytes)
    manifest = PackageManifest.parse(doc["manifest"])
    forged = EvidencePackage(manifest=manifest, digest=manifest_digest(manifest))
    (root / PACKAGE_JSON).write_text(forged.to_json(), "utf-8")
    assert verify_package_dir(root).ok and forged.digest != genuine.digest  # coherent forgery

    with pytest.raises(ConflictError) as raised:
        _recover(
            env,
            root,
            expected_package_id=genuine.package_id,
            expected_digest=genuine.digest,
        )
    assert raised.value.code == "recovery_package_mismatch"
    assert env.store.list(TENANT) == ()  # nothing written
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "package_mismatch"

    # a package with the right digest but another package ID is refused as well
    with pytest.raises(ConflictError):
        _recover(env, root, expected_package_id="evp_999999", expected_digest=forged.digest)
    assert env.store.list(TENANT) == ()


def test_recovery_refuses_a_missing_artifact_file(env: Env, tmp_path: Path) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    (tmp_path / "p" / ARTIFACT_DIR / "trex_counters.json").unlink()
    with pytest.raises(PackageVerificationError):
        _recover(env, tmp_path / "p")
    assert env.store.list(TENANT) == ()


@pytest.mark.parametrize(
    "overrides",
    [{"tenant": "tenant-b"}, {"run_id": "run_000002"}, {"correlation_id": "cor_000002"}],
)
def test_recovery_of_another_runs_or_tenants_package_is_not_found(
    env: Env, tmp_path: Path, overrides: dict[str, str]
) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    with pytest.raises(NotFoundError):
        _recover(env, tmp_path / "p", **overrides)
    assert env.store.list(TENANT) == () and env.store.list("tenant-b") == ()
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.FAILURE


def test_recovery_into_a_store_that_fails_is_audited_and_loses_nothing(
    env: Env, tmp_path: Path
) -> None:
    _builder(refused=REFUSED).export_dir(tmp_path / "p")
    before = _tree_hash(tmp_path / "p")

    class Down:
        def __getattr__(self, name: str) -> Any:
            return getattr(env.store, name)

        def put(self, spec: Any, content: bytes) -> Any:
            raise OSError("evidence store unavailable")

    with pytest.raises(OSError):
        _recover(env, tmp_path / "p", store=Down())
    (event,) = _recovery_events(env)
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "store_failed"
    assert _tree_hash(tmp_path / "p") == before  # the package still holds every byte
    # once the store is back, recovery completes
    assert _recover(env, tmp_path / "p").recovered == REFUSED


def test_recovery_needs_a_reservation(env: Env, tmp_path: Path) -> None:
    builder = EvidencePackageBuilder(
        run_id=RUN, tenant=TENANT, correlation_id=COR, clock=env.clock, ids=env.ids
    )
    builder.add_run_manifest(make_run_manifest())
    builder.add_artifact("a.json", ArtifactKind.OTHER, b"{}")
    builder.mark_refused("a.json")
    builder.export_dir(tmp_path / "p")
    with pytest.raises(Exception) as raised:
        _recover(env, tmp_path / "p")
    assert getattr(raised.value, "code", "") == "recovery_unbound"
    assert env.store.list(TENANT) == ()


def test_recording_sink_fixture_is_the_real_one(env: Env) -> None:
    assert isinstance(env.audit, RecordingAuditSink)


def test_a_failing_probe_cleanup_does_not_mask_the_original_error() -> None:
    class Broken(InMemoryArtifactStore):
        def _read_blob(self, tenant: str, content_hash: str) -> bytes | None:
            raise OSError("read failed")

        def _delete_blob(self, tenant: str, content_hash: str) -> None:
            raise PermissionError("cannot delete")

    with pytest.raises(OSError, match="read failed") as raised:
        Broken(clock=FixedClock(), ids=SequentialIdFactory()).ping()
    assert any("cleanup failed" in n for n in raised.value.__notes__)
