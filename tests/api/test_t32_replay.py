"""T32 item 3 (T29 nit 2): Idempotency-Key replay for the POC routes that queue work or create
runs. A repeat with the same key and body returns the first response and creates nothing."""

from __future__ import annotations

from typing import Any

from .conftest import OPERATOR, TRAINER, Env, approve_run, approved_revision
from .poc_world import (
    PocApiWorld,
    approved_charter,
    enter_window,
    open_session,
    prepare_reservation,
    provision_session,
    record_baseline,
)


def _same(first: Any, second: Any, code: int) -> None:
    assert first.status_code == second.status_code == code, (first.text, second.text)
    assert first.headers["idempotent-replayed"] == "false"
    assert second.headers["idempotent-replayed"] == "true"
    assert second.json() == first.json()


def test_poc_provision_replays_under_a_key(env: Env) -> None:
    revision = approved_revision(env.api)
    held, _plan = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(env, revision)
    path = f"/poc/reservations/{held['id']}/provision"
    headers = {"Idempotency-Key": "prov-1"}
    first = env.api.post(path, TRAINER, {"charter_id": charter_id}, headers=headers)
    second = env.api.post(path, TRAINER, {"charter_id": charter_id}, headers=headers)
    _same(first, second, 202)
    assert env.api.job_of(first, TRAINER)["status"] == "succeeded"
    assert env.api.get("/ranges", OPERATOR).json()["count"] == 1


def test_poc_run_request_and_start_replay_under_a_key(env: Env) -> None:
    w = open_session(env)
    assert record_baseline(w).status_code == 200
    runs_path = f"/poc/reservations/{w.reservation_id}/runs"
    body = {"stimulus_plan_id": w.plan_id, "seed": 3}
    headers = {"Idempotency-Key": "run-1"}
    first = w.api.post(runs_path, TRAINER, body, headers=headers)
    second = w.api.post(runs_path, TRAINER, body, headers=headers)
    _same(first, second, 201)
    assert len(env.services.controller.list_runs()) == 1

    run = approve_run(w.api, first.json())
    start = f"/poc/runs/{run['id']}/start"
    start_headers = {"Idempotency-Key": "start-1"}
    one = w.api.post(start, TRAINER, headers=start_headers)
    two = w.api.post(start, TRAINER, headers=start_headers)
    _same(one, two, 202)
    assert w.api.job_of(one, TRAINER)["status"] == "succeeded"
    assert len(env.services.controller.list_runs()) == 1


def _close_out_to_release(w: PocApiWorld) -> str:
    api = w.api
    closeout = f"/poc/reservations/{w.reservation_id}/closeout"
    assert api.post(f"{closeout}/revoke-vendor-access", OPERATOR).status_code == 200
    assert api.post(f"{closeout}/evidence-retained", OPERATOR).status_code == 200
    assert api.job_of(api.post(f"/ranges/{w.range_id}/reset", TRAINER), TRAINER)["status"] == (
        "succeeded"
    )
    assert api.post(f"{closeout}/restore", OPERATOR, {}).status_code == 200
    from .poc_world import LICENCE, SECRET_REF

    secrets = api.post(f"{closeout}/secrets-removed", OPERATOR, {"removed": [SECRET_REF]})
    assert secrets.status_code == 200
    licences = api.post(f"{closeout}/licences-removed", OPERATOR, {"removed": [LICENCE]})
    assert licences.status_code == 200
    return f"{closeout}/release"


def test_poc_release_replays_under_a_key(env: Env) -> None:
    w = open_session(env)
    release = _close_out_to_release(w)
    headers = {"Idempotency-Key": "release-1"}
    first = w.api.post(release, OPERATOR, headers=headers)
    second = w.api.post(release, OPERATOR, headers=headers)
    _same(first, second, 202)
    job = w.api.job_of(first, OPERATOR)
    assert job["status"] == "succeeded" and job["result"]["state"] == "archived"
    assert w.api.get("/ranges", OPERATOR).json()["count"] == 1  # one range, torn down once


def test_bakeoff_create_replays_under_a_key(env: Env) -> None:
    revision = approved_revision(env.api)
    held_a, plan_a = prepare_reservation(env, revision)
    held_b, plan_b = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(env, revision)
    a = provision_session(env, revision, held_a, plan_a, charter_id)
    b = provision_session(env, revision, held_b, plan_b, charter_id)
    body = {
        "charter_id": charter_id,
        "test_case_id": "tcs_ipsBaselineHttp",
        "seed": 5,
        "candidates": [
            {
                "id": "cand-a",
                "vendor": "acme",
                "product": "shield",
                "version": "1",
                "reservation_id": a.reservation_id,
            },
            {
                "id": "cand-b",
                "vendor": "other",
                "product": "guard",
                "version": "2",
                "reservation_id": b.reservation_id,
            },
        ],
    }
    headers = {"Idempotency-Key": "bake-1"}
    first = env.api.post("/poc/bakeoffs", TRAINER, body, headers=headers)
    second = env.api.post("/poc/bakeoffs", TRAINER, body, headers=headers)
    _same(first, second, 201)
    assert len(env.services.controller.list_runs()) == 2  # one draft run per candidate, once
