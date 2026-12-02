"""T36 item 1: ``POST /runs/{id}/evidence/recover`` over ``RunController.recover_evidence``.

RBAC (operator / tenant admin / security approver only), tenant scoping with identical 404s,
nothing taken from the body but a reason, idempotency, audit, and the error-to-status map."""

from __future__ import annotations

import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import DEFAULT_EPOCH, AuditOutcome, EvidenceValidity, Role

from .conftest import (
    ADMIN,
    AUDITOR,
    OPERATOR,
    OTHER_ADMIN,
    SEC_APPROVER,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    active_range,
    finish_run,
    instantiate,
    resolve,
)

VENDOR = Who("vendor-1", (Role.VENDOR_OPERATOR,))
EVALUATOR = Who("evaluator-1", (Role.EVALUATOR,))
ALLOWED = (OPERATOR, ADMIN, SEC_APPROVER)
DENIED = (TRAINEE, VENDOR, AUDITOR, TRAINER, EVALUATOR)


class Flaky:
    """Fails writes and verification from ``moment`` until ``healed``; reads keep working."""

    def __init__(self, inner: Any, state: dict[str, Any]) -> None:
        self.inner, self.state = inner, state
        self.refused: list[str] = []

    def _down(self) -> bool:
        return (not self.state["healed"]) and self.state["env"].clock.now() >= self.state["moment"]

    def put(self, spec: Any, content: bytes) -> Any:
        if self._down():
            self.refused.append(spec.name)
            raise OSError("evidence store unavailable")
        return self.inner.put(spec, content)

    def verify(self, tenant: str, artifact_id: str) -> None:
        if self._down():
            raise OSError("evidence store unavailable")
        self.inner.verify(tenant, artifact_id)

    def ping(self) -> None:
        if self._down():
            raise OSError("evidence store unavailable")
        self.inner.ping()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class Scene:
    def __init__(self, env: Env, run_id: str, state: dict[str, Any], store: Flaky) -> None:
        self.env, self.run_id, self.state, self.store = env, run_id, state, store
        self.api = env.api
        self.range_id = ""

    @property
    def url(self) -> str:
        return f"/runs/{self.run_id}/evidence/recover"

    def heal(self) -> None:
        self.state["healed"] = True

    def record(self) -> Any:
        return self.env.services.controller.get(self.run_id)

    def audit(self, action: str) -> list[Any]:
        return [
            r.event
            for r in self.env.services.audit.query(subject_id=self.run_id)
            if r.event.action == action
        ]


@pytest.fixture
def scene(make_env: Any) -> Scene:
    state: dict[str, Any] = {
        "healed": False,
        "moment": DEFAULT_EPOCH + timedelta(days=1, seconds=120),
    }
    holder: list[Flaky] = []

    def wrap(inner: Any) -> Flaky:
        holder.append(Flaky(inner, state))
        return holder[0]

    env = make_env(artifacts=wrap)
    state["env"] = env
    api = env.api
    instantiate(api)
    _revision, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    run = finish_run(api, env, range_id, plan["plan_id"])
    assert run["state"] == "closed" and run["end_condition"] == "invalid", run
    assert holder[0].refused, "the store never failed, so there is nothing to recover"
    found = Scene(env, run["id"], state, holder[0])
    found.range_id = range_id
    return found


BODY = {"reason": "store restored"}


def test_recovery_re_ingests_what_the_store_refused_and_the_run_stays_invalid(scene: Scene) -> None:
    scene.heal()
    before = scene.record()
    package_json = Path(before.result.package_dir, "package.json").read_bytes()
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["run_id"] == scene.run_id and view["recovered"]
    assert set(view["recovered"]) == set(scene.store.refused) & set(view["recovered"])
    assert "package_dir" not in json.dumps(view)
    held = {a.name for a in scene.env.services.artifacts.list("tenant-a", run_id=scene.run_id)}
    assert set(view["recovered"]) <= held
    after = scene.record()
    assert after.result == before.result
    assert after.result.validity is EvidenceValidity.INVALID
    assert Path(after.result.package_dir, "package.json").read_bytes() == package_json
    evidence = scene.api.get(f"/runs/{scene.run_id}/evidence", AUDITOR).json()
    assert evidence["verified"] is True and evidence["validity"] == "invalid"


@pytest.mark.parametrize("who", ALLOWED, ids=lambda w: w.id)
def test_the_operator_tenant_admin_and_security_approver_may_recover(
    scene: Scene, who: Who
) -> None:
    scene.heal()
    assert scene.api.post(scene.url, who, BODY).status_code == 200


@pytest.mark.parametrize("who", DENIED, ids=lambda w: w.id)
def test_nobody_else_may_recover_and_nothing_is_written(scene: Scene, who: Who) -> None:
    scene.heal()
    before = scene.env.services.artifacts.list("tenant-a")
    response = scene.api.post(scene.url, who, BODY)
    assert response.status_code == 403, response.text
    assert scene.env.services.artifacts.list("tenant-a") == before


def test_a_foreign_tenant_and_a_missing_run_get_identical_404s(scene: Scene) -> None:
    scene.heal()
    foreign = scene.api.post(scene.url, OTHER_ADMIN, BODY)
    missing = scene.api.post("/runs/run_999999/evidence/recover", OTHER_ADMIN, BODY)
    own_missing = scene.api.post("/runs/run_999999/evidence/recover", ADMIN, BODY)
    assert foreign.status_code == missing.status_code == own_missing.status_code == 404

    def shape(r: Any) -> dict[str, Any]:
        body = r.json()
        body.pop("instance", None)
        body.pop("detail", None)
        body.pop("details", None)
        return body

    assert shape(foreign) == shape(missing) == shape(own_missing)
    assert scene.record().result.validity is EvidenceValidity.INVALID
    assert not scene.audit("evidence.recover.request")


def test_the_body_takes_a_reason_and_nothing_else(scene: Scene) -> None:
    scene.heal()
    for body in (
        {},
        {"reason": ""},
        {"reason": "x" * 501},
        {"reason": "ok", "package_dir": "/tmp/elsewhere"},
        {"reason": "ok", "package_digest": "sha256:" + "0" * 64},
        {"reason": "ok", "package_id": "pkg_000001"},
    ):
        response = scene.api.post(scene.url, OPERATOR, body)
        assert response.status_code == 422, (body, response.text)
    assert scene.api.post(scene.url, OPERATOR).status_code == 422  # no body at all


def test_a_repeat_with_the_same_key_replays_and_a_different_body_conflicts(scene: Scene) -> None:
    scene.heal()
    headers = {"Idempotency-Key": "recover-1"}
    first = scene.api.post(scene.url, OPERATOR, BODY, headers=headers)
    again = scene.api.post(scene.url, OPERATOR, BODY, headers=headers)
    assert first.status_code == again.status_code == 200
    assert again.headers["Idempotent-Replayed"] == "true" and again.json() == first.json()
    assert len(scene.audit("evidence.package.recover")) == 1, "the replay did not run again"
    other = scene.api.post(scene.url, OPERATOR, {"reason": "different"}, headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"


def test_a_repeat_without_a_key_changes_nothing(scene: Scene) -> None:
    scene.heal()
    first = scene.api.post(scene.url, OPERATOR, BODY).json()
    count = len(scene.env.services.artifacts.list("tenant-a"))
    second = scene.api.post(scene.url, OPERATOR, BODY)
    assert second.status_code == 200
    assert second.json()["recovered"] == [] and set(second.json()["already_present"]) == set(
        first["recovered"]
    )
    assert len(scene.env.services.artifacts.list("tenant-a")) == count


def test_success_is_audited_with_the_reason_actor_and_run_correlation(scene: Scene) -> None:
    scene.heal()
    scene.api.post(scene.url, SEC_APPROVER, {"reason": "store restored after outage"})
    (event,) = scene.audit("evidence.recover.request")
    assert event.actor == SEC_APPROVER.id and event.outcome is AuditOutcome.SUCCESS
    assert event.details["reason"] == "store restored after outage"
    assert event.details["result"] == "recovered" and event.details["recovered"]
    assert event.correlation_id == scene.record().correlation_id and event.tenant == "tenant-a"
    (inner,) = scene.audit("evidence.package.recover")
    assert inner.actor == SEC_APPROVER.id and inner.outcome is AuditOutcome.SUCCESS


def test_a_store_that_is_still_down_fails_audited_and_loses_nothing(scene: Scene) -> None:
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code >= 500, response.text
    (event,) = scene.audit("evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE and event.details["reason"] == BODY["reason"]
    scene.heal()
    assert scene.api.post(scene.url, OPERATOR, BODY).status_code == 200


def test_a_run_that_is_not_closed_is_409_run_state_invalid(scene: Scene) -> None:
    scene.heal()
    plan = resolve(scene.api, _reservation_of(scene))
    draft = scene.api.post(
        "/runs",
        TRAINER,
        {"stimulus_plan_id": plan["plan_id"], "range_id": scene.range_id},
    )
    assert draft.status_code == 201, draft.text
    response = scene.api.post(f"/runs/{draft.json()['id']}/evidence/recover", OPERATOR, BODY)
    assert response.status_code == 409 and response.json()["code"] == "run_state_invalid"


def _reservation_of(scene: Scene) -> str:
    return scene.record().reservation_id


def test_a_package_that_is_gone_is_409_not_404_and_is_audited(scene: Scene) -> None:
    scene.heal()
    shutil.rmtree(scene.record().result.package_dir)
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 409
    assert response.json()["code"] == "evidence_package_unavailable"
    (event,) = scene.audit("evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE


def test_a_tampered_package_is_409_evidence_integrity_failed(scene: Scene) -> None:
    scene.heal()
    root = Path(scene.record().result.package_dir)
    victim = next((root / "artifacts").glob("*"))
    victim.write_bytes(victim.read_bytes() + b" ")
    before = scene.env.services.artifacts.list("tenant-a")
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 409 and response.json()["code"] == "evidence_integrity_failed"
    assert response.json()["details"]["problems"]
    assert scene.env.services.artifacts.list("tenant-a") == before


def test_a_forged_but_self_consistent_package_is_409_recovery_package_mismatch(
    scene: Scene,
) -> None:
    import hashlib

    from cyberrange.evidence.package import EvidencePackage, PackageManifest, manifest_digest

    scene.heal()
    root = Path(scene.record().result.package_dir)
    doc = json.loads((root / "package.json").read_text("utf-8"))
    victim = doc["manifest"]["refused_by_store"][0]
    forged = b'{"forged": true}'
    (root / "artifacts" / victim).write_bytes(forged)
    entry = next(e for e in doc["manifest"]["entries"] if e["name"] == victim)
    entry["content_hash"] = "sha256:" + hashlib.sha256(forged).hexdigest()
    entry["size_bytes"] = len(forged)
    manifest = PackageManifest.parse(doc["manifest"])
    (root / "package.json").write_text(
        EvidencePackage(manifest=manifest, digest=manifest_digest(manifest)).to_json(), "utf-8"
    )
    before = scene.env.services.artifacts.list("tenant-a")
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 409 and response.json()["code"] == "recovery_package_mismatch"
    assert scene.env.services.artifacts.list("tenant-a") == before


def test_a_store_holding_different_bytes_is_409_recovery_conflict(scene: Scene) -> None:
    from cyberrange.evidence import NewArtifact

    scene.heal()
    root = Path(scene.record().result.package_dir)
    name = json.loads((root / "package.json").read_text())["manifest"]["refused_by_store"][0]
    record = scene.record()
    scene.env.services.artifacts.put(
        NewArtifact(
            tenant="tenant-a",
            reservation_id=record.reservation_id,
            correlation_id=record.correlation_id,
            run_id=record.id,
            name=name,
            kind="other",
            media_type="application/json",
        ),
        b'{"someone": "else"}',
    )
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 409 and response.json()["code"] == "recovery_conflict"
    (event,) = scene.audit("evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "recovery_conflict"


@pytest.mark.parametrize("reason", ["password=hunter2 restored", "api_key: abc123 restored"])
def test_a_secret_like_reason_is_refused_before_any_work(scene: Scene, reason: str) -> None:
    scene.heal()
    before = scene.env.services.artifacts.list("tenant-a")
    response = scene.api.post(scene.url, OPERATOR, {"reason": reason})
    assert response.status_code == 422, response.text
    assert "hunter2" not in response.text and "abc123" not in response.text
    assert scene.env.services.artifacts.list("tenant-a") == before, "no recovery ran"
    assert not scene.audit("evidence.recover.request")
    assert not scene.audit("evidence.package.recover")
    assert scene.api.post(scene.url, OPERATOR, BODY).status_code == 200  # still recoverable


@pytest.mark.parametrize("reason", [" ", "\t\n", "   "])
def test_a_blank_reason_is_refused(scene: Scene, reason: str) -> None:
    scene.heal()
    response = scene.api.post(scene.url, OPERATOR, {"reason": reason})
    assert response.status_code == 422, response.text
    assert not scene.audit("evidence.package.recover")
