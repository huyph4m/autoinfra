"""Acceptance 7: a duplicate run request returns the existing run and does not start a
second stimulus. Parametrized over the in-memory and sqlite run stores."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.domain import RunState
from cyberrange.runs import InMemoryRunStore, RunRequestConflictError, SqliteRunStore

from .conftest import World, build_world


@pytest.fixture(params=["memory", "sqlite"])
def stored_world(request, tmp_path: Path) -> World:
    store = (
        InMemoryRunStore() if request.param == "memory" else SqliteRunStore(tmp_path / "runs.db")
    )
    return build_world(tmp_path, store=store)


def test_duplicate_request_returns_the_existing_run(stored_world: World) -> None:
    w = stored_world
    plan = w.plan("tcs_ipsBaselineHttp")
    first = w.controller.request_run(w.request(plan, "dup-1"))
    second = w.controller.request_run(w.request(plan, "dup-1"))
    assert second.id == first.id and second == first
    assert len(w.controller.list_runs()) == 1
    assert len(w.approvals.store.list_approvals(first.approval_request_id)) == 0


def test_duplicate_request_during_and_after_the_run_returns_it_without_a_second_stimulus(
    stored_world: World,
) -> None:
    w = stored_world
    duplicate_request = w.request(w.plan("tcs_bundleIpsEdr"), "dup-2")
    duplicates: list = []

    def hook(run_id, phase, elapsed):
        if elapsed == 20 and phase.value == "stimulus" and not duplicates:
            duplicates.append(w.controller.request_run(duplicate_request))

    w.on_tick(hook)
    record = w.controller.request_run(duplicate_request)
    w.approve(record.id)
    closed = w.controller.start(record.id)
    # a duplicate request while the stimulus was running returned the in-flight run
    assert duplicates[0].id == record.id and duplicates[0].state is RunState.EXECUTING
    # ... and after it closed returns the closed run
    after = w.controller.request_run(duplicate_request)
    assert after == closed and after.state is RunState.CLOSED
    starts = w.receipts(closed, "stimulus.run.start")
    assert len(starts) == len(closed.engines) == 3  # one start per engine, never two


def test_starting_a_run_twice_does_not_start_a_second_stimulus(stored_world: World) -> None:
    w = stored_world
    record = w.approved_run("tcs_ipsBaselineHttp", "dup-3")
    first = w.controller.start(record.id)
    receipts = len(w.receipts(first))
    second = w.controller.start(record.id)
    assert second == first
    assert len(w.receipts(second)) == receipts
    assert len(w.receipts(second, "stimulus.run.start")) == 1
    assert len(w.receipts(second, "stimulus.engine.attach")) == 1


def test_same_key_with_a_different_request_is_a_conflict(stored_world: World) -> None:
    w = stored_world
    plan = w.plan("tcs_ipsBaselineHttp")
    w.controller.request_run(w.request(plan, "dup-4", seed=1))
    with pytest.raises(RunRequestConflictError) as err:
        w.controller.request_run(w.request(plan, "dup-4", seed=2))
    assert err.value.code == "run_request_conflict"
    assert len(w.controller.list_runs()) == 1


def test_different_keys_make_different_runs_with_their_own_correlation(stored_world: World) -> None:
    w = stored_world
    plan = w.plan("tcs_ipsBaselineHttp")
    a = w.controller.request_run(w.request(plan, "k-a"))
    b = w.controller.request_run(w.request(plan, "k-b"))
    assert a.id != b.id and a.correlation_id != b.correlation_id


def test_idempotency_is_scoped_to_the_tenant(stored_world: World) -> None:
    from cyberrange.domain import Principal, Role

    w = stored_world
    plan = w.plan("tcs_ipsBaselineHttp")
    w.controller.request_run(w.request(plan, "shared"))
    other = Principal(id="trainer-b", tenant="tenant-b", roles=(Role.TRAINER,))
    # tenant-b's plan would be for tenant-b; the same key is not the same operation
    from cyberrange.runs import RunPreconditionError

    with pytest.raises(RunPreconditionError) as err:
        w.controller.request_run(w.request(plan, "shared", requested_by=other))
    assert err.value.code == "plan_tenant_mismatch"


def test_sqlite_store_round_trips_the_whole_record(tmp_path: Path) -> None:
    path = tmp_path / "durable.db"
    first = build_world(tmp_path / "a", store=SqliteRunStore(path))
    closed = first.run("tcs_ipsBaselineHttp", "durable-1")
    reopened = SqliteRunStore(path)
    loaded = reopened.get(closed.id)
    assert loaded == closed
    assert reopened.find_by_key("tenant-a", "durable-1") == closed
    assert reopened.list("tenant-a") == (closed,) and reopened.list("tenant-b") == ()
