"""Evidence package: build, export, and verification detects any alteration (AC6)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cyberrange.domain import (
    AuditEvent,
    DomainValidationError,
    FixedClock,
    RunPhase,
    SequentialIdFactory,
)
from cyberrange.evidence import (
    ArtifactKind,
    EvidencePackageBuilder,
    PackageVerificationError,
    PhaseExecution,
    build_scorecard,
    qualify,
    verify_package_dir,
    verify_package_zip,
)
from cyberrange.evidence.package import PACKAGE_JSON

from .conftest import make_run_manifest, two_phases, window


def _builder() -> EvidencePackageBuilder:
    builder = EvidencePackageBuilder(
        run_id="run_000001",
        tenant="tenant-a",
        correlation_id="cor_000001",
        reservation_id="res_000001",
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    builder.add_run_manifest(make_run_manifest())
    builder.add_artifact("trex_counters.json", ArtifactKind.GROUND_TRUTH, b'{"flows": 3}')
    builder.add_artifact("ids_alerts.json", ArtifactKind.DUT_EVIDENCE, b'{"alerts": 1}')
    return builder


def _full_builder() -> EvidencePackageBuilder:
    builder = _builder()
    qualification = qualify(phases=two_phases(), required=(), observed=(), max_drift_seconds=1.0)
    scorecard = build_scorecard(
        run_id="run_000001",
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=qualification,
        phases=two_phases(),
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    builder.add_qualification(qualification)
    builder.add_scorecard(scorecard)
    events = (
        AuditEvent.new(
            clock=FixedClock(),
            ids=SequentialIdFactory(),
            actor="runner",
            action="run.start",
            subject_type="run",
            subject_id="run_000001",
            tenant="tenant-a",
            correlation_id="cor_000001",
        ),
    )
    builder.add_audit_extract(events=events)
    return builder


def test_build_requires_a_run_manifest() -> None:
    builder = EvidencePackageBuilder(
        run_id="run_000001",
        tenant="tenant-a",
        correlation_id="cor_000001",
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    with pytest.raises(DomainValidationError) as excinfo:
        builder.build()
    assert excinfo.value.code == "missing_run_manifest"


def test_exported_directory_package_verifies(tmp_path: Path) -> None:
    package = _full_builder().export_dir(tmp_path / "pkg")
    names = {e.name for e in package.manifest.entries}
    assert {"run_manifest.json", "scorecard.json", "lifecycle_audit.jsonl"} <= names
    result = verify_package_dir(tmp_path / "pkg")
    assert result.ok, result.problems
    result.raise_for_status()


def test_exported_zip_package_verifies(tmp_path: Path) -> None:
    _full_builder().export_zip(tmp_path / "pkg.zip")
    assert verify_package_zip(tmp_path / "pkg.zip").ok


# ---- AC6: altering or removing any artifact, or the manifest, fails verification ----


def test_altered_artifact_fails_verification(tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "pkg")
    target = tmp_path / "pkg" / "artifacts" / "trex_counters.json"
    target.write_bytes(b'{"flows": 999}')
    result = verify_package_dir(tmp_path / "pkg")
    assert not result.ok
    assert result.problems == ("altered:trex_counters.json",)


def test_removed_artifact_fails_verification(tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "pkg")
    (tmp_path / "pkg" / "artifacts" / "ids_alerts.json").unlink()
    result = verify_package_dir(tmp_path / "pkg")
    assert not result.ok
    assert result.problems == ("missing:ids_alerts.json",)


def test_added_unexpected_artifact_fails_verification(tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "pkg")
    (tmp_path / "pkg" / "artifacts" / "smuggled.json").write_bytes(b"{}")
    result = verify_package_dir(tmp_path / "pkg")
    assert not result.ok
    assert "unexpected:smuggled.json" in result.problems


def test_altered_manifest_entry_without_digest_update_fails(tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "pkg")
    package_json = tmp_path / "pkg" / PACKAGE_JSON
    doc = json.loads(package_json.read_text("utf-8"))
    # Flip a recorded size in the manifest but leave the digest alone.
    doc["manifest"]["entries"][0]["size_bytes"] += 1
    package_json.write_text(json.dumps(doc), "utf-8")
    result = verify_package_dir(tmp_path / "pkg")
    assert not result.ok
    assert "package_manifest_invalid" in result.problems


def test_altered_manifest_with_recomputed_digest_still_fails_on_content(tmp_path: Path) -> None:
    # Even if an attacker recomputes the digest after editing a hash, the file no longer
    # matches the forged entry, so verification still fails.
    from cyberrange.domain import canonical_hash
    from cyberrange.evidence.package import EvidencePackage, PackageManifest

    _builder().export_dir(tmp_path / "pkg")
    package_json = tmp_path / "pkg" / PACKAGE_JSON
    doc = json.loads(package_json.read_text("utf-8"))
    doc["manifest"]["entries"][0]["content_hash"] = "sha256:" + "f" * 64
    manifest = PackageManifest.parse(doc["manifest"])
    forged = EvidencePackage(manifest=manifest, digest=canonical_hash(manifest))
    package_json.write_text(forged.to_json(), "utf-8")
    result = verify_package_dir(tmp_path / "pkg")
    assert not result.ok
    assert any(p.startswith("altered:") for p in result.problems)


def test_zip_tamper_is_detected(tmp_path: Path) -> None:
    _builder().export_zip(tmp_path / "pkg.zip")
    # Rewrite the archive with one artifact altered.
    src = tmp_path / "pkg.zip"
    dst = tmp_path / "tampered.zip"
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w") as zout:
        for item in zin.namelist():
            data = zin.read(item)
            if item == "artifacts/trex_counters.json":
                data = b'{"flows": 42}'
            zout.writestr(item, data)
    result = verify_package_zip(dst)
    assert not result.ok
    assert result.problems == ("altered:trex_counters.json",)


def test_verification_error_raises_with_problems(tmp_path: Path) -> None:
    _builder().export_dir(tmp_path / "pkg")
    (tmp_path / "pkg" / "artifacts" / "ids_alerts.json").unlink()
    with pytest.raises(PackageVerificationError) as excinfo:
        verify_package_dir(tmp_path / "pkg").raise_for_status()
    assert excinfo.value.code == "package_verification_failed"


def test_audit_extract_accepts_raw_bytes(tmp_path: Path) -> None:
    builder = _builder()
    raw = b'{"seq": 1}\n{"seq": 2}\n'
    builder.add_audit_extract(raw=raw)
    builder.export_dir(tmp_path / "pkg")
    assert (tmp_path / "pkg" / "artifacts" / "lifecycle_audit.jsonl").read_bytes() == raw
    assert verify_package_dir(tmp_path / "pkg").ok


def test_package_is_produced_for_a_failed_run(tmp_path: Path) -> None:
    # Invariant 5: evidence is never erased; a failed/invalid run still packages, carrying
    # its validity, never a pass or fail.
    qualification = qualify(
        phases=(
            PhaseExecution(
                phase=RunPhase.STIMULUS,
                window=window(0, 100),
                executed=False,
                collection_error="emergency stop",
            ),
        ),
        required=(),
        observed=(),
        max_drift_seconds=1.0,
    )
    builder = _builder()
    builder.add_qualification(qualification)
    package = builder.export_dir(tmp_path / "pkg")
    assert package.manifest.overall_validity.value in {"failed", "invalid", "partial"}
    assert verify_package_dir(tmp_path / "pkg").ok
