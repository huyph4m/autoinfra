"""T45 acceptance 9 (T37): `recovery_unbound` is 409; a down evidence store is 503 + Retry-After."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cyberrange.api.errors import ServiceUnavailableError, domain_problem, status_for
from cyberrange.domain import AuditOutcome, DomainValidationError
from cyberrange.evidence import EvidenceStoreUnavailableError

from ..conftest import OPERATOR, World
from ..test_t36_evidence_recover import BODY, Scene, scene  # noqa: F401  (fixture)


def test_status_mapping() -> None:
    assert status_for(DomainValidationError("x", code="recovery_unbound")) == 409
    assert status_for(DomainValidationError("x", code="something_else")) == 422
    assert status_for(ServiceUnavailableError("down", code="evidence_store_unavailable")) == 503
    response = domain_problem(ServiceUnavailableError("down", retry_after_seconds=17))
    assert response.status_code == 503 and response.headers["retry-after"] == "17"


def _recover(world: World, **kw: Any) -> Any:
    run = world.ids["run"]
    return world.api.post(f"/runs/{run}/evidence/recover", OPERATOR, BODY, **kw)


def _events(world: World, action: str) -> list[Any]:
    return [
        r.event
        for r in world.services.audit.query(subject_id=world.ids["run"])
        if r.event.action == action
    ]


def test_recovery_unbound_answers_409_not_422_and_is_audited(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*a: Any, **k: Any) -> Any:
        raise DomainValidationError(
            "the package names no reservation to bind recovered artifacts to",
            code="recovery_unbound",
        )

    monkeypatch.setattr(world.services.controller, "recover_evidence", refuse)
    response = _recover(world)
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "recovery_unbound"
    (event,) = _events(world, "evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "recovery_unbound"


@pytest.mark.parametrize(
    "failure",
    [OSError("disk gone"), EvidenceStoreUnavailableError("probe failed")],
    ids=["os_error", "write_probe"],
)
def test_a_down_store_answers_503_with_retry_after_and_no_idempotency_poison(
    world: World, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    calls: list[int] = []

    def flaky(*a: Any, **k: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise failure
        return SimpleNamespace(
            run_id=world.ids["run"],
            package_id="pkg_x",
            recovered=(),
            already_present=(),
            artifact_ids=(),
        )

    monkeypatch.setattr(world.services.controller, "recover_evidence", flaky)
    key = {"Idempotency-Key": "recover-503"}
    down = _recover(world, headers=key)
    assert down.status_code == 503, down.text
    body = down.json()
    assert body["code"] == "evidence_store_unavailable" and body["status"] == 503
    assert int(down.headers["retry-after"]) > 0
    assert "disk gone" not in down.text and "probe failed" not in down.text
    (event,) = _events(world, "evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE
    assert event.details["result"] == "evidence_store_unavailable"
    # the failed attempt was not recorded: the same key succeeds once the store is back
    again = _recover(world, headers=key)
    assert again.status_code == 200, again.text


def test_a_store_that_is_still_down_is_503_audited_and_writes_nothing(scene: Scene) -> None:  # noqa: F811
    before = scene.env.services.artifacts.list("tenant-a")
    response = scene.api.post(scene.url, OPERATOR, BODY)
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "evidence_store_unavailable"
    assert int(response.headers["retry-after"]) > 0
    assert response.headers["content-type"].startswith("application/problem+json")
    assert scene.env.services.artifacts.list("tenant-a") == before  # nothing written
    (event,) = scene.audit("evidence.recover.request")
    assert event.outcome is AuditOutcome.FAILURE
    assert event.details["result"] == "evidence_store_unavailable"
    scene.heal()
    assert scene.api.post(scene.url, OPERATOR, BODY).status_code == 200  # still recoverable
