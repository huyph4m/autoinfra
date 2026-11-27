"""T23 part 1: access is revoked before any workload or network is removed.

Real mock-provider ranges, the real T08 :class:`ReservationAccessRevoker` over live user
grants and an active site-to-site tunnel.

Acceptance 1: teardown revokes all grants and tunnels before any workload or network
removal step runs; a failing revocation leaves the range in Teardown, removes nothing, and
keeps the reservation held. Covered for both ``teardown`` and ``expire_due``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import pytest

from cyberrange.access import GrantStatus, TeardownIncompleteError, TunnelState
from cyberrange.domain import RangeState
from cyberrange.inventory import ReservationState
from cyberrange.workflow import WorkflowStateError

from .access_stack import AccessStack, is_removal, new_stack
from .conftest import Backend
from .topologies import approved, inline_topology, pair_topology
from .world import BASE, World


def _world(backend: Backend, stack: AccessStack) -> World:
    world = backend.world(**stack.lifecycle_kwargs())
    stack.bind(world)
    return world


def _provisioned(world: World, stack: AccessStack, make=pair_topology):  # type: ignore[no-untyped-def]
    plan = world.compile(approved(make())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    grant_id, tunnel_id = stack.seed(plan)
    return plan, provisioned.range.id, grant_id, tunnel_id


def _audit_actions(world: World) -> list[str]:
    return [e.action for e in world.audit.events]


def test_teardown_revokes_grants_and_tunnels_before_any_removal(backend: Backend) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan, range_id, grant_id, tunnel_id = _provisioned(world, stack, inline_topology)
    assert stack.access.active_grants(plan.reservation_id)  # live before teardown

    result = world.lifecycle.teardown(range_id, actor="operator")

    assert result.state is RangeState.ARCHIVED
    (seen,) = stack.revoker.seen
    calls = world.provider().calls
    before, after = calls[:seen], calls[seen:]
    assert not [c.operation for c in before if is_removal(c.operation)], (
        "nothing was removed or stopped before access was revoked"
    )
    removals = {c.operation for c in after if is_removal(c.operation)}
    assert {"compute.workload.delete", "network.segment.delete"} <= removals
    # Everything the revoker owned is gone.
    assert stack.access.active_grants(plan.reservation_id) == ()
    assert stack.access.get_grant(grant_id).status is GrantStatus.REVOKED
    assert stack.s2s.get_tunnel(tunnel_id).state is TunnelState.CLOSED
    assert stack.backend.remaining_paths(tunnel_id) == ()
    assert all(s.verify() for s in stack.s2s.teardown_records(tunnel_id))
    # And the audit trail agrees: revoke, then release.
    actions = _audit_actions(world)
    assert actions.index("range.access.revoke") < actions.index("reservation.release")


def test_failing_revocation_removes_nothing_and_keeps_the_reservation(backend: Backend) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan, range_id, _, tunnel_id = _provisioned(world, stack)
    before = world.provider().snapshot()
    n_calls = len(world.provider().calls)
    stack.backend.fail("withdraw_route", times=99)  # the tunnel cannot be taken down

    with pytest.raises(TeardownIncompleteError) as exc:
        world.lifecycle.teardown(range_id, actor="operator")

    assert exc.value.details["tunnel_ids"] == [tunnel_id]
    assert world.lifecycle.range_state(range_id) is RangeState.TEARDOWN
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert world.provider().snapshot() == before, "no workload or network was removed"
    assert len(world.provider().calls) == n_calls, "the provider was not asked to do anything"
    assert world.allocations.list(reservation_id=plan.reservation_id), "allocations still held"
    assert world.lifecycle.get_range(range_id).teardown_workflow_id is None
    failures = [
        e
        for e in world.audit.events
        if e.action == "range.access.revoke" and e.outcome.value != "success"
    ]
    assert failures

    # Once the dataplane recovers, the same call finishes the teardown.
    stack.backend.fail("withdraw_route", times=0)
    result = world.lifecycle.teardown(range_id, actor="operator")
    assert result.state is RangeState.ARCHIVED and result.reservation_released
    assert world.provider().inventory(plan.reservation_id) == ()
    assert world.allocations.list(reservation_id=plan.reservation_id) == ()


def test_revoker_raising_an_unexpected_error_also_stops_before_removal(backend: Backend) -> None:
    class Boom:
        def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
            raise RuntimeError("gateway unreachable")

    world = backend.world(access_revoker=Boom())
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    before = world.provider().snapshot()

    with pytest.raises(RuntimeError):
        world.lifecycle.teardown(provisioned.range.id, actor="operator")

    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.TEARDOWN
    assert world.provider().snapshot() == before
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD


# -- expiry ---------------------------------------------------------------------------


def test_expiry_revokes_access_before_the_reservation_frees_addresses(backend: Backend) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan, _, _, tunnel_id = _provisioned(world, stack, inline_topology)

    world.clock.set(BASE + timedelta(hours=5))  # past the 4h window
    results = world.lifecycle.expire_due(actor="system")

    assert [r.state for r in results] == [RangeState.ARCHIVED]
    assert stack.revoker.seen and len(stack.revoker.seen) == 1, "revoked once, not twice"
    calls = world.provider().calls
    assert not [c.operation for c in calls[: stack.revoker.seen[0]] if is_removal(c.operation)]
    actions = _audit_actions(world)
    assert actions.index("range.access.revoke") < actions.index("reservation.expire"), (
        "access was revoked before the expiring reservation freed its addresses"
    )
    assert stack.s2s.get_tunnel(tunnel_id).state is TunnelState.CLOSED
    assert stack.access.active_grants(plan.reservation_id) == ()
    assert world.provider().inventory(plan.reservation_id) == ()
    assert world.reservations.get(plan.reservation_id).state is ReservationState.EXPIRED


def test_failed_revocation_at_expiry_expires_nothing_and_retries(backend: Backend) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan, range_id, _, _ = _provisioned(world, stack)
    before = world.provider().snapshot()
    stack.backend.fail("withdraw_route", times=99)
    world.clock.set(BASE + timedelta(hours=5))

    with pytest.raises(WorkflowStateError) as exc:
        world.lifecycle.expire_due(actor="system")

    assert exc.value.code == "access_revocation_failed"
    assert exc.value.details["ranges"] == {range_id: "teardown_incomplete"}
    assert world.lifecycle.range_state(range_id) is RangeState.TEARDOWN
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert world.provider().snapshot() == before
    assert world.allocations.list(reservation_id=plan.reservation_id), "addresses still held"

    stack.backend.fail("withdraw_route", times=0)
    results = world.lifecycle.expire_due(actor="system")
    assert [r.state for r in results] == [RangeState.ARCHIVED]
    assert world.reservations.get(plan.reservation_id).state is ReservationState.EXPIRED
    assert world.provider().inventory(plan.reservation_id) == ()


def test_one_failing_range_blocks_expiry_of_all_but_everything_is_revoked(
    backend: Backend,
) -> None:
    """Expiring frees addresses for every due reservation at once, so a single failed
    revocation holds all of them back; the healthy range is already revoked and waits."""
    stack = new_stack()
    world = _world(backend, stack)
    plan_a = world.compile(approved(pair_topology())).plan
    prov_a = world.lifecycle.provision(plan_a, actor="operator")
    range_a = prov_a.range.id
    # A second range without access: its reservation is due too.
    plan_b = world.compile(approved(pair_topology(), revision_id="rev_t13b")).plan
    prov_b = world.lifecycle.provision(plan_b, actor="operator")
    stack.seed(plan_a)
    stack.backend.fail("withdraw_route", times=99)
    world.clock.set(BASE + timedelta(hours=5))

    with pytest.raises(WorkflowStateError) as exc:
        world.lifecycle.expire_due(actor="system")

    assert set(exc.value.details["ranges"]) == {range_a}
    for plan in (plan_a, plan_b):
        assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert world.lifecycle.range_state(prov_b.range.id) is RangeState.TEARDOWN
    assert world.provider().inventory(plan_b.reservation_id), "nothing removed"


# -- sweeping -------------------------------------------------------------------------


def test_expiry_path_sweeps_expired_grants_and_tunnels(backend: Backend) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    grant_id, tunnel_id = stack.seed(plan, ttl_seconds=600)

    # 30 minutes in: the 10 minute grant is past its expiry, the tunnel is not, the
    # reservation is nowhere near due.
    world.clock.set(BASE + timedelta(minutes=45))
    assert world.lifecycle.expire_due(actor="system") == ()
    assert stack.access.get_grant(grant_id).status is GrantStatus.EXPIRED
    assert not stack.keys.exists(stack.access.get_grant(grant_id).key_id)
    assert stack.s2s.get_tunnel(tunnel_id).state is TunnelState.ACTIVE
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE

    # Past the tunnel's expiry (3h) the sweep tears the tunnel down, still before the
    # reservation (4h) is due.
    world.clock.set(BASE + timedelta(hours=3, minutes=1))
    assert world.lifecycle.expire_due(actor="system") == ()
    assert stack.s2s.get_tunnel(tunnel_id).state is TunnelState.CLOSED
    assert stack.backend.remaining_paths(tunnel_id) == ()
    sweeps = [e for e in world.audit.events if e.action == "range.access.sweep"]
    assert len(sweeps) == 2 and sweeps[0].details["swept"] == 1
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE


def test_a_failing_sweeper_is_audited_and_does_not_block_expiry(backend: Backend) -> None:
    class BrokenSweeper:
        def sweep_expired(self) -> Sequence[object]:
            raise RuntimeError("store unavailable")

    stack = new_stack()
    kwargs = stack.lifecycle_kwargs()
    kwargs["access_sweepers"] = (BrokenSweeper(), stack.access, stack.s2s)
    world = backend.world(**kwargs)
    stack.bind(world)
    plan, _, _, _ = _provisioned(world, stack)

    outcome = world.lifecycle.sweep_access()
    assert outcome.failures == ("BrokenSweeper: RuntimeError",)
    failed = [e for e in world.audit.events if e.action == "range.access.sweep"]
    assert failed[-1].outcome.value == "failure"

    world.clock.set(BASE + timedelta(hours=5))
    results = world.lifecycle.expire_due(actor="system")
    assert [r.state for r in results] == [RangeState.ARCHIVED], "teardown still revoked access"
    assert stack.access.active_grants(plan.reservation_id) == ()


# -- the clock between the revocation pass and the expiry -------------------------------


def _crossing_expiry(world: World, seconds: float, *, ignore_only: bool = False) -> None:
    """Make the reservation cross its expiry between the lifecycle's clock read and the
    reservation service's: the clock steps ``seconds`` when ``expire_due`` is called."""
    real = world.reservations.expire_due

    def stepped(**kwargs):  # type: ignore[no-untyped-def]
        world.clock.advance(seconds)
        if ignore_only:
            kwargs.pop("only", None)
        return real(**kwargs)

    world.reservations.expire_due = stepped  # type: ignore[method-assign]


def test_a_reservation_crossing_expiry_between_clock_reads_waits_for_the_next_pass(
    backend: Backend,
) -> None:
    stack = new_stack()
    world = _world(backend, stack)
    plan, range_id, _, tunnel_id = _provisioned(world, stack)
    world.clock.set(BASE + timedelta(hours=4) - timedelta(seconds=2))  # not yet due
    _crossing_expiry(world, 3)  # due by the time the reservation service looks

    # Pass 1: not due at the one clock read, so not revoked and, with the exact set handed
    # on, not expired even though the clock has since moved past its expiry.
    assert world.lifecycle.expire_due(actor="system") == ()
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert world.lifecycle.range_state(range_id) is RangeState.ACTIVE
    assert "reservation.expire" not in _audit_actions(world)

    # Pass 2: due at the read, so access is revoked first and then it expires.
    results = world.lifecycle.expire_due(actor="system")
    assert [r.state for r in results] == [RangeState.ARCHIVED]
    actions = _audit_actions(world)
    assert actions.index("range.access.revoke") < actions.index("reservation.expire")
    assert "range.access.revoke_late" not in actions
    assert stack.s2s.get_tunnel(tunnel_id).state is TunnelState.CLOSED
    assert world.reservations.get(plan.reservation_id).state is ReservationState.EXPIRED


def test_an_unrevoked_expiry_is_still_detected_and_audited(backend: Backend) -> None:
    """Safety net: if the reservation service expired something it was not asked to (here it
    ignores ``only``), the lifecycle reports the late revocation."""
    stack = new_stack()
    world = _world(backend, stack)
    _provisioned(world, stack)
    world.clock.set(BASE + timedelta(hours=4) - timedelta(seconds=2))
    _crossing_expiry(world, 3, ignore_only=True)

    world.lifecycle.expire_due(actor="system")

    late = [e for e in world.audit.events if e.action == "range.access.revoke_late"]
    assert late and late[0].outcome.value == "failure"
