"""The plan store contract on both backends, and a launch surviving a restart."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, InvariantViolationError
from cyberrange.instances import InMemoryPlanStore, PlanStore, SqlitePlanStore

from .conftest import BIG_QUOTA, OWNER, TENANT, Stack, StackFactory


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[PlanStore]:
    made = InMemoryPlanStore() if request.param == "memory" else SqlitePlanStore(tmp_path / "p.db")
    yield made
    close = getattr(made, "close", None)
    if close:
        close()


def a_plan(stack: Stack) -> object:
    ticket = stack.launch()
    return stack.instances._plans.get(ticket.instance.reservation_id)  # type: ignore[attr-defined]


def test_put_get_round_trip_and_unknown_is_none(store: PlanStore, stack: Stack) -> None:
    plan = a_plan(stack)
    assert store.get(plan.reservation_id) is None  # type: ignore[attr-defined]
    store.put(plan)  # type: ignore[arg-type]
    assert store.get(plan.reservation_id) == plan  # type: ignore[attr-defined]
    store.put(plan)  # type: ignore[arg-type]  # replacing is harmless
    assert store.get("res_999999") is None


def test_the_stored_plan_carries_no_secret_value(tmp_path: Path, make_stack: StackFactory) -> None:
    stack = make_stack(sqlite=True)
    stack.launch()
    import sqlite3

    rows = (
        sqlite3.connect(tmp_path / "state" / "instance-plans.db")
        .execute("SELECT document FROM instance_plans")
        .fetchall()
    )
    assert len(rows) == 1
    text = rows[0][0].lower()
    assert "begin private key" not in text and "password" not in text


def test_a_tampered_plan_is_refused(tmp_path: Path, stack: Stack) -> None:
    import sqlite3

    plan = a_plan(stack)
    path = tmp_path / "t.db"
    db = SqlitePlanStore(path)
    db.put(plan)  # type: ignore[arg-type]
    raw = sqlite3.connect(path)
    raw.execute("UPDATE instance_plans SET document = '{\"bad\": 1}'")
    raw.commit()
    with pytest.raises(InvariantViolationError) as raised:
        db.get(plan.reservation_id)  # type: ignore[attr-defined]
    assert raised.value.code == "plan_corrupt"
    raw.execute("DELETE FROM instance_plans")
    raw.commit()
    other = SqlitePlanStore(tmp_path / "t2.db")
    other.put(plan)  # type: ignore[arg-type]
    sqlite3.connect(tmp_path / "t2.db").execute(
        "UPDATE instance_plans SET reservation_id = 'res_000777'"
    ).connection.commit()
    with pytest.raises(InvariantViolationError):
        other.get("res_000777")


def boot(state: Path) -> tuple[object, TestClient]:
    app = create_app(
        Settings(storage="sqlite", data_dir=state, tenant_quotas={TENANT: BIG_QUOTA}),
        clock=FixedClock(DEFAULT_EPOCH),  # random IDs, as in production
        identity_provider=TestHeaderIdentityProvider(),
    )
    return app, TestClient(app, raise_server_exceptions=False)


def test_a_launch_is_provisioned_after_the_services_restart(tmp_path: Path) -> None:
    from cyberrange.scenarios import Caller

    state = tmp_path / "state"
    app, client = boot(state)
    with client:
        services = app.state.services  # type: ignore[attr-defined]
        caller = Caller.of(OWNER)
        made = services.scenarios.create_from_template(caller, template_id="inline-dut")
        services.scenarios.submit(caller, made.id)
        services.scenarios.approve(caller, made.id)
        from cyberrange.instances import LaunchRequest

        from .conftest import window

        ticket = services.instances.launch(
            OWNER, LaunchRequest(scenario_id=made.id, window=window())
        )
        iid = ticket.instance.id
        assert services.instances.state_of(ticket.instance) == "launching"

    reopened, client2 = boot(state)  # a new process over the same data_dir
    with client2:
        services = reopened.state.services  # type: ignore[attr-defined]
        result = services.instances.run_launch(TENANT, iid, actor=OWNER.id)
        assert result.state.value == "active"
        assert services.instances.get(TENANT, iid).state == "active"
