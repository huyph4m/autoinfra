"""Acceptance 4: repeating a mutating request with the same Idempotency-Key returns the same
resource and never does the work twice."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api.store import (
    ApiStore,
    IdempotencyState,
    InMemoryApiStore,
    SqliteApiStore,
)
from cyberrange.domain import DEFAULT_EPOCH
from cyberrange.inventory import ReservationState

from .conftest import (
    ADMIN,
    AUTHOR,
    OPERATOR,
    TRAINER,
    Api,
    Env,
    World,
    active_range,
    approved_revision,
    instantiate,
    reservation,
    resolve,
    window,
)

KEY = {"Idempotency-Key": "client-key-1"}


def test_topology_create_replays_the_same_revision(api: Api) -> None:
    document = instantiate(api)
    first = api.post("/topologies", AUTHOR, {"topology": document}, headers=KEY)
    second = api.post("/topologies", AUTHOR, {"topology": document}, headers=KEY)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert first.headers["idempotent-replayed"] == "false"
    assert second.headers["idempotent-replayed"] == "true"
    assert second.headers["location"] == first.headers["location"]
    assert api.get("/topologies", AUTHOR).json()["count"] == 1
    assert (
        len(api.get(f"/topologies/{first.json()['topology_id']}/revisions", AUTHOR).json()["items"])
        == 1
    )


def test_without_a_key_every_request_creates_a_new_resource(api: Api) -> None:
    document = instantiate(api)
    ids = {api.post("/topologies", AUTHOR, {"topology": document}).json()["id"] for _ in range(2)}
    assert len(ids) == 2


def test_the_same_key_with_a_different_body_is_a_conflict(api: Api) -> None:
    document = instantiate(api)
    api.post("/topologies", AUTHOR, {"topology": document, "comment": "one"}, headers=KEY)
    other = api.post("/topologies", AUTHOR, {"topology": document, "comment": "two"}, headers=KEY)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"
    assert api.get("/topologies", AUTHOR).json()["count"] == 1


def test_keys_are_private_to_the_caller_and_the_route(api: Api) -> None:
    document = instantiate(api)
    mine = api.post("/topologies", AUTHOR, {"topology": document}, headers=KEY).json()
    other_user = api.post("/topologies", ADMIN_AUTHOR, {"topology": document}, headers=KEY).json()
    assert mine["id"] != other_user["id"]  # the same key from another principal is another request
    # the same key on another resource is another request too
    a = api.post(f"/revisions/{mine['id']}/approve", AUTHOR, {}, headers=KEY)
    b = api.post(f"/revisions/{other_user['id']}/approve", AUTHOR, {}, headers=KEY)
    assert a.status_code == b.status_code == 200 and a.json()["id"] != b.json()["id"]


ADMIN_AUTHOR = ADMIN.__class__("author-2", AUTHOR.roles)


def test_a_replayed_approval_returns_the_original_answer_not_a_conflict(api: Api) -> None:
    draft = api.post("/topologies", AUTHOR, {"topology": instantiate(api)}).json()
    first = api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {}, headers=KEY)
    again = api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {}, headers=KEY)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    unkeyed = api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {})
    assert unkeyed.status_code == 409  # without a key the second approval is a real conflict


def test_reservation_replay_allocates_once(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    body = {"revision_id": revision["id"], "window": window(env)}
    first = api.post("/reservations", TRAINER, body, headers=KEY)
    second = api.post("/reservations", TRAINER, body, headers=KEY)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    held = env.services.reservations.list(state=ReservationState.HELD)
    assert [r.id for r in held] == [first.json()["id"]]
    live = env.services.allocations.list(reservation_id=first.json()["id"])
    assert len(live) == len(first.json()["allocations"])
    unkeyed = api.post("/reservations", TRAINER, body)
    assert unkeyed.json()["id"] != first.json()["id"]  # contrast: no key, a second reservation


def test_provision_replay_is_the_same_job_and_one_workflow(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    body = {"reservation_id": held["id"]}
    first = api.post("/ranges", TRAINER, body, headers=KEY)
    second = api.post("/ranges", TRAINER, body, headers=KEY)
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    api.wait_job(first.json()["id"], TRAINER)
    assert len(env.services.workflow_store.list_ranges()) == 1
    assert len(env.services.workflow_store.list_workflows()) == 1


def test_provisioning_again_without_a_key_does_not_create_a_second_range(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    again = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert again["result"]["range_id"] == range_id and again["result"]["state"] == "active"
    assert len(env.services.workflow_store.list_ranges()) == 1


def test_run_replay_is_the_same_run(world: World) -> None:
    api = world.api
    plan = resolve(api, world.ids["reservation"])
    body = {"stimulus_plan_id": plan["plan_id"], "range_id": world.ids["range"], "seed": 3}
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=1))  # inside its window again
    first = api.post("/runs", TRAINER, body, headers=KEY)
    second = api.post("/runs", TRAINER, body, headers=KEY)
    assert first.status_code == second.status_code == 201, first.text
    assert first.json() == second.json()
    different = api.post("/runs", TRAINER, {**body, "seed": 4}, headers=KEY)
    assert different.status_code == 409 and different.json()["code"] == "idempotency_conflict"
    runs = {r["id"] for r in api.get("/runs", TRAINER).json()["items"]}
    assert runs == {world.ids["run"], first.json()["id"]}


def test_a_replayed_resolution_names_the_same_plan(world: World) -> None:
    api = world.api
    body = {"reservation_id": world.ids["reservation"]}
    a = api.post("/testcases/tcs_ipsBaselineHttp/resolve", TRAINER, body, headers=KEY)
    b = api.post("/testcases/tcs_ipsBaselineHttp/resolve", TRAINER, body, headers=KEY)
    assert a.json()["plan_id"] == b.json()["plan_id"]
    c = api.post("/testcases/tcs_ipsBaselineHttp/resolve", TRAINER, body)
    assert c.json()["plan_id"] != a.json()["plan_id"]


def test_a_grant_replay_returns_the_same_grant(world: World) -> None:
    api = world.api
    path = f"/reservations/{world.ids['sandbox_reservation']}/access-grants"
    body = {"protocol": "wireguard", "targets": ["seg-1"]}
    first = api.post(path, TRAINER, body, headers=KEY)
    second = api.post(path, TRAINER, body, headers=KEY)
    unkeyed = api.post(path, TRAINER, body)
    assert first.json() == second.json()
    # the access service is idempotent per identity and reservation on its own, too
    assert unkeyed.json()["id"] == first.json()["id"] == world.ids["grant"]
    changed = api.post(path, TRAINER, {**body, "targets": ["seg-2"]})
    assert changed.status_code in (403, 409), changed.text  # a conflicting repeat is refused


def test_a_failed_request_is_not_recorded_so_the_retry_runs(api: Api) -> None:
    document = instantiate(api)
    bad = dict(document, nodes=[*document["nodes"], dict(document["nodes"][0])])
    failed = api.post("/topologies", AUTHOR, {"topology": bad}, headers=KEY)
    assert failed.status_code == 422
    failed_again = api.post("/topologies", AUTHOR, {"topology": bad}, headers=KEY)
    assert failed_again.status_code == 422  # the failure is not replayed as a success
    fixed = api.post("/topologies", AUTHOR, {"topology": document}, headers=KEY)
    assert fixed.status_code == 201  # same key, the earlier attempts were abandoned


@pytest.mark.parametrize("key", ["", " ", "-leading", "has space", "x" * 201, "semi;colon"])
def test_a_malformed_key_is_refused(api: Api, key: str) -> None:
    response = api.post(
        "/topologies", AUTHOR, {"topology": instantiate(api)}, headers={"Idempotency-Key": key}
    )
    assert response.status_code in (422, 400)
    if response.status_code == 422:
        assert response.json()["code"] in ("invalid_idempotency_key", "request_invalid")


def test_a_concurrent_repeat_is_refused_while_the_first_is_running(
    env: Env, monkeypatch: Any
) -> None:
    api = env.api
    revision = approved_revision(api)
    body = {"revision_id": revision["id"], "window": window(env)}
    entered, release = threading.Event(), threading.Event()
    real = env.services.compiler.compile

    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(env.services.compiler, "compile", slow)
    results: list[Any] = []
    thread = threading.Thread(
        target=lambda: results.append(api.post("/reservations", TRAINER, body, headers=KEY))
    )
    thread.start()
    assert entered.wait(10)
    during = api.post("/reservations", TRAINER, body, headers=KEY)
    assert during.status_code == 409 and during.json()["code"] == "idempotency_in_progress"
    release.set()
    thread.join(10)
    assert results[0].status_code == 201
    after = api.post("/reservations", TRAINER, body, headers=KEY)
    assert after.status_code == 201 and after.json() == results[0].json()
    assert len(env.services.reservations.list(state=ReservationState.HELD)) == 1


@pytest.fixture(params=["memory", "sqlite"])
def store(request: Any, tmp_path: Path) -> Any:
    opened: ApiStore = (
        InMemoryApiStore() if request.param == "memory" else SqliteApiStore(tmp_path / "api.db")
    )
    yield opened
    opened.close()


def test_store_state_machine(store: ApiStore) -> None:
    args = ("t", "p", "POST /x", "k")
    assert store.begin_idempotent(*args, "fp1") == (IdempotencyState.NEW, None)
    assert store.begin_idempotent(*args, "fp1") == (IdempotencyState.IN_PROGRESS, None)
    assert store.begin_idempotent(*args, "fp2") == (IdempotencyState.CONFLICT, None)
    store.complete_idempotent(*args, 201, {"id": "x"})
    state, record = store.begin_idempotent(*args, "fp1")
    assert state is IdempotencyState.REPLAY and record is not None
    assert (record.status_code, record.body) == (201, {"id": "x"})
    assert store.begin_idempotent(*args, "fp2")[0] is IdempotencyState.CONFLICT
    assert store.begin_idempotent("t2", "p", "POST /x", "k", "fp1")[0] is IdempotencyState.NEW
    store.abandon_idempotent("t2", "p", "POST /x", "k")
    assert store.begin_idempotent("t2", "p", "POST /x", "k", "other")[0] is IdempotencyState.NEW
    store.abandon_idempotent(*args)  # a completed record is never abandoned
    assert store.begin_idempotent(*args, "fp1")[0] is IdempotencyState.REPLAY


def test_sqlite_records_survive_a_restart(tmp_path: Path) -> None:
    first = SqliteApiStore(tmp_path / "api.db")
    args = ("t", "p", "POST /x", "k")
    first.begin_idempotent(*args, "fp")
    first.complete_idempotent(*args, 202, {"id": "job"})
    first.close()
    second = SqliteApiStore(tmp_path / "api.db")
    state, record = second.begin_idempotent(*args, "fp")
    second.close()
    assert state is IdempotencyState.REPLAY and record is not None and record.body == {"id": "job"}


def test_approving_twice_with_the_operator_key_is_independent(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env, approve=False)
    first = api.post(f"/reservations/{held['id']}/approve", OPERATOR, headers=KEY)
    again = api.post(f"/reservations/{held['id']}/approve", OPERATOR, headers=KEY)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert api.post(f"/reservations/{held['id']}/approve", OPERATOR).status_code == 409
