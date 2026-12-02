"""The workflow ``AccessRevoker`` implementation: revokes before release, fails closed."""

from __future__ import annotations

import pytest

from cyberrange.access import ReservationAccessRevoker, TeardownIncompleteError
from cyberrange.workflow import AccessRevoker

from .world import World, good_matrix


def revoker(world: World) -> ReservationAccessRevoker:
    return ReservationAccessRevoker(world.access, world.s2s)


def _setup(world: World):  # type: ignore[no-untyped-def]
    grant = world.access.issue_grant(world.scope, world.scope.requested_grants[0], actor="portal")
    tunnel = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    world.clock.advance(15 * 60)
    assert world.s2s.validate_tunnel(tunnel.id, actor="poc-owner").activated
    return grant, tunnel


def test_revoker_satisfies_the_workflow_protocol(world: World) -> None:
    assert isinstance(revoker(world), AccessRevoker)


def test_revoker_revokes_grants_and_tears_down_tunnels(world: World) -> None:
    grant, tunnel = _setup(world)
    ids = revoker(world).revoke(
        reservation_id=world.scope.reservation_id,
        correlation_id=world.scope.correlation_id,
        actor="workflow-engine",
    )
    assert set(ids) == {grant.id, tunnel.id}
    assert world.access.active_grants(world.scope.reservation_id) == ()
    assert world.backend.remaining_paths(tunnel.id) == ()
    # idempotent: nothing left to do the second time
    again = revoker(world).revoke(
        reservation_id=world.scope.reservation_id,
        correlation_id=world.scope.correlation_id,
        actor="workflow-engine",
    )
    assert again == ()


def test_revoker_raises_when_a_path_remains(world: World) -> None:
    _, tunnel = _setup(world)
    world.backend.fail("withdraw_route", times=99)
    with pytest.raises(TeardownIncompleteError) as exc:
        revoker(world).revoke(
            reservation_id=world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="workflow-engine",
        )
    assert exc.value.details["tunnel_ids"] == [tunnel.id]


def test_emergency_stop_quarantines_and_tears_down(world: World) -> None:
    _, tunnel = _setup(world)
    revoker(world).emergency_stop(
        world.scope.reservation_id,
        correlation_id=world.scope.correlation_id,
        actor="trainer",
        reason="drill",
        tenant=world.scope.tenant,
    )
    assert world.access.quarantine_of(world.scope.reservation_id) is not None
    assert world.backend.remaining_paths(tunnel.id) == ()


def test_revoke_attempts_tunnels_even_when_a_grant_credential_fails(world: World) -> None:
    grant, tunnel = _setup(world)
    world.keys.fail("revoke", times=1)  # the grant's credential is the first revoke call
    with pytest.raises(TeardownIncompleteError) as exc:
        revoker(world).revoke(
            reservation_id=world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="workflow-engine",
        )
    assert exc.value.details["grant_ids"] == [grant.id]
    assert exc.value.details["tunnel_ids"] == []
    assert world.backend.remaining_paths(tunnel.id) == ()  # tunnel was still torn down


def test_revoke_lists_every_failure(world: World) -> None:
    grant, tunnel = _setup(world)
    world.keys.fail("revoke", times=1)
    world.backend.fail("withdraw_route", times=99)
    with pytest.raises(TeardownIncompleteError) as exc:
        revoker(world).revoke(
            reservation_id=world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="workflow-engine",
        )
    assert exc.value.details["grant_ids"] == [grant.id]
    assert exc.value.details["tunnel_ids"] == [tunnel.id]


def test_emergency_stop_keeps_incomplete_records_and_raises(world: World) -> None:
    _, tunnel = _setup(world)
    world.backend.fail("withdraw_route", times=99)
    with pytest.raises(TeardownIncompleteError):
        revoker(world).emergency_stop(
            world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="trainer",
            reason="drill",
            tenant=world.scope.tenant,
        )
    (record,) = world.s2s.teardown_records(tunnel.id)
    assert not record.complete and record.verify()
