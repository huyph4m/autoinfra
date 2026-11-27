"""Long-running operations: 202 + job resource, no blocked request thread, honest failures."""

from __future__ import annotations

import threading
from typing import Any

from cyberrange.api import Settings
from cyberrange.api.store import JobRecord, JobStatus
from cyberrange.domain import InvariantViolationError
from cyberrange.workflow import WorkflowStateError

from .conftest import (
    OPERATOR,
    OTHER_ADMIN,
    TENANT,
    TRAINEE,
    TRAINER,
    Env,
    approved_revision,
    reservation,
)


def prepared(env: Env) -> dict[str, Any]:
    revision = approved_revision(env.api)
    return reservation(env.api, revision["id"], env)


def test_provision_answers_202_while_the_work_is_still_running(env: Env, monkeypatch: Any) -> None:
    api = env.api
    held = prepared(env)
    entered, release = threading.Event(), threading.Event()
    real = env.services.lifecycle.provision

    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(env.services.lifecycle, "provision", slow)
    response = api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    # the request thread is free: we got an answer although provisioning has not finished
    assert response.status_code == 202
    job = response.json()
    assert job["status"] in ("queued", "running") and job["result"] is None
    assert response.headers["location"] == f"/api/v1/jobs/{job['id']}"
    assert entered.wait(10)
    assert api.get(f"/jobs/{job['id']}", TRAINER).json()["status"] == "running"
    assert api.get("/health").status_code == 200  # the API keeps serving meanwhile

    # asking again while it runs returns the same job, never a second provisioning
    again = api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    assert again.status_code == 202 and again.json()["id"] == job["id"]

    release.set()
    done = api.wait_job(job["id"], TRAINER)
    assert done["status"] == "succeeded" and done["result"]["state"] == "active"
    assert done["error"] is None


def test_a_domain_failure_becomes_a_failed_job_with_the_problem_shape(
    env: Env, monkeypatch: Any
) -> None:
    held = prepared(env)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise WorkflowStateError("cannot provision now", code="provision_refused", details={"a": 1})

    monkeypatch.setattr(env.services.lifecycle, "provision", refuse)
    job = env.api.job_of(env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["status"] == "failed" and job["result"] is None
    error = job["error"]
    assert error["code"] == "provision_refused" and error["status"] == 409
    assert error["details"] == {"a": 1} and error["type"].endswith("provision_refused")


def test_an_unexpected_failure_is_a_generic_job_error(env: Env, monkeypatch: Any) -> None:
    held = prepared(env)

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(env.services.lifecycle, "provision", explode)
    job = env.api.job_of(env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["status"] == "failed" and job["error"]["code"] == "internal_error"
    assert "secret internal detail" not in str(job)


def test_an_invariant_violation_in_a_job_is_redacted(env: Env, monkeypatch: Any) -> None:
    held = prepared(env)

    def corrupt(*args: Any, **kwargs: Any) -> Any:
        raise InvariantViolationError("row 9 corrupt", code="corrupt_history")

    monkeypatch.setattr(env.services.lifecycle, "provision", corrupt)
    job = env.api.job_of(env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["error"]["code"] == "corrupt_history" and "row 9" not in str(job)


def test_a_failed_job_can_be_retried(env: Env, monkeypatch: Any) -> None:
    api = env.api
    held = prepared(env)
    real = env.services.lifecycle.provision
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise WorkflowStateError("transient", code="transient")
        return real(*args, **kwargs)

    monkeypatch.setattr(env.services.lifecycle, "provision", flaky)
    first = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert first["status"] == "failed"
    second = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert second["status"] == "succeeded" and second["id"] != first["id"]


def test_jobs_are_tenant_scoped_and_authorized(env: Env) -> None:
    api = env.api
    held = prepared(env)
    response = api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    job_id = response.json()["id"]
    api.wait_job(job_id, TRAINER)
    assert api.get(f"/jobs/{job_id}", OTHER_ADMIN).status_code == 404
    assert api.get(f"/jobs/{job_id}", TRAINEE).status_code == 403
    assert api.get(f"/jobs/{job_id}", OPERATOR).status_code == 200  # range.view for operators
    assert api.get("/jobs/op_424242", TRAINER).status_code == 404
    assert api.get("/jobs/whatever", TRAINER).status_code == 404


def test_the_inline_executor_finishes_before_the_response(make_env: Any) -> None:
    env = make_env(
        settings=Settings(
            identity="test_headers",
            job_executor="inline",
            tenant_quotas={TENANT: {"vcpu": 1000, "memory_mb": 10_000_000, "storage_gb": 100_000}},
        )
    )
    held = prepared(env)
    response = env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    assert response.status_code == 202 and response.json()["status"] == "succeeded"


def test_jobs_left_running_by_a_dead_process_are_marked_interrupted(env: Env) -> None:
    store, runner = env.services.api_store, env.services.jobs
    now = env.clock.now()
    for status, job_id in ((JobStatus.RUNNING, "op_900001"), (JobStatus.QUEUED, "op_900002")):
        store.put_job(
            JobRecord(
                id=job_id,
                tenant=TENANT,
                requested_by="trainer-1",
                kind="range.provision",
                subject_type="reservation",
                subject_id="res_000900",
                reservation_id=None,
                view_action="range.view",
                status=status,
                created_at=now,
                updated_at=now,
            )
        )
    assert runner.recover_interrupted() == 2
    for job_id in ("op_900001", "op_900002"):
        job = store.get_job(job_id)
        assert job is not None and job.status is JobStatus.FAILED
        assert job.error is not None and job.error["code"] == "interrupted"
    assert runner.recover_interrupted() == 0


def test_cancel_is_refused_while_a_provision_is_running(env: Env, monkeypatch: Any) -> None:
    api = env.api
    held = prepared(env)
    entered, release = threading.Event(), threading.Event()
    real = env.services.lifecycle.provision

    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(env.services.lifecycle, "provision", slow)
    job = api.post("/ranges", TRAINER, {"reservation_id": held["id"]}).json()
    assert entered.wait(10)
    refused = api.post(f"/reservations/{held['id']}/cancel", TRAINER)
    assert refused.status_code == 409 and refused.json()["code"] == "reservation_busy"
    assert refused.json()["details"]["jobs"] == [job["id"]]
    assert api.get(f"/reservations/{held['id']}", TRAINER).json()["state"] == "held"
    assert env.services.allocations.list(reservation_id=held["id"])
    release.set()
    assert api.wait_job(job["id"], TRAINER)["status"] == "succeeded"


def test_a_cancel_that_wins_the_race_fails_the_provision_job(env: Env, monkeypatch: Any) -> None:
    api = env.api
    held = prepared(env)
    deferred: list[Any] = []
    monkeypatch.setattr(
        env.services.jobs._executor, "submit", lambda fn, *a, **k: deferred.append((fn, a, k))
    )
    job = api.post("/ranges", TRAINER, {"reservation_id": held["id"]}).json()
    assert job["status"] == "queued" and len(deferred) == 1
    # the cancel lands between acceptance and the job body (bypassing the busy check)
    env.services.reservations.release(held["id"], actor="test", reason="cancelled")
    fn, args, kwargs = deferred[0]
    fn(*args, **kwargs)
    done = api.get(f"/jobs/{job['id']}", TRAINER).json()
    assert done["status"] == "failed" and done["error"]["code"] == "reservation_closed"
    assert env.services.workflow_store.list_ranges() == ()
    assert env.services.provider.inventory() == ()
