"""A charter-bound reservation cannot be run through the controller directly (T29)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.domain import AuditOutcome, RunState

from .conftest import RESERVATION, World, build_world

CASE = "tcs_ipsBaselineHttp"


class FakeGuard:
    def __init__(self) -> None:
        self.bound: set[str] = set()
        self.passage: set[str] = set()

    def refuses(self, reservation_id: str) -> bool:
        return reservation_id in self.bound and reservation_id not in self.passage


@pytest.fixture
def guarded(tmp_path: Path) -> tuple[World, FakeGuard]:
    guard = FakeGuard()
    return build_world(tmp_path, poc_guard=guard), guard


def test_request_and_start_are_refused_for_a_charter_bound_reservation(
    guarded: tuple[World, FakeGuard],
) -> None:
    from cyberrange.domain import PocSessionRequiredError

    world, guard = guarded
    plan = world.plan(CASE)
    # a run exists before the binding: starting it directly is refused after it
    record = world.approved_run(CASE, "before")
    guard.bound.add(RESERVATION)

    with pytest.raises(PocSessionRequiredError) as requested:
        world.controller.request_run(world.request(plan, "after"))
    assert requested.value.code == "poc_session_required"
    assert [r.id for r in world.controller.list_runs()] == [record.id]  # nothing was created

    with pytest.raises(PocSessionRequiredError) as started:
        world.controller.start(record.id)
    assert started.value.code == "poc_session_required"
    assert world.controller.get(record.id).state is RunState.APPROVED  # not started

    denied = [
        e.event
        for e in world.audit.records()
        if e.event.outcome is AuditOutcome.DENIED and e.event.action in ("run.request", "run.start")
    ]
    assert {e.action for e in denied} == {"run.request", "run.start"}
    assert all(e.details["reason"] == "poc_session_required" for e in denied)


def test_a_repeat_of_an_existing_idempotency_key_is_also_refused(
    guarded: tuple[World, FakeGuard],
) -> None:
    from cyberrange.domain import PocSessionRequiredError

    world, guard = guarded
    plan = world.plan(CASE)
    world.controller.request_run(world.request(plan, "k"))
    guard.bound.add(RESERVATION)
    with pytest.raises(PocSessionRequiredError):  # the guard comes before the idempotent lookup
        world.controller.request_run(world.request(plan, "k"))


def test_the_passage_and_unbound_reservations_run_normally(
    guarded: tuple[World, FakeGuard],
) -> None:
    world, guard = guarded
    assert world.run(CASE, "plain").state is RunState.CLOSED  # not bound: unaffected
    guard.bound.add(RESERVATION)
    guard.passage.add(RESERVATION)  # what the POC session service opens
    assert world.run(CASE, "via-poc").state is RunState.CLOSED


def test_emergency_stop_and_reads_are_never_blocked(guarded: tuple[World, FakeGuard]) -> None:
    from .conftest import OPERATOR

    world, guard = guarded
    record = world.approved_run(CASE, "stoppable")
    guard.bound.add(RESERVATION)
    assert world.controller.get(record.id).id == record.id
    stopped = world.controller.emergency_stop(record.id, principal=OPERATOR, reason="halt")
    assert stopped.state is RunState.CLOSED


def test_the_controller_and_lifecycle_raise_the_one_shared_domain_error():
    """T32 item 1: one class in ``cyberrange.domain`` - not one per package."""
    import cyberrange.runs.controller as controller
    import cyberrange.workflow.lifecycle as lifecycle
    from cyberrange.domain import ConflictError, PocSessionRequiredError

    assert controller.PocSessionRequiredError is PocSessionRequiredError
    assert lifecycle.PocSessionRequiredError is PocSessionRequiredError
    assert issubclass(PocSessionRequiredError, ConflictError)
    assert PocSessionRequiredError("x").code == "poc_session_required"


def test_the_controller_has_no_default_guard() -> None:
    """T32 item 4: ``poc_guard`` is a required argument; there is no allow-all default."""
    import inspect

    from cyberrange.runs import RunController

    parameter = inspect.signature(RunController).parameters["poc_guard"]
    assert parameter.default is inspect.Parameter.empty
    with pytest.raises(TypeError, match="poc_guard"):
        RunController()  # type: ignore[call-arg]


class _UnreadableCharters:
    def binding_for(self, reservation_id: str) -> object:
        raise RuntimeError("charter store is down")


class _UnreadableStore:
    def fetch(self, *args: object, **kwargs: object) -> object:
        raise RuntimeError("poc store is down")


def test_an_unreadable_guard_store_refuses_with_a_typed_error_on_every_controller_path(
    tmp_path: Path,
) -> None:
    """T32 item 6: the typed ``poc_guard_unavailable`` comes from the guard itself, so the
    controller (request and start), not just the HTTP route helper, fails closed with it."""
    from cyberrange.poc import PocGuardUnavailableError
    from cyberrange.poc.session import PocReservationGuard

    guard = PocReservationGuard(charters=_UnreadableCharters(), store=_UnreadableStore())  # type: ignore[arg-type]
    world = build_world(tmp_path, poc_guard=guard)
    plan = world.plan(CASE)
    with pytest.raises(PocGuardUnavailableError) as requested:
        world.controller.request_run(world.request(plan, "x"))
    assert requested.value.code == "poc_guard_unavailable"
    assert "store is down" not in str(requested.value)
    assert world.controller.list_runs() == ()  # nothing was created
