"""Sweeper loop, unarchived lookup, connection usage, sharing, durable state, teardown guards."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import DEFAULT_EPOCH, CyberRangeError, Role
from cyberrange.instances import (
    ConfirmationRequiredError,
    ExpirySweeper,
    InstanceBusyError,
    InstanceNotFoundError,
)
from cyberrange.scenarios import Caller

from .conftest import ADMIN, OWNER, TENANT, Stack, StackFactory, person, window


def test_the_sweeper_survives_a_failing_pass() -> None:
    class Flaky:
        def __init__(self) -> None:
            self.calls = 0

        def sweep(self) -> object:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("store hiccup with secret://x")
            return object()

    service = Flaky()
    sweeper = ExpirySweeper(service)  # type: ignore[arg-type]
    seen: list[Exception] = []
    sleeps: list[float] = []
    sweeper.serve(
        stopped=lambda: len(sleeps) >= 3,
        sleep=sleeps.append,
        period_seconds=7,
        on_error=seen.append,
    )
    assert service.calls == 3 and len(seen) == 1 and sleeps == [7, 7, 7]
    assert sweeper.last_error == "RuntimeError"


def test_the_sweeper_survives_a_failing_error_handler() -> None:
    class Broken:
        def sweep(self) -> object:
            raise RuntimeError("x")

    def bad(_: Exception) -> None:
        raise ValueError("handler")

    sleeps: list[float] = []
    ExpirySweeper(Broken()).serve(  # type: ignore[arg-type]
        stopped=lambda: len(sleeps) >= 2, sleep=sleeps.append, on_error=bad
    )
    assert len(sleeps) == 2


def test_unarchived_lists_every_state_but_archived(stack: Stack) -> None:
    sid = stack.scenario()
    one = stack.launched(scenario_id=sid)
    two = stack.launched(scenario_id=sid, win=window(start_hours=6))
    refs = {r.id: r.state for r in stack.instances.unarchived(sid, tenant=TENANT)}
    assert refs == {one: "active", two: "active"}
    stack.instances.teardown(TENANT, one, actor=OWNER.id)
    assert {r.id for r in stack.instances.unarchived(sid, tenant=TENANT)} == {two}
    assert stack.instances.unarchived(sid, tenant="tenant-b") == ()


def test_a_scenario_with_a_live_instance_cannot_be_deleted(stack: Stack) -> None:
    sid = stack.scenario()
    iid = stack.launched(scenario_id=sid)
    caller = Caller.of(OWNER)
    with pytest.raises(CyberRangeError) as raised:
        stack.services.scenarios.delete(caller, sid)
    assert raised.value.details["instances"]
    stack.instances.teardown(TENANT, iid, actor=OWNER.id)
    stack.services.scenarios.delete(caller, sid)


def test_a_connection_in_use_by_a_live_instance_cannot_be_deleted(stack: Stack) -> None:
    connection = stack.services.connections.create(
        ADMIN, name="site-a", connection_type="simulated"
    )
    iid = stack.launched(connection=connection.id)
    usage = stack.instances.connection_usages(connection.id)
    assert [(u.kind, u.id, u.tenant) for u in usage] == [("instance", iid, TENANT)]
    with pytest.raises(CyberRangeError) as raised:
        stack.services.connections.delete(ADMIN, connection.id)
    assert raised.value.code
    stack.instances.teardown(TENANT, iid, actor=OWNER.id)
    assert list(stack.instances.connection_usages(connection.id)) == []
    stack.services.connections.delete(ADMIN, connection.id)


def test_force_cleanup_needs_the_instance_id_as_confirmation(stack: Stack) -> None:
    iid = stack.launched()
    for confirm in (None, "", "ins_999999"):
        with pytest.raises(ConfirmationRequiredError):
            stack.instances.teardown(TENANT, iid, actor=ADMIN.id, force=True, confirm=confirm)
    assert stack.state(iid) == "active"
    result = stack.instances.teardown(TENANT, iid, actor=ADMIN.id, force=True, confirm=iid)
    assert result is not None and stack.state(iid) == "archived"
    events = [e.name for e in stack.instances.events(TENANT, iid, limit=1000)]
    assert "force_cleanup_succeeded" in events


def test_teardown_is_refused_while_a_run_is_open(make_stack: StackFactory) -> None:
    stack = make_stack()

    class Open:
        def open_runs(self, tenant: str, reservation_id: str) -> tuple[str, ...]:
            return ("run_000001",)

    iid = stack.launched()
    stack.instances._runs = Open()  # type: ignore[attr-defined]
    for call in (
        lambda: stack.instances.teardown(TENANT, iid, actor=OWNER.id),
        lambda: stack.instances.suspend(TENANT, iid, actor=OWNER.id),
        lambda: stack.instances.reset(TENANT, iid, actor=OWNER.id),
    ):
        with pytest.raises(InstanceBusyError) as raised:
            call()
        assert raised.value.details == {"runs": ["run_000001"]}
    assert stack.state(iid) == "active"  # evidence is never cut off


def test_a_cancelled_launch_releases_the_reservation_and_its_access(stack: Stack) -> None:
    ticket = stack.launch()
    rid = ticket.instance.reservation_id
    assert stack.state(ticket.instance.id) == "launching"
    stack.instances.teardown(TENANT, ticket.instance.id, actor=OWNER.id)
    assert stack.state(ticket.instance.id) == "archived"
    assert stack.services.allocations.list(reservation_id=rid) == ()
    assert stack.instances.record(TENANT, ticket.instance.id).archived_at is not None


def test_sharing_names_members_only_and_is_owner_or_admin(stack: Stack) -> None:
    iid = stack.launched()
    owner, admin = Caller.of(OWNER), Caller.of(ADMIN)
    stranger = Caller.of(person("trainer-2", Role.TRAINER))

    class Members:
        def is_member(self, user_id: str, tenant: str) -> bool:
            return user_id in {"amy", "zed"}

    shared = stack.instances.set_sharing(owner, iid, ["zed", "amy", "zed"], members=Members())
    assert shared.shared_with == ("amy", "zed")
    with pytest.raises(CyberRangeError) as raised:
        stack.instances.set_sharing(owner, iid, ["amy", "ghost"], members=Members())
    assert raised.value.code == "sharing_invalid" and raised.value.details == {"not_members": 1}
    with pytest.raises(CyberRangeError) as denied:
        stack.instances.set_sharing(stranger, iid, [], members=Members())
    assert denied.value.code == "instance_manage_required"
    assert stack.instances.set_sharing(admin, iid, [], members=Members()).shared_with == ()
    other = Caller(id="admin-b", tenant="tenant-b", administrator=True)
    with pytest.raises(InstanceNotFoundError):
        stack.instances.set_sharing(other, iid, [])


def test_state_survives_a_restart_on_sqlite(make_stack: StackFactory, tmp_path: Path) -> None:
    stack = make_stack(sqlite=True)
    iid = stack.launched()
    stack.instances.suspend(TENANT, iid, actor=OWNER.id)
    assert stack.state(iid) == "suspended"
    names = [e.name for e in stack.instances.events(TENANT, iid, limit=1000)]
    assert names[0] == "accepted" and "provisioned" in names
    # the instance record is on disk, not only in memory
    from cyberrange.instances import SqliteInstanceStore

    reopened = SqliteInstanceStore(tmp_path / "state" / "instances.db")
    assert reopened.get(iid).tenant == TENANT
    assert [e.name for e in reopened.events(iid, limit=1000)] == names
    reopened.close()


def test_expiring_within_includes_overdue_but_not_archived(stack: Stack) -> None:
    near = stack.launched(win=window(start_hours=1, hours=4))
    far = stack.launched(win=window(start_hours=10, hours=4))
    soon = {
        s.instance.id
        for s in stack.instances.list_instances(TENANT, expiring_within=timedelta(hours=6))
    }
    assert soon == {near}
    stack.clock.set(DEFAULT_EPOCH + timedelta(hours=8))  # near is overdue (not swept yet)
    overdue = stack.instances.list_instances(TENANT, expiring_within=timedelta(minutes=1))
    assert {s.instance.id for s in overdue} == {near}
    stack.instances.teardown(TENANT, near, actor=OWNER.id)
    assert stack.instances.list_instances(TENANT, expiring_within=timedelta(days=9)) != ()
    assert {
        s.instance.id
        for s in stack.instances.list_instances(TENANT, expiring_within=timedelta(days=9))
    } == {far}


def test_audit_denied_view_records_denied_read_for_same_tenant_hidden_instance(
    stack: Stack,
) -> None:
    iid = stack.launched()
    stack.instances.audit_denied_view(TENANT, iid, actor="trainee-1")
    events = stack.services.audit.query(tenant=TENANT, action="instance.access_denied")
    assert len(events) == 1
    recorded = events[0].event
    assert recorded.actor == "trainee-1"
    assert recorded.subject_id == iid
    assert recorded.outcome.value == "denied"
    assert recorded.details == {"reason": "not_visible"}


def test_list_instances_and_list_visible_use_constant_store_calls(stack: Stack) -> None:
    sid = stack.scenario()
    for idx in range(7):
        iid = stack.launched(scenario_id=sid, win=window(start_hours=1 + idx * 5))
        if idx < 2:
            stack.instances.teardown(TENANT, iid, actor=OWNER.id)

    calls: list[str] = []

    class CountingProxy:
        def __init__(self, name: str, inner: object) -> None:
            self._name = name
            self._inner = inner

        def __getattr__(self, attr: str) -> object:
            target = getattr(self._inner, attr)
            if not callable(target):
                return target

            def wrapped(*args: object, **kwargs: object) -> object:
                calls.append(f"{self._name}.{attr}")
                return target(*args, **kwargs)

            return wrapped

    inst_svc = stack.instances
    inst_svc._store = CountingProxy("instances", inst_svc._store)
    inst_svc._reservations = CountingProxy("reservations", inst_svc._reservations)
    inst_svc._workflow = CountingProxy("workflow", inst_svc._workflow)

    listed = inst_svc.list_instances(TENANT)
    assert len(listed) == 7
    assert calls == ["instances.list", "reservations.list", "workflow.list_ranges"]

    calls.clear()
    visible = inst_svc.list_visible(OWNER, stack.services.policy)
    assert len(visible) == 7
    assert calls == ["instances.list", "reservations.list", "workflow.list_ranges"]
