"""The stored plan is bound to its instance; replay, archive cleanup, and note screen."""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.domain import InvariantViolationError
from cyberrange.integrations import screen_maintenance_note

from .conftest import OWNER, TENANT, Stack


def launched_ticket(stack: Stack) -> tuple[str, Any, Any]:
    ticket = stack.launch()
    plans = stack.instances._plans  # type: ignore[attr-defined]
    return ticket.instance.id, ticket.instance.reservation_id, plans


def tampered(plan: Any, how: str) -> Any:
    if how == "tenant":
        return plan.evolve(tenant="tenant-b")
    if how == "revision":
        ref = plan.source_revision.evolve(content_hash="sha256:" + "f" * 64)
        return plan.evolve(source_revision=ref)
    step = plan.steps[0].evolve(retry_max_attempts=plan.steps[0].retry_max_attempts + 3)
    return plan.evolve(steps=(step, *plan.steps[1:]))


def test_a_valid_plan_round_trips_to_active(stack: Stack) -> None:
    iid, _, _ = launched_ticket(stack)
    result = stack.instances.run_launch(TENANT, iid, actor=OWNER.id)
    assert result.state.value == "active"


@pytest.mark.parametrize("how", ["tenant", "revision", "step"])
def test_a_tampered_plan_is_refused_before_any_side_effect_and_audited(
    stack: Stack, how: str
) -> None:
    iid, reservation, plans = launched_ticket(stack)
    plans.put(tampered(plans.get(reservation), how))
    ranges_before = len(stack.services.workflow_store.list_ranges())
    with pytest.raises(InvariantViolationError) as caught:
        stack.instances.run_launch(TENANT, iid, actor=OWNER.id)
    assert caught.value.code == "plan_corrupt"
    assert len(stack.services.workflow_store.list_ranges()) == ranges_before
    records = stack.services.audit.query(subject_id=iid, action="instance.provision")
    assert [r.event.outcome.value for r in records] == ["denied"]


def test_a_replayed_operation_is_not_busy_when_a_run_opened_since(stack: Stack) -> None:
    iid = stack.launched()
    first = stack.instances.suspend(TENANT, iid, actor=OWNER.id, idempotency_key="k-suspend")
    stack.instances._runs = _Busy()  # type: ignore[attr-defined]
    again = stack.instances.suspend(TENANT, iid, actor=OWNER.id, idempotency_key="k-suspend")
    assert again.operation == first.operation


class _Busy:
    def open_runs(self, tenant: str, reservation_id: str) -> tuple[str, ...]:
        return ("run_000001",)


def test_the_plan_is_deleted_once_the_instance_is_archived(stack: Stack) -> None:
    iid = stack.launched()
    reservation = stack.instances.record(TENANT, iid).reservation_id
    plans = stack.instances._plans  # type: ignore[attr-defined]
    assert plans.get(reservation) is not None
    stack.instances.teardown(TENANT, iid, actor=OWNER.id)
    assert stack.state(iid) == "archived"
    assert plans.get(reservation) is None


@pytest.mark.parametrize(
    "note", ["exec summary due Friday", "Executive exec review at noon", "eval of the vendor"]
)
def test_benign_notes_with_command_words_are_accepted(note: str) -> None:
    assert screen_maintenance_note(note) == note


@pytest.mark.parametrize("note", ["exec /bin/id", "exec(x)", "eval $(id)", "exec bash now"])
def test_real_command_patterns_are_still_refused(note: str) -> None:
    with pytest.raises(Exception) as caught:
        screen_maintenance_note(note)
    assert getattr(caught.value, "code", "") == "maintenance_note_invalid"
