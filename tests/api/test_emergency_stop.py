"""Acceptance 5: the emergency stop endpoint stops a running run and is restricted to
authorised roles. The run is held mid-execution by a tick hook, so the stop really races a
live background run."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH

from .conftest import (
    AUDITOR,
    EVALUATOR,
    OPERATOR,
    SEC_APPROVER,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    active_range,
    approve_run,
    resolve,
)


def start_held_run(make_env: Any) -> tuple[Env, dict[str, Any], threading.Event, str]:
    entered, release = threading.Event(), threading.Event()

    def hook(run_id: str, phase: Any, elapsed: int) -> None:
        entered.set()
        release.wait(30)

    env = make_env(tick_hook=hook)
    api = env.api
    _, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    run = api.post(
        "/runs",
        TRAINER,
        {"stimulus_plan_id": plan["plan_id"], "range_id": range_id, "seed": 5},
    ).json()
    run = approve_run(api, run)
    started = api.post(f"/runs/{run['id']}/start", TRAINER)
    assert started.status_code == 202
    assert entered.wait(15), "the run never reached its first monitor tick"
    return env, run, release, started.json()["id"]


def test_stop_halts_a_running_run_and_keeps_its_evidence(make_env: Any) -> None:
    env, run, release, job_id = start_held_run(make_env)
    api = env.api
    # still running: the job is not finished and the run is not closed
    assert api.get(f"/jobs/{job_id}", TRAINER).json()["status"] == "running"
    live = api.get(f"/runs/{run['id']}", TRAINER).json()
    assert live["state"] not in ("closed", "stopped") and live["stop"] is None

    # roles without stop authority are refused and the run keeps going
    for who in (TRAINEE, AUDITOR, EVALUATOR):
        refused = api.post(f"/runs/{run['id']}/stop", who, {"reason": "nope"})
        assert refused.status_code == 403, (who.id, refused.text)
    assert api.get(f"/runs/{run['id']}", TRAINER).json()["stop"] is None
    refused_events = env.services.audit.query(action="policy.authorization")
    assert any(e.event.actor == TRAINEE.id for e in refused_events)

    # a stop authority stops it, synchronously, while the run is mid-flight
    stopped = api.post(f"/runs/{run['id']}/stop", OPERATOR, {"reason": "operator abort"})
    assert stopped.status_code == 200, stopped.text
    view = stopped.json()
    assert view["state"] == "stopped" and view["stop"]["requested_by"] == OPERATOR.id
    assert view["stop"]["source"] == "operator" and view["end_condition"] == "stopped"

    # a second stop is a no-op that keeps the first stop record
    again = api.post(f"/runs/{run['id']}/stop", SEC_APPROVER, {"reason": "second"})
    assert again.status_code == 200 and again.json()["stop"] == view["stop"]

    # let the driver observe the halt: the run closes, the job ends, evidence is kept
    release.set()
    job = api.wait_job(job_id, TRAINER)
    assert job["status"] == "succeeded" and job["result"]["state"] == "closed"
    assert job["result"]["end_condition"] == "stopped"
    assert job["result"]["validity"] != "valid"  # a stopped run is never a pass
    final = api.get(f"/runs/{run['id']}", TRAINER).json()
    assert final["state"] == "closed" and final["end_condition"] == "stopped"
    assert final["result"]["package_verified"] is True
    evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
    assert evidence["verified"] is True and evidence["validity"] != "valid"
    timeline = api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
    assert timeline["stop"]["reason"] == "operator abort"
    assert "stopped" in {t["to_state"] for t in timeline["transitions"]}
    actions = [
        e.event.action for e in env.services.audit.query(correlation_id=run_correlation(final, env))
    ]
    assert "run.emergency_stop" in actions


def run_correlation(view: dict[str, Any], env: Env) -> str:
    return env.services.controller.get(view["id"]).correlation_id


def test_a_reservation_member_trainer_may_stop_their_own_run(make_env: Any) -> None:
    env, run, release, job_id = start_held_run(make_env)
    stopped = env.api.post(f"/runs/{run['id']}/stop", TRAINER, {"reason": "trainer abort"})
    assert stopped.status_code == 200 and stopped.json()["state"] == "stopped"
    release.set()
    assert env.api.wait_job(job_id, TRAINER)["status"] == "succeeded"


def test_a_stop_is_never_blocked_by_the_reservation_window(make_env: Any) -> None:
    env, run, release, job_id = start_held_run(make_env)
    env.clock.set(DEFAULT_EPOCH + timedelta(days=30))  # long after the window closed
    stopped = env.api.post(f"/runs/{run['id']}/stop", OPERATOR, {"reason": "late"})
    assert stopped.status_code == 200 and stopped.json()["state"] == "stopped"
    release.set()
    env.api.wait_job(job_id, TRAINER)


def test_stopping_a_run_that_never_started_closes_it(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    run = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id}
    ).json()
    stopped = api.post(f"/runs/{run['id']}/stop", OPERATOR, {"reason": "withdrawn"})
    assert stopped.status_code == 200
    body = stopped.json()
    assert body["state"] == "closed" and body["end_condition"] == "stopped"
    assert body["result"]["validity"] != "valid"
    # an approved-but-unstarted run can no longer be started
    start = api.post(f"/runs/{run['id']}/start", TRAINER)
    assert start.status_code == 202  # accepted: the start of a closed run is a no-op job
    job = api.wait_job(start.json()["id"], TRAINER)
    assert job["result"]["state"] == "closed"


def test_stop_requires_a_reason_and_an_identity(env: Env) -> None:
    api = env.api
    assert api.post("/runs/run_000001/stop", None, {"reason": "x"}).status_code == 401
    empty = api.post("/runs/run_000001/stop", OPERATOR, {"reason": ""})
    assert empty.status_code == 422 and empty.json()["code"] == "request_invalid"
    unknown = api.post("/runs/run_000001/stop", OPERATOR, {"reason": "x"})
    assert unknown.status_code == 404
    stranger = Who("op-b", OPERATOR.roles, "tenant-b")
    assert api.post("/runs/run_000001/stop", stranger, {"reason": "x"}).status_code == 404
