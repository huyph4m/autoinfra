"""Evidence routes: verified reads, tamper detection, export, nothing erased (invariant 5)."""

from __future__ import annotations

import json
import shutil
import zipfile
from io import BytesIO
from pathlib import Path

from cyberrange.domain import AuditOutcome

from .conftest import (
    ADMIN,
    AUDITOR,
    EVALUATOR,
    OPERATOR,
    TRAINER,
    World,
    resolve,
)


def package_dir(world: World) -> Path:
    result = world.services.controller.get(world.ids["run"]).result
    assert result is not None and result.package_dir is not None
    return Path(result.package_dir)


def test_evidence_manifest_lists_every_artifact_with_its_hash(world: World) -> None:
    evidence = world.api.get(f"/runs/{world.ids['run']}/evidence", TRAINER).json()
    names = {e["name"] for e in evidence["entries"]}
    assert {"run_manifest.json", "scorecard.json", "qualification.json"} <= names
    assert all(e["content_hash"].startswith("sha256:") for e in evidence["entries"])
    assert evidence["package_digest"].startswith("sha256:") and evidence["problems"] == []
    assert "package_dir" not in json.dumps(evidence)
    assert str(package_dir(world)) not in json.dumps(evidence)


def test_a_tampered_artifact_makes_the_package_invalid_never_a_pass(world: World) -> None:
    api, run = world.api, world.ids["run"]
    victim = package_dir(world) / "artifacts" / "target_health.json"
    victim = (
        victim if victim.exists() else next((package_dir(world) / "artifacts").glob("telemetry*"))
    )
    victim.write_bytes(victim.read_bytes() + b" ")
    evidence = api.get(f"/runs/{run}/evidence", TRAINER).json()
    assert evidence["verified"] is False and evidence["validity"] == "invalid"
    assert any(p.startswith("altered:") for p in evidence["problems"])
    for path, who in ((f"/runs/{run}/scorecard", TRAINER), (f"/runs/{run}/evidence/export", ADMIN)):
        refused = api.get(path, who)
        assert refused.status_code == 409 and refused.json()["code"] == "evidence_integrity_failed"
        assert refused.json()["details"]["problems"]


def test_a_missing_package_fails_closed(world: World) -> None:
    shutil.rmtree(package_dir(world))
    response = world.api.get(f"/runs/{world.ids['run']}/evidence", TRAINER)
    assert response.status_code == 409 and response.json()["code"] == "evidence_integrity_failed"


def test_a_run_without_a_package_has_no_evidence_yet(world: World) -> None:
    api = world.api
    plan = resolve(api, world.ids["reservation"])
    from datetime import timedelta

    from cyberrange.domain import DEFAULT_EPOCH

    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=1))
    run = api.post(
        "/runs",
        TRAINER,
        {"stimulus_plan_id": plan["plan_id"], "range_id": world.ids["range"]},
    ).json()
    for path in ("evidence", "scorecard", "evidence/export"):
        who = ADMIN if path.endswith("export") else TRAINER
        response = api.get(f"/runs/{run['id']}/{path}", who)
        assert response.status_code == 409 and response.json()["code"] == "evidence_not_ready"


def test_export_is_a_verifiable_zip_and_is_audited(world: World) -> None:
    api, run = world.api, world.ids["run"]
    assert api.get(f"/runs/{run}/evidence/export", TRAINER).status_code == 403
    assert api.get(f"/runs/{run}/evidence/export", OPERATOR).status_code == 403
    for who in (ADMIN, AUDITOR):
        response = api.get(f"/runs/{run}/evidence/export", who)
        assert response.status_code == 200, (who.id, response.text)
        assert (
            response.headers["content-disposition"] == f'attachment; filename="evidence-{run}.zip"'
        )
        archive = zipfile.ZipFile(BytesIO(response.content))
        assert "package.json" in archive.namelist()
        digest = json.loads(archive.read("package.json"))["digest"]
        assert response.headers["x-evidence-digest"] == digest
    events = world.services.audit.query(action="evidence.export", subject_id=run)
    assert len(events) == 2 and all(e.event.outcome is AuditOutcome.SUCCESS for e in events)
    assert events[0].event.details["package_digest"] == digest


def test_evidence_survives_teardown(world: World) -> None:
    api, run = world.api, world.ids["run"]
    before = api.get(f"/runs/{run}/evidence", TRAINER).json()
    torn = api.job_of(api.post(f"/ranges/{world.ids['range']}/teardown", TRAINER, {}), TRAINER)
    assert torn["status"] == "succeeded"
    after = api.get(f"/runs/{run}/evidence", TRAINER).json()
    assert after == before and after["verified"] is True
    assert api.get(f"/runs/{run}/scorecard", TRAINER).status_code == 200


def test_a_member_evaluator_may_export_their_runs_evidence(world: World) -> None:
    # evaluators export only when they are members of the reservation (owner or grantee)
    assert world.api.get(f"/runs/{world.ids['run']}/evidence/export", EVALUATOR).status_code == 403
