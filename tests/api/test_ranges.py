"""Range routes: state, reset, teardown replay, reconcile."""

from __future__ import annotations

from datetime import timedelta

from cyberrange.domain import DEFAULT_EPOCH

from .conftest import (
    ADMIN,
    AUDITOR,
    OPERATOR,
    OTHER_ADMIN,
    TRAINEE,
    TRAINER,
    Env,
    active_range,
)


def test_the_range_view_reports_state_and_its_transitions(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    view = api.get(f"/ranges/{range_id}", AUDITOR).json()
    assert view["state"] == "active" and view["reservation_id"] == held["id"]
    states = [t["to_state"] for t in view["transitions"]]
    assert states[0] == "draft" or states[0] == "validating"
    assert states[-1] == "active" and "provisioning" in states
    assert view["checkpoint"]["snapshot"] == "ready" and view["checkpoint"]["workloads"]
    assert view["provision_workflow_id"] and view["teardown_workflow_id"] is None
    assert api.get("/ranges", ADMIN).json()["count"] == 1
    assert api.get(f"/ranges/{range_id}", TRAINEE).status_code == 403
    assert api.get(f"/ranges/{range_id}", OTHER_ADMIN).status_code == 404


def test_reset_reverts_an_active_range_inside_the_window(env: Env) -> None:
    api = env.api
    _, _, range_id = active_range(api, env)
    assert api.post(f"/ranges/{range_id}/reset", TRAINER).status_code == 403  # window not open
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    assert api.post(f"/ranges/{range_id}/reset", TRAINEE).status_code == 403
    job = api.job_of(api.post(f"/ranges/{range_id}/reset", TRAINER), TRAINER)
    assert job["status"] == "succeeded", job
    assert job["result"] == {"range_id": range_id, "state": "active"}
    states = [t["to_state"] for t in api.get(f"/ranges/{range_id}", TRAINER).json()["transitions"]]
    assert states.count("configuring") == 1  # provisioning only: reset no longer uses it
    assert states[-4:] == ["active", "resetting", "readiness_verification", "active"]
    assert states.count("resetting") == 1


def test_reset_of_a_torn_down_range_is_refused_up_front(env: Env) -> None:
    api = env.api
    _, _, range_id = active_range(api, env)
    api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    refused = api.post(f"/ranges/{range_id}/reset", TRAINER)
    # the teardown released the reservation: the policy itself refuses (T31), before any range
    # state is disclosed
    assert refused.status_code == 403 and refused.json()["code"] == "policy_denied"
    assert "released" in refused.json()["detail"]


def test_a_second_teardown_replays_the_outcome(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    first = api.job_of(
        api.post(f"/ranges/{range_id}/teardown", OPERATOR, {"reason": "done"}), OPERATOR
    )
    second = api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    assert first["status"] == second["status"] == "succeeded" and first["id"] != second["id"]
    assert second["result"]["state"] == "archived"
    assert second["result"]["reservation_released"] is True
    assert second["result"]["already_absent"] == first["result"]["already_absent"]
    assert env.services.provider.inventory(held["id"]) == ()
    assert len(env.services.workflow_store.list_workflows()) == 2  # one provision, one teardown


def test_teardown_is_for_members_and_operators(env: Env) -> None:
    api = env.api
    _, _, range_id = active_range(api, env)
    assert api.post(f"/ranges/{range_id}/teardown", TRAINEE, {}).status_code == 403
    assert api.post(f"/ranges/{range_id}/teardown", AUDITOR, {}).status_code == 403
    assert api.post(f"/ranges/{range_id}/teardown", OTHER_ADMIN, {}).status_code == 404
    bad = api.post(f"/ranges/{range_id}/teardown", TRAINER, {"reason": ""})
    assert bad.status_code == 422
    assert api.get(f"/ranges/{range_id}", TRAINER).json()["state"] == "active"


def test_reconcile_is_read_only_and_operator_only(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    before = env.services.provider.inventory(held["id"])
    assert api.post(f"/ranges/{range_id}/reconcile", TRAINER).status_code == 403
    report = api.post(f"/ranges/{range_id}/reconcile", OPERATOR).json()
    assert report["clean"] is True and report["orphans"] == [] and report["missing"] == []
    assert report["matched"] > 0 and report["site"] == "mock-1"
    assert env.services.provider.inventory(held["id"]) == before  # nothing was touched
