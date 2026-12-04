"""Acceptance 1 and 3: launch to active, teardown to archived and empty, suspend/resume, extend,
reset."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.instances import InstanceNotFoundError, InstanceStateError

from .conftest import OUTSIDER, OWNER, TENANT, Stack, window


def test_launch_reaches_active_and_teardown_leaves_nothing_behind(stack: Stack) -> None:
    iid = stack.launched()
    assert stack.state(iid) == "active"
    instance = stack.instances.record(TENANT, iid)
    assert instance.approval_rules[0] == "launch.auto_approve.standard_training"
    assert stack.services.allocations.list(reservation_id=instance.reservation_id)
    assert stack.services.provider.inventory(instance.reservation_id) != ()

    result = stack.instances.teardown(TENANT, iid, actor=OWNER.id)

    assert result is not None and result.state.value == "archived"
    assert stack.state(iid) == "archived"
    assert stack.instances.record(TENANT, iid).archived_at is not None
    assert stack.services.allocations.list(reservation_id=instance.reservation_id) == ()
    assert stack.services.access.active_grants(instance.reservation_id) == ()
    assert stack.services.provider.inventory(instance.reservation_id) == ()


def test_suspend_then_resume_keeps_the_addresses(stack: Stack) -> None:
    iid = stack.launched()
    before = stack.instances.access_details(TENANT, iid).addresses

    assert stack.instances.suspend(TENANT, iid, actor=OWNER.id).ok
    assert stack.state(iid) == "suspended"
    assert stack.instances.resume(TENANT, iid, actor=OWNER.id).ok

    assert stack.state(iid) == "active"
    assert stack.instances.access_details(TENANT, iid).addresses == before


def test_operations_are_refused_in_the_wrong_state(stack: Stack) -> None:
    iid = stack.launched()
    with pytest.raises(InstanceStateError) as raised:
        stack.instances.resume(TENANT, iid, actor=OWNER.id)
    assert raised.value.code == "instance_state"
    stack.instances.suspend(TENANT, iid, actor=OWNER.id)
    with pytest.raises(InstanceStateError):
        stack.instances.reset(TENANT, iid, actor=OWNER.id)


def test_reset_returns_to_the_checkpoint(stack: Stack) -> None:
    iid = stack.launched()
    result = stack.instances.reset(TENANT, iid, actor=OWNER.id)
    assert result.ok and result.state.value == "active"
    assert stack.state(iid) == "active"


def test_extend_moves_the_expiry(stack: Stack) -> None:
    iid = stack.launched()
    old = stack.instances.get(TENANT, iid)
    new_end = old.window_end + timedelta(hours=2)
    result = stack.instances.extend(TENANT, iid, new_end=new_end, actor=OWNER.id)
    assert result.ok
    assert stack.instances.get(TENANT, iid).expires_at == new_end
    assert stack.instances.get(TENANT, iid).extensions == 1


def test_extend_must_move_the_end_later(stack: Stack) -> None:
    iid = stack.launched()
    summary = stack.instances.get(TENANT, iid)
    with pytest.raises(Exception) as raised:
        stack.instances.extend(TENANT, iid, new_end=summary.window_end, actor=OWNER.id)
    assert getattr(raised.value, "code", "") == "extension_not_later"


def test_a_foreign_or_missing_instance_is_the_same_not_found(stack: Stack) -> None:
    iid = stack.launched()
    with pytest.raises(InstanceNotFoundError) as foreign:
        stack.instances.get(OUTSIDER.tenant, iid)
    with pytest.raises(InstanceNotFoundError) as missing:
        stack.instances.get(OUTSIDER.tenant, "ins_999999")
    assert foreign.value.code == missing.value.code == "instance_not_found"
    assert foreign.value.details == missing.value.details == {}
    assert str(foreign.value) == str(missing.value)


def test_window_helper_is_sane() -> None:
    assert window().end - window().start == timedelta(hours=4)
