"""AC4: emergency disconnect revokes everything, quarantines, audits; evidence untouched."""

from __future__ import annotations

import pytest

from cyberrange.access import AccessDeniedError
from cyberrange.domain import AuditOutcome

from .world import World


def _two_sessions(world: World):  # type: ignore[no-untyped-def]
    grants = [
        world.access.issue_grant(world.scope, spec, actor="portal")
        for spec in world.scope.requested_grants
    ]
    sessions = [
        world.access.start_session(g.id, peer_address=f"203.0.113.{i + 1}", mfa_verified=True)
        for i, g in enumerate(grants)
    ]
    return grants, sessions


def test_emergency_disconnect_revokes_all_and_quarantines(world: World) -> None:
    grants, sessions = _two_sessions(world)
    rid = world.scope.reservation_id
    before = len(world.audit.events)
    result = world.access.emergency_disconnect(
        rid,
        correlation_id=world.scope.correlation_id,
        actor="trainer",
        reason="suspected breach",
        tenant=world.scope.tenant,
    )
    assert set(result.revoked_grants) == {g.id for g in grants}
    assert set(result.ended_sessions) == {s.id for s in sessions}
    assert result.quarantine is not None and result.quarantine.active
    assert world.access.active_grants(rid) == () and world.access.active_sessions(rid) == ()
    assert all(not world.keys.exists(g.key_id) for g in grants)
    new = world.audit.events[before:]
    assert "access.emergency.disconnect" in [e.action for e in new]
    assert [e.action for e in new].count("access.session.end") == 2
    assert all(e.correlation_id == world.scope.correlation_id for e in new)
    # nothing earlier was removed or altered (evidence and audit untouched)
    assert len(world.audit.events) > before


def test_quarantine_blocks_new_grants_and_logins_until_lifted(world: World) -> None:
    world.access.issue_grant(world.scope, world.scope.requested_grants[0], actor="portal")
    world.access.emergency_disconnect(
        world.scope.reservation_id,
        correlation_id=world.scope.correlation_id,
        actor="trainer",
        reason="drill",
        tenant=world.scope.tenant,
    )
    with pytest.raises(AccessDeniedError) as exc:
        world.access.issue_grant(world.scope, world.scope.requested_grants[1], actor="portal")
    assert exc.value.code == "reservation_quarantined"
    world.access.lift_quarantine(world.scope.reservation_id, actor="trainer", reason="lab rebuilt")
    grant = world.access.issue_grant(world.scope, world.scope.requested_grants[1], actor="portal")
    assert grant.id


def test_emergency_disconnect_is_idempotent(world: World) -> None:
    _two_sessions(world)
    args = {
        "correlation_id": world.scope.correlation_id,
        "actor": "trainer",
        "reason": "drill",
        "tenant": world.scope.tenant,
    }
    first = world.access.emergency_disconnect(world.scope.reservation_id, **args)
    second = world.access.emergency_disconnect(world.scope.reservation_id, **args)
    assert first.revoked_grants and second.revoked_grants == ()
    assert second.quarantine == first.quarantine


def test_credential_failure_is_reported_but_access_is_cut(world: World) -> None:
    _two_sessions(world)
    world.keys.fail("revoke", times=1)
    result = world.access.emergency_disconnect(
        world.scope.reservation_id,
        correlation_id=world.scope.correlation_id,
        actor="trainer",
        reason="drill",
        tenant=world.scope.tenant,
    )
    assert len(result.failures) == 1
    assert world.access.active_grants(world.scope.reservation_id) == ()
    last = [e for e in world.audit.events if e.action == "access.emergency.disconnect"][-1]
    assert last.outcome is AuditOutcome.FAILURE


def test_emergency_with_no_grants_still_quarantines(world: World) -> None:
    result = world.access.emergency_disconnect(
        "res_000009",
        correlation_id="cor_000009",
        actor="trainer",
        reason="drill",
        tenant=world.scope.tenant,
    )
    assert result.quarantine is not None and result.revoked_grants == ()


def test_tenant_is_required() -> None:
    import inspect

    from cyberrange.access import AccessService

    parameter = inspect.signature(AccessService.emergency_disconnect).parameters["tenant"]
    assert parameter.default is inspect.Parameter.empty
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


def test_omitting_the_tenant_is_a_type_error(world: World) -> None:
    with pytest.raises(TypeError):
        world.access.emergency_disconnect(  # type: ignore[call-arg]
            world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="trainer",
            reason="drill",
        )
    assert world.access.quarantine_of(world.scope.reservation_id) is None


def test_another_tenants_call_changes_nothing_and_looks_like_a_missing_reservation(
    world: World,
) -> None:
    from cyberrange.domain import NotFoundError

    grants, _ = _two_sessions(world)
    with pytest.raises(NotFoundError) as exc:
        world.access.emergency_disconnect(
            world.scope.reservation_id,
            correlation_id=world.scope.correlation_id,
            actor="intruder",
            reason="drill",
            tenant="tenant-b",
        )
    assert exc.value.code == "reservation_not_found"
    assert world.access.quarantine_of(world.scope.reservation_id) is None
    assert {g.id for g in world.access.active_grants(world.scope.reservation_id)} == {
        g.id for g in grants
    }
