"""T31 items 4 and 6: plain teardown never skips a POC closeout, and a failing POC guard is a
typed, fail-closed refusal."""

from __future__ import annotations

from typing import Any

from cyberrange.domain import RangeState

from .conftest import OPERATOR, TRAINER, Env
from .poc_world import open_session, record_baseline


def test_plain_teardown_of_a_poc_range_is_refused_until_the_closeout(env: Env) -> None:
    w = open_session(env)
    record_baseline(w)
    api = w.api
    jobs_before = len(env.services.api_store.active_jobs())
    refused = api.post(f"/ranges/{w.range_id}/teardown", OPERATOR, {"reason": "skip closeout"})
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "poc_closeout_required"
    # nothing was queued and nothing was torn down: the range, the reservation and the vendor
    # access are as they were (invariant 7: access is revoked before release, by the closeout)
    assert len(env.services.api_store.active_jobs()) == jobs_before
    assert env.services.lifecycle.range_state(w.range_id) is RangeState.ACTIVE
    assert env.services.reservations.get(w.reservation_id).state.value == "held"
    denied = [
        e
        for e in env.services.audit.query(action="range.teardown")
        if e.event.subject_id == w.range_id
    ]
    assert not [e for e in denied if e.event.outcome.value == "success"]

    # the closeout is the way out, and it still works
    closeout = f"/poc/reservations/{w.reservation_id}/closeout"
    assert api.post(f"{closeout}/revoke-vendor-access", OPERATOR).status_code == 200


def test_a_plain_range_still_tears_down_as_before(env: Env) -> None:
    from .conftest import active_range

    _, _, range_id = active_range(env.api, env)
    torn = env.api.job_of(env.api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)
    assert torn["status"] == "succeeded"


def _break_the_guard(env: Env, monkeypatch: Any) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("poc store is down")

    monkeypatch.setattr(env.services.poc_store, "fetch", boom)


def test_a_store_error_in_the_poc_guard_is_typed_and_fails_closed(
    env: Env, monkeypatch: Any
) -> None:
    from .conftest import approved_revision, reservation

    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    _break_the_guard(env, monkeypatch)
    before = (
        len(env.services.api_store.active_jobs()),
        len(env.services.workflow_store.list_ranges()),
    )

    provision = api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    assert provision.status_code == 500
    assert provision.json()["code"] == "poc_guard_unavailable"
    assert held["id"] in provision.json()["details"]["reservation_id"]
    assert "poc store is down" not in provision.text  # the cause is not echoed
    after = (
        len(env.services.api_store.active_jobs()),
        len(env.services.workflow_store.list_ranges()),
    )
    assert after == before  # refused: no job, no range


def test_teardown_fails_closed_when_the_guard_cannot_be_consulted(
    env: Env, monkeypatch: Any
) -> None:
    from .conftest import active_range

    _, _, range_id = active_range(env.api, env)
    _break_the_guard(env, monkeypatch)
    refused = env.api.post(f"/ranges/{range_id}/teardown", OPERATOR, {})
    assert refused.status_code == 500 and refused.json()["code"] == "poc_guard_unavailable"
    assert env.services.lifecycle.range_state(range_id) is RangeState.ACTIVE
