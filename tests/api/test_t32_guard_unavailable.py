"""T32 item 6: the guard raises ``poc_guard_unavailable`` itself, so the plain run routes
(not only the range routes) fail closed with the typed error."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, RunState

from .conftest import TRAINER, Env, active_range, approve_run, resolve


def test_the_plain_run_routes_fail_closed_when_the_guard_cannot_be_consulted(
    env: Env, monkeypatch: Any
) -> None:
    api = env.api
    _revision, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))  # the reservation window opens
    run = api.post("/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id})
    assert run.status_code == 201, run.text
    approved = approve_run(api, run.json())

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("poc store is down")

    monkeypatch.setattr(env.services.poc_store, "fetch", boom)
    before = len(env.services.controller.list_runs())

    create = api.post("/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id})
    assert create.status_code == 500 and create.json()["code"] == "poc_guard_unavailable"
    assert "poc store is down" not in create.text
    assert len(env.services.controller.list_runs()) == before

    start = api.post(f"/runs/{approved['id']}/start", TRAINER)
    assert start.status_code == 500 and start.json()["code"] == "poc_guard_unavailable"
    assert env.services.controller.get(approved["id"]).state is RunState.APPROVED
