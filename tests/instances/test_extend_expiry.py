"""Acceptance 3 (extend conflict) and 4 (expiry, warning, extension cancels it)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.domain import DEFAULT_EPOCH, CyberRangeError, ExpiryPolicy
from cyberrange.inventory import ReservationRequest

from .conftest import OWNER, TENANT, Stack, StackFactory, window


def test_extend_into_taken_capacity_is_refused_naming_the_conflict(stack: Stack) -> None:
    first = stack.launched(win=window(start_hours=1, hours=4))
    reservation = stack.instances.reservation_of(stack.instances.record(TENANT, first))
    site = stack.services.inventory.site(reservation.reservation.site)
    squatter = stack.services.reservations.reserve(
        ReservationRequest(
            tenant="tenant-b",
            owner="someone-else",
            site=site.name,
            window=window(start_hours=5, hours=4),
            compute=site.capacity,
        ),
        actor="someone-else",
    ).record
    before = stack.instances.get(TENANT, first)

    with pytest.raises(CyberRangeError) as raised:
        stack.instances.extend(
            TENANT, first, new_end=before.window_end + timedelta(hours=2), actor=OWNER.id
        )

    assert raised.value.code == "capacity_exceeded"
    assert raised.value.details["holders"] == [squatter.id]
    assert stack.instances.get(TENANT, first).window_end == before.window_end
    assert stack.state(first) == "active"


def events(stack: Stack, iid: str, kind: str = "expiry") -> list[str]:
    return [e.name for e in stack.instances.events(TENANT, iid, limit=1000) if e.kind.value == kind]


def test_an_instance_past_window_and_grace_is_torn_down_automatically(stack: Stack) -> None:
    iid = stack.launched(win=window(start_hours=1, hours=4))
    reservation_id = stack.instances.record(TENANT, iid).reservation_id

    stack.clock.set(DEFAULT_EPOCH + timedelta(hours=5, seconds=1))
    report = stack.instances.sweep()

    assert iid in report.torn_down
    assert stack.state(iid) == "archived"
    assert stack.instances.record(TENANT, iid).archived_at is not None
    assert stack.services.allocations.list(reservation_id=reservation_id) == ()
    assert stack.services.access.active_grants(reservation_id) == ()
    assert "torn_down" in events(stack, iid)
    assert stack.instances.sweep().torn_down == ()  # nothing more to do


def test_a_warning_precedes_teardown_by_the_configured_time(stack: Stack) -> None:
    iid = stack.launched(win=window(start_hours=1, hours=4))  # warn_before default: 900 s
    end = DEFAULT_EPOCH + timedelta(hours=5)

    stack.clock.set(end - timedelta(seconds=901))
    assert stack.instances.sweep().warned == ()
    assert "warning" not in events(stack, iid)

    stack.clock.set(end - timedelta(seconds=900))
    assert stack.instances.sweep().warned == (iid,)
    warning = [e for e in stack.instances.events(TENANT, iid, limit=1000) if e.name == "warning"]
    assert len(warning) == 1 and warning[0].data["seconds_left"] == 900
    assert stack.state(iid) == "active"  # warned, not removed
    assert stack.instances.sweep().warned == ()  # once per window end

    stack.clock.set(end + timedelta(seconds=1))
    stack.instances.sweep()
    names = events(stack, iid)
    assert names.index("warning") < names.index("torn_down")


def test_an_extension_before_teardown_cancels_the_expiry(make_stack: StackFactory) -> None:
    stack = make_stack()
    iid = stack.launched(win=window(start_hours=1, hours=4))
    end = DEFAULT_EPOCH + timedelta(hours=5)
    stack.clock.set(end - timedelta(seconds=600))
    assert stack.instances.sweep().warned == (iid,)

    summary = stack.instances.get(TENANT, iid)
    stack.instances.extend(TENANT, iid, new_end=end + timedelta(hours=2), actor=OWNER.id)
    assert "cancelled" in events(stack, iid) or "extended" in events(stack, iid)

    stack.clock.set(end + timedelta(minutes=30))
    report = stack.instances.sweep()
    assert report.torn_down == ()
    assert stack.state(iid) == "active"
    assert stack.instances.get(TENANT, iid).window_end == summary.window_end + timedelta(hours=2)
    # the new end gets its own warning, then the expiry takes the instance
    stack.clock.set(end + timedelta(hours=2) - timedelta(seconds=300))
    assert stack.instances.sweep().warned == (iid,)
    stack.clock.set(end + timedelta(hours=2, seconds=1))
    assert stack.instances.sweep().torn_down == (iid,)


def test_an_extension_during_the_grace_period_returns_an_expiring_instance_to_active(
    stack: Stack,
) -> None:
    stack.instances._expiry = ExpiryPolicy(  # type: ignore[attr-defined]
        grace_seconds=1800, warn_before_seconds=900, max_extensions=3
    )
    iid = stack.launched(win=window(start_hours=1, hours=4))
    end = DEFAULT_EPOCH + timedelta(hours=5)

    stack.clock.set(end + timedelta(seconds=1))
    report = stack.instances.sweep()
    assert report.torn_down == () and report.expiring == (iid,)
    assert stack.state(iid) == "expiring"

    stack.instances.extend(TENANT, iid, new_end=end + timedelta(hours=3), actor=OWNER.id)
    assert stack.state(iid) == "active"
    assert "cancelled" in events(stack, iid)

    stack.clock.set(end + timedelta(hours=1))
    assert stack.instances.sweep().torn_down == ()
    assert stack.state(iid) == "active"
    stack.clock.set(end + timedelta(hours=3, minutes=31))
    assert stack.instances.sweep().torn_down == (iid,)
