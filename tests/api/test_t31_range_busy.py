"""T31 item 3: teardown and reset are refused (409 ``range_busy``) while the reservation has an
active job or a run that is not closed, so a run can never close ``valid`` on a range that was
destroyed or reverted under it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, RangeState

from .conftest import OPERATOR, TRAINER, Env, active_range, resolve
from .test_emergency_stop import start_held_run


def test_teardown_and_reset_are_refused_while_a_run_is_executing(make_env: Any) -> None:
    env, run, release, job_id = start_held_run(make_env)
    try:
        _busy_while_executing(env, run, release, job_id)
    finally:
        release.set()  # a failing assertion must not leave the held run hanging pytest


def _busy_while_executing(env: Env, run: dict[str, Any], release: Any, job_id: str) -> None:
    api = env.api
    range_id = api.get(f"/runs/{run['id']}", TRAINER).json()["range_id"]
    held = api.get(f"/runs/{run['id']}", TRAINER).json()["reservation_id"]

    for verb, body, who in (("teardown", {}, OPERATOR), ("reset", None, TRAINER)):
        refused = api.post(f"/ranges/{range_id}/{verb}", who, body)
        assert refused.status_code == 409, (verb, refused.text)
        assert refused.json()["code"] == "range_busy"
        busy = refused.json()["details"]["busy"]
        assert f"run:{run['id']}" in busy and f"job:{job_id}" in busy

    # nothing happened to the range or the reservation
    assert api.get(f"/ranges/{range_id}", OPERATOR).json()["state"] == "active"
    assert api.get(f"/reservations/{held}", OPERATOR).json()["state"] == "held"

    # the run finishes undisturbed, valid on an intact range
    release.set()
    job = api.wait_job(job_id, TRAINER)
    assert job["status"] == "succeeded" and job["result"]["state"] == "closed"
    assert job["result"]["validity"] == "valid"
    final = api.get(f"/runs/{run['id']}", TRAINER).json()
    assert final["result"]["package_verified"] is True

    # once nothing is active the same requests are accepted
    reset = api.job_of(api.post(f"/ranges/{range_id}/reset", TRAINER), TRAINER)
    assert reset["status"] == "succeeded"
    torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)
    assert torn["status"] == "succeeded" and torn["result"]["reservation_released"] is True
    evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
    assert evidence["verified"] is True  # evidence survives (invariant 5)


def test_stopping_the_run_first_is_the_explicit_way_through(make_env: Any) -> None:
    env, run, release, job_id = start_held_run(make_env)
    try:
        _stop_first(env, run, release, job_id)
    finally:
        release.set()


def _stop_first(env: Env, run: dict[str, Any], release: Any, job_id: str) -> None:
    api = env.api
    range_id = api.get(f"/runs/{run['id']}", TRAINER).json()["range_id"]
    assert api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}).status_code == 409
    stopped = api.post(f"/runs/{run['id']}/stop", OPERATOR, {"reason": "operator abort"})
    assert stopped.status_code == 200
    # the stopped run is not closed until its driver observes the halt: still busy
    assert api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}).status_code == 409
    release.set()
    api.wait_job(job_id, TRAINER)
    torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)
    assert torn["status"] == "succeeded"
    assert api.get(f"/runs/{run['id']}", TRAINER).json()["result"]["validity"] != "valid"


def test_a_run_that_is_not_closed_blocks_even_without_a_job(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    run = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id}
    ).json()
    assert run["state"] != "closed"
    assert not env.services.api_store.active_jobs()  # a run record only, as after a restart
    refused = api.post(f"/ranges/{range_id}/teardown", OPERATOR, {})
    assert refused.status_code == 409 and refused.json()["code"] == "range_busy"
    assert refused.json()["details"]["busy"] == [f"run:{run['id']}"]
    assert api.post(f"/ranges/{range_id}/reset", TRAINER).status_code == 409
    # closing the run (the withdrawal path) frees the range
    assert api.post(f"/runs/{run['id']}/stop", OPERATOR, {"reason": "withdrawn"}).status_code == 200
    assert (
        api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)["status"]
        == "succeeded"
    )


def test_a_repeat_of_the_same_teardown_is_not_busy(env: Env) -> None:
    api = env.api
    _, _, range_id = active_range(api, env)
    first = api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)
    again = api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)
    assert first["status"] == again["status"] == "succeeded"


def _check_in_job_recheck(env: Env, verb: str) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    deferred: list[Any] = []
    original = env.services.jobs._executor.submit
    env.services.jobs._executor.submit = lambda fn, *a, **k: deferred.append((fn, a, k))  # type: ignore[method-assign]
    try:
        who, body = (OPERATOR, {}) if verb == "teardown" else (TRAINER, None)
        accepted = api.post(f"/ranges/{range_id}/{verb}", who, body)
        assert accepted.status_code == 202 and len(deferred) == 1
        job_id = accepted.json()["id"]
        # a run appears after the request was accepted and before the job body runs
        run = api.post(
            "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id}
        )
        assert run.status_code == 201, run.text
        fn, args, kwargs = deferred[0]
        fn(*args, **kwargs)
    finally:
        env.services.jobs._executor.submit = original  # type: ignore[method-assign]
    job = api.get(f"/jobs/{job_id}", who).json()
    assert job["status"] == "failed" and job["error"]["code"] == "range_busy", job
    assert f"run:{run.json()['id']}" in job["error"]["details"]["busy"]
    # nothing was torn down or reset
    assert env.services.lifecycle.range_state(range_id) is RangeState.ACTIVE
    assert env.services.reservations.get(held["id"]).state.value == "held"
    transitions = [
        t["to_state"] for t in api.get(f"/ranges/{range_id}", OPERATOR).json()["transitions"]
    ]
    assert transitions.count("configuring") == 1  # provisioned once, never reverted


def test_a_teardown_job_rechecks_for_a_run_that_appeared_after_acceptance(env: Env) -> None:
    _check_in_job_recheck(env, "teardown")


def test_a_reset_job_rechecks_for_a_run_that_appeared_after_acceptance(env: Env) -> None:
    _check_in_job_recheck(env, "reset")
