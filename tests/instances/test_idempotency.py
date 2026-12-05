"""Acceptance 8 at the service: a repeat with the same key never starts a second workflow."""

from __future__ import annotations

import pytest

from cyberrange.domain import CyberRangeError
from cyberrange.instances import LaunchRequest

from .conftest import OWNER, TENANT, Stack, window


def test_a_repeated_launch_returns_the_existing_instance(stack: Stack) -> None:
    sid = stack.scenario()
    first = stack.launch(OWNER, sid, key="k-1")
    again = stack.launch(OWNER, sid, key="k-1")
    assert not first.replayed and again.replayed
    assert again.instance.id == first.instance.id
    assert len(stack.services.reservations.list(tenant=TENANT)) == 1
    assert len(stack.instances.list_instances(TENANT)) == 1


def test_the_same_key_for_a_different_launch_is_a_conflict(stack: Stack) -> None:
    sid = stack.scenario()
    stack.launch(OWNER, sid, key="k-1")
    with pytest.raises(CyberRangeError) as raised:
        stack.launch(OWNER, sid, key="k-1", win=window(start_hours=3))
    assert raised.value.code == "idempotency_conflict"
    assert len(stack.services.reservations.list(tenant=TENANT)) == 1


def test_a_repeated_provision_creates_no_second_workflow(stack: Stack) -> None:
    ticket = stack.launch(OWNER)
    iid = ticket.instance.id
    one = stack.instances.run_launch(TENANT, iid, actor=OWNER.id)
    two = stack.instances.run_launch(TENANT, iid, actor=OWNER.id)
    assert one.workflow.id == two.workflow.id
    assert len(stack.services.workflow_store.list_workflows()) == 1
    assert len(stack.services.workflow_store.list_ranges()) == 1


def test_a_repeated_operation_with_the_same_key_is_the_same_operation(stack: Stack) -> None:
    iid = stack.launched()
    one = stack.instances.suspend(TENANT, iid, actor=OWNER.id, idempotency_key="s-1")
    assert stack.state(iid) == "suspended"
    again = stack.instances.suspend(TENANT, iid, actor=OWNER.id, idempotency_key="s-1")
    assert again.operation.id == one.operation.id and again.replayed
    assert len(stack.services.workflow_store.list_operations()) == 1


def test_a_launch_request_is_not_a_second_launch_when_the_scenario_differs(stack: Stack) -> None:
    other = stack.scenario()
    first = stack.launch(OWNER, key="shared-key")
    with pytest.raises(CyberRangeError):
        stack.instances.launch(
            OWNER, LaunchRequest(scenario_id=other, window=window(), idempotency_key="shared-key")
        )
    assert first.instance.id


def test_a_repeated_extension_with_the_same_key_extends_once(stack: Stack) -> None:
    from datetime import timedelta

    iid = stack.launched()
    end = stack.instances.get(TENANT, iid).window_end + timedelta(hours=1)
    one = stack.instances.extend(TENANT, iid, new_end=end, actor=OWNER.id, idempotency_key="e-1")
    again = stack.instances.extend(TENANT, iid, new_end=end, actor=OWNER.id, idempotency_key="e-1")
    assert again.operation.id == one.operation.id
    assert stack.instances.get(TENANT, iid).extensions == 1
