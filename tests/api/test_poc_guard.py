"""T29 acceptance 1: requesting, starting or provisioning a run for a charter-bound
reservation outside the POC services is refused - through the API and when the controller or
the lifecycle is called directly."""

from __future__ import annotations

import pytest

from cyberrange.domain import AuditOutcome, RunState
from cyberrange.runs import RunRequest
from cyberrange.runs.controller import PocSessionRequiredError as RunGuardError
from cyberrange.workflow.lifecycle import PocSessionRequiredError as LifecycleGuardError

from .conftest import OPERATOR, TRAINER, Env, approve_run, approved_revision, reservation, resolve
from .poc_world import (
    PocApiWorld,
    approved_charter,
    enter_window,
    open_session,
    prepare_reservation,
    record_baseline,
    request_run,
)


@pytest.fixture
def bound(env: Env) -> PocApiWorld:
    w = open_session(env)
    enter_window(env)
    record_baseline(w)
    return w


def direct_request(w: PocApiWorld, key: str = "direct") -> RunRequest:
    plan, _ = w.services.api_store.get_stimulus_plan(w.plan_id)  # type: ignore[misc]
    revision = w.services.revisions.get(plan.topology_revision.id)
    return RunRequest(
        idempotency_key=key,
        requested_by=_trainer_principal(),
        plan=plan,
        topology_revision=revision,
        reservation_id=w.reservation_id,
        site=w.services.lifecycle.get_range(w.range_id).site,
        seed=1,
        starts_at=w.env.clock.now(),
        range_id=w.range_id,
    )


def _trainer_principal():  # type: ignore[no-untyped-def]
    from cyberrange.domain import Principal, Role

    return Principal(id=TRAINER.id, tenant="tenant-a", roles=(Role.TRAINER,))


def test_the_plain_routes_refuse_a_charter_bound_reservation(bound: PocApiWorld) -> None:
    api = bound.api
    jobs_before = len(bound.services.api_store.active_jobs())
    # /ranges: the reservation is already provisioned under its charter; a plain provision
    # is refused up front (no job is queued)
    response = api.post("/ranges", TRAINER, {"reservation_id": bound.reservation_id})
    assert response.status_code == 409
    assert response.json()["code"] == "poc_session_required"
    assert len(bound.services.api_store.active_jobs()) == jobs_before

    # /runs: refused, and no run exists
    plain = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": bound.plan_id, "range_id": bound.range_id}
    )
    assert plain.status_code == 409 and plain.json()["code"] == "poc_session_required"
    assert api.get("/runs", OPERATOR).json()["count"] == 0

    # a run made through the POC route cannot be started through /runs/{id}/start either
    run = approve_run(api, request_run(bound).json())
    start = api.post(f"/runs/{run['id']}/start", TRAINER)
    assert start.status_code == 409 and start.json()["code"] == "poc_session_required"
    assert api.get(f"/runs/{run['id']}", TRAINER).json()["state"] == "approved"
    started = api.job_of(api.post(f"/poc/runs/{run['id']}/start", TRAINER), TRAINER)
    assert started["status"] == "succeeded"


def test_the_controller_refuses_direct_calls_for_a_bound_reservation(bound: PocApiWorld) -> None:
    controller = bound.services.controller
    with pytest.raises(RunGuardError) as raised:
        controller.request_run(direct_request(bound))
    assert raised.value.code == "poc_session_required"
    assert controller.list_runs() == ()  # nothing was created

    run = approve_run(bound.api, request_run(bound).json())
    with pytest.raises(RunGuardError):
        controller.start(run["id"], actor="someone")
    assert controller.get(run["id"]).state is RunState.APPROVED
    denied = [
        e.event
        for e in bound.services.audit.query(tenant="tenant-a")
        if e.event.outcome is AuditOutcome.DENIED and e.event.action in ("run.request", "run.start")
    ]
    assert {e.action for e in denied} == {"run.request", "run.start"}


def test_the_lifecycle_refuses_a_direct_provision_of_a_bound_reservation(env: Env) -> None:
    revision = approved_revision(env.api)
    held, _ = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(env, revision)
    plan = env.services.api_store.get_execution_plan(held["id"])
    assert plan is not None
    # bind the reservation (the POC services' own sync step), without provisioning
    env.services.poc_sessions.authorize_provisioning(
        charter_id,
        reservation_id=held["id"],
        revision=env.services.revisions.get(revision["id"]),
        actor=_trainer_principal(),
        correlation_id=plan.correlation_id,
    )
    with pytest.raises(LifecycleGuardError) as raised:
        env.services.lifecycle.provision(plan, actor="operator-1")
    assert raised.value.code == "poc_session_required"
    assert env.api.get("/ranges", OPERATOR).json()["count"] == 0
    plain = env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]})
    assert plain.status_code == 409 and plain.json()["code"] == "poc_session_required"
    # the POC route is the way in
    job = env.api.job_of(
        env.api.post(
            f"/poc/reservations/{held['id']}/provision", TRAINER, {"charter_id": charter_id}
        ),
        TRAINER,
    )
    assert job["status"] == "succeeded"


def test_an_unbound_reservation_is_unaffected(env: Env) -> None:
    revision = approved_revision(env.api)
    held = reservation(env.api, revision["id"], env, TRAINER)
    plan = resolve(env.api, held["id"])
    job = env.api.job_of(env.api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["status"] == "succeeded" and plan["plan_id"]
    assert not env.services.poc_guard.refuses(held["id"])


def test_the_guard_survives_a_restart(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """With sqlite the charter binding is durable: the new process still refuses."""
    from fastapi.testclient import TestClient

    from cyberrange.api import Settings, create_app
    from cyberrange.domain import DEFAULT_EPOCH, FixedClock

    from .conftest import BIG_QUOTA, TENANT, Api
    from .conftest import Env as EnvT

    def boot() -> tuple[Api, TestClient, FixedClock]:
        clock = FixedClock(DEFAULT_EPOCH)
        settings = Settings(
            identity="test_headers",
            storage="sqlite",
            data_dir=tmp_path / "state",
            tenant_quotas={TENANT: BIG_QUOTA},
        )
        app = create_app(settings, clock=clock)
        client = TestClient(app, raise_server_exceptions=False)
        return Api(client, app.state.services), client, clock

    api, client, clock = boot()
    first = EnvT(api, api.services, clock)
    w = open_session(first)
    client.close()
    api.services.close()

    api2, client2, clock2 = boot()
    clock2.set(clock.now())
    try:
        assert api2.services.poc_guard.refuses(w.reservation_id)
        session = api2.get(f"/poc/reservations/{w.reservation_id}/session", TRAINER)
        assert session.status_code == 200 and session.json()["range_id"] == w.range_id
        plain = api2.post("/ranges", TRAINER, {"reservation_id": w.reservation_id})
        assert plain.status_code == 409 and plain.json()["code"] == "poc_session_required"
    finally:
        client2.close()
        api2.services.close()
