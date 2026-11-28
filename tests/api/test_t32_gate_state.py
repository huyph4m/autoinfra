"""T32 item 6: ``Gate`` carries the reservation's lifecycle state to the policy for every
route, so a route that names a reservation record cannot forget it (``RUN_START`` did)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, RunState
from cyberrange.inventory import ReservationState
from cyberrange.policy import Action

from .conftest import TRAINER, Env, active_range, approve_run, resolve


def _set_state(env: Env, reservation_id: str, state: ReservationState) -> None:
    store = env.services.reservations._store
    with store.transaction() as txn:
        record = txn.get_reservation(reservation_id)
        txn.update_reservation(record.evolve(state=state, closed_at=env.clock.now()))


def test_run_start_is_refused_by_policy_for_a_reservation_that_is_no_longer_held(
    env: Env,
) -> None:
    api = env.api
    _revision, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))  # inside the window
    created = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id}
    )
    assert created.status_code == 201, created.text
    run = approve_run(api, created.json())
    _set_state(env, held["id"], ReservationState.RELEASED)

    refused = api.post(f"/runs/{run['id']}/start", TRAINER)
    assert refused.status_code == 403, refused.text
    body = refused.json()
    assert body["code"] == "policy_denied" and body["details"]["subject"] == "run.start"
    assert any("released" in reason for reason in body["details"]["reasons"]), body
    assert env.services.controller.get(run["id"]).state is RunState.APPROVED  # not started


def test_the_gate_passes_the_record_state_to_the_policy(env: Env, monkeypatch: Any) -> None:
    api = env.api
    _revision, held, range_id = active_range(api, env)
    seen: list[tuple[Action, str | None]] = []
    real = env.services.policy.authorize

    def spy(principal, action, resource, **kwargs):  # type: ignore[no-untyped-def]
        seen.append((action, resource.reservation_state))
        return real(principal, action, resource, **kwargs)

    monkeypatch.setattr(env.services.policy, "authorize", spy)
    assert api.get(f"/ranges/{range_id}", TRAINER).status_code == 200
    assert api.get(f"/reservations/{held['id']}", TRAINER).status_code == 200
    assert seen and all(state == "held" for _action, state in seen), seen
