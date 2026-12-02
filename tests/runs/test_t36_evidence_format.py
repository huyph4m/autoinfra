"""T36 item 3: ``docs/evidence-format.md`` cannot drift from the package models, and the
verifier it documents works on real packages (including the ``refused_by_store`` rule)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from tests.runs.conftest import World
from tests.runs.test_t34_store_failure import after, install

from cyberrange.evidence.artifacts import PackageEntry
from cyberrange.evidence.package import EvidencePackage, PackageManifest, manifest_digest

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "evidence-format.md").read_text("utf-8")
LEGACY = ROOT / "tests" / "evidence" / "legacy_package"


def _section(heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", DOC, re.S | re.M)
    assert match, f"docs/evidence-format.md has no '{heading}' section"
    return match.group(1)


def _table_fields(section: str) -> list[str]:
    return re.findall(r"^\| `([a-z_]+)` \|", section, re.M)


def _verifier() -> Any:
    block = re.search(r"```python\n(.*?)```", DOC, re.S)
    assert block, "the document has no verifier code block"
    namespace: dict[str, Any] = {}
    exec(compile(block.group(1), "evidence-format.md", "exec"), namespace)
    return namespace["verify_package"]


def test_the_documented_manifest_fields_are_exactly_the_models_fields() -> None:
    assert _table_fields(_section("Package manifest fields")) == list(PackageManifest.model_fields)


def test_the_documented_entry_fields_are_exactly_the_models_fields() -> None:
    assert _table_fields(_section("Entry fields")) == list(PackageEntry.model_fields)


def test_the_documented_envelope_is_exactly_the_models_fields() -> None:
    assert _table_fields(_section("Layout")) == list(EvidencePackage.model_fields)


def test_the_doc_states_the_refused_by_store_digest_rule() -> None:
    rule = _section("The digest rule")
    assert "excluded from the hashed form while it is empty" in rule
    assert "committed" in rule and "microseconds" in rule


def _package(tmp_path: Path, *, refused: bool) -> Path:
    """A copy of the pre-T35 package, re-marked with a refusal (and re-hashed) when asked."""
    root = tmp_path / ("refused" if refused else "plain")
    shutil.copytree(LEGACY, root)
    if refused:
        legacy = EvidencePackage.from_json((root / "package.json").read_text("utf-8"))
        manifest = legacy.manifest.model_copy(update={"refused_by_store": ("ids_alerts.json",)})
        (root / "package.json").write_text(
            EvidencePackage(manifest=manifest, digest=manifest_digest(manifest)).to_json(), "utf-8"
        )
    return root


def test_the_documented_verifier_accepts_a_legacy_package() -> None:
    assert _verifier()(str(LEGACY)) == []


@pytest.mark.parametrize("refused", [False, True])
def test_the_documented_verifier_agrees_with_the_platform_digest(
    tmp_path: Path, refused: bool
) -> None:
    root = _package(tmp_path, refused=refused)
    package = EvidencePackage.from_json((root / "package.json").read_text("utf-8"))
    assert bool(package.manifest.refused_by_store) is refused
    assert ("refused_by_store" in json.loads((root / "package.json").read_text())["manifest"]) is (
        refused
    )
    assert _verifier()(str(root)) == []


def test_the_documented_verifier_catches_stripping_or_adding_the_refusal_marker(
    tmp_path: Path,
) -> None:
    verify = _verifier()
    marked = _package(tmp_path, refused=True)
    doc = json.loads((marked / "package.json").read_text())
    del doc["manifest"]["refused_by_store"]  # strip the marking, keep the old digest
    (marked / "package.json").write_text(json.dumps(doc))
    assert verify(str(marked)) == ["manifest_digest_mismatch"]

    plain = _package(tmp_path, refused=False)
    doc = json.loads((plain / "package.json").read_text())
    doc["manifest"]["refused_by_store"] = ["ids_alerts.json"]  # add a marking
    (plain / "package.json").write_text(json.dumps(doc))
    assert verify(str(plain)) == ["manifest_digest_mismatch"]


def test_the_documented_verifier_catches_altered_missing_and_extra_files(tmp_path: Path) -> None:
    verify = _verifier()
    root = _package(tmp_path, refused=False)
    (root / "artifacts" / "run_manifest.json").write_bytes(b"{ }")
    (root / "artifacts" / "trex_counters.json").unlink()
    (root / "artifacts" / "extra.json").write_bytes(b"{}")
    assert verify(str(root)) == [
        "unexpected:extra.json",
        "altered:run_manifest.json",
        "missing:trex_counters.json",
    ]


def test_the_documented_verifier_rejects_garbage(tmp_path: Path) -> None:
    verify = _verifier()
    assert verify(str(tmp_path / "nowhere")) == ["package_manifest_invalid"]
    root = _package(tmp_path, refused=False)
    (root / "package.json").write_text("{}")
    assert verify(str(root)) == ["package_manifest_invalid"]


def test_the_documented_verifier_accepts_a_real_failed_runs_package(world: World) -> None:
    flaky = install(world, after(world, 120))
    record = world.run("tcs_ipsBaselineHttp")
    assert flaky.refused and record.result is not None
    assert record.result.package_dir is not None
    assert _verifier()(record.result.package_dir) == []


def test_the_documented_verifier_handles_a_non_zero_microsecond_created_at(
    tmp_path: Path,
) -> None:
    """package.json keeps a non-zero fraction; the digest hashes it with six digits."""
    root = _package(tmp_path, refused=False)
    legacy = EvidencePackage.from_json((root / "package.json").read_text("utf-8"))
    stamp = legacy.manifest.created_at.replace(microsecond=123456)
    manifest = legacy.manifest.model_copy(update={"created_at": stamp})
    package = EvidencePackage(manifest=manifest, digest=manifest_digest(manifest))
    (root / "package.json").write_text(package.to_json(), "utf-8")
    assert "2026-01-01T00:00:00.123456Z" in (root / "package.json").read_text()
    assert _verifier()(str(root)) == []
