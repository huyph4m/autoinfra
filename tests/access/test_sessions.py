"""T56 criteria 1 and 4: session listing and single-session revocation (tenant-scoped,
audited), with connected state from gateway handshakes."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.access import (
    CredentialRevocationFailed,
    GrantStatus,
    SessionRevocationFailed,
    VpnPermissionError,
    VpnSessionNotFound,
    VpnSessionService,
)
from cyberrange.access_gateway import PeerSpec, SessionBridge, SimulatedGateway
from cyberrange.connections import CatalogConnectionPermissions
from cyberrange.domain import AuditOutcome, Principal, Role

from .world import World

ADMIN = Principal(id="admin-a", tenant="tenant-a", roles=(Role.TENANT_ADMIN.value,))
TRAINER = Principal(id="trainer-a", tenant="tenant-a", roles=(Role.TRAINER.value,))
TRAINEE = Principal(id="trainee-a", tenant="tenant-a", roles=(Role.TRAINEE.value,))
ADMIN_B = Principal(id="admin-b", tenant="tenant-b", roles=(Role.TENANT_ADMIN.value,))
INTERVAL = 180


class Rig:
    def __init__(self, world: World) -> None:
        self.world = world
        self.gateway = SimulatedGateway(clock=world.clock)
        self.service = VpnSessionService(
            store=world.store,
            access=world.access,
            gateway=SessionBridge(self.gateway),
            permissions=CatalogConnectionPermissions(None),
            clock=world.clock,
            ids=world.ids,
            audit=world.audit,
            handshake_interval_seconds=INTERVAL,
        )

    def grant(self, identity: str):  # type: ignore[no-untyped-def]
        spec = next(s for s in self.world.scope.requested_grants if s.principal == identity)
        grant = self.world.access.issue_grant(self.world.scope, spec, actor="issuer")
        self.gateway.add_peer(
            PeerSpec(
                public_key=grant.public_key,
                client_address=grant.client_address,
                routes=grant.route_prefixes,
                label=f"cyberrange:lab-1:{grant.reservation_id}:{identity}",
            )
        )
        return grant


@pytest.fixture
def rig(world: World) -> Rig:
    return Rig(world)


def by_user(rows):  # type: ignore[no-untyped-def]
    return {r.user: r for r in rows}


def test_list_shows_user_instance_and_handshake_state(rig: Rig) -> None:
    alice, bob = rig.grant("alice"), rig.grant("bob")
    start = rig.world.clock.now()
    rig.world.clock.advance(600)
    now = rig.world.clock.now()
    rig.gateway.handshake(alice.public_key, at=now - timedelta(seconds=30), since=start)
    rig.gateway.handshake(bob.public_key, at=now - timedelta(seconds=INTERVAL + 1), since=start)
    rows = by_user(rig.service.list_for(TRAINER))
    assert set(rows) == {"alice", "bob"}
    a, b = rows["alice"], rows["bob"]
    assert a.instance_id == "res_000001" and a.id == alice.id
    assert a.connected and a.connected_since == start and a.last_seen == now - timedelta(seconds=30)
    # no handshake inside the interval: shown not connected, with the last time it was seen
    assert not b.connected and b.connected_since is None
    assert b.last_seen == now - timedelta(seconds=INTERVAL + 1)
    # a peer that never shook hands is not connected and has no last seen
    rig.world.clock.advance(3600)
    rows = by_user(rig.service.list_for(TRAINER))
    assert not rows["alice"].connected and rows["alice"].last_seen is not None


def test_a_peer_that_never_connected_is_not_connected(rig: Rig) -> None:
    rig.grant("alice")
    (row,) = rig.service.list_for(TRAINER)
    assert not row.connected and row.last_seen is None and row.peer_present


def test_an_unreadable_gateway_never_shows_anyone_connected(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.gateway.handshake(alice.public_key)
    rig.gateway.fail_next("list_peers")
    (row,) = rig.service.list_for(TRAINER)
    assert not row.connected and row.gateway_readable is False and not row.peer_present


def test_remote_endpoint_is_for_those_who_may_revoke(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.gateway.handshake(alice.public_key, remote_endpoint="203.0.113.9:4000")
    assert rig.service.list_for(TRAINER)[0].remote_endpoint is None
    assert rig.service.list_for(ADMIN)[0].remote_endpoint == "203.0.113.9:4000"


def test_listing_is_tenant_scoped_and_empty_without_the_permission(rig: Rig) -> None:
    rig.grant("alice")
    assert rig.service.list_for(ADMIN_B) == ()
    assert rig.service.list_for(TRAINEE) == ()
    other = Principal(id="x", tenant="tenant-b", roles=(Role.TRAINER.value,))
    assert rig.service.list_for(other) == ()


def test_foreign_and_missing_sessions_are_the_same_not_found(rig: Rig) -> None:
    alice = rig.grant("alice")
    with pytest.raises(VpnSessionNotFound) as foreign:
        rig.service.get(ADMIN_B, alice.id)
    with pytest.raises(VpnSessionNotFound) as missing:
        rig.service.get(ADMIN_B, "grt_999999")
    assert (foreign.value.code, foreign.value.message, foreign.value.details) == (
        missing.value.code,
        missing.value.message,
        missing.value.details,
    )
    with pytest.raises(VpnSessionNotFound):
        rig.service.revoke(ADMIN_B, alice.id, reason="not mine")
    assert len(rig.gateway.snapshot()) == 1  # nothing was touched
    assert rig.world.access.get_grant(alice.id).status is GrantStatus.ACTIVE


def test_revoke_drops_the_peer_then_the_grant_and_is_audited(rig: Rig) -> None:
    alice, bob = rig.grant("alice"), rig.grant("bob")
    rig.gateway.handshake(alice.public_key)
    before = len(rig.world.audit.events)
    gone = rig.service.revoke(ADMIN, alice.id, reason="left the course")
    assert not gone.connected and gone.user == "alice"
    assert [p.public_key for p in rig.gateway.snapshot()] == [bob.public_key]
    revoked = rig.world.access.get_grant(alice.id)
    assert revoked.status is GrantStatus.REVOKED and revoked.credentials_revoked
    assert rig.world.access.get_grant(bob.id).status is GrantStatus.ACTIVE
    assert [r.user for r in rig.service.list_for(ADMIN)] == ["bob"]
    new = rig.world.audit.events[before:]
    event = next(e for e in new if e.action == "vpn.session.revoke")
    assert event.actor == ADMIN.id and event.tenant == "tenant-a"
    assert event.correlation_id == alice.correlation_id and event.outcome is AuditOutcome.SUCCESS
    assert event.details["identity"] == "alice" and event.details["was_connected"] is True
    text = repr(new)
    assert alice.public_key not in text and alice.client_address not in text
    # revoking again is a not-found, never a second effect
    with pytest.raises(VpnSessionNotFound):
        rig.service.revoke(ADMIN, alice.id, reason="again")


def test_revoke_needs_its_own_permission_and_a_denial_is_audited(rig: Rig) -> None:
    alice = rig.grant("alice")
    for who in (TRAINER, TRAINEE):
        with pytest.raises(VpnPermissionError) as denied:
            rig.service.revoke(who, alice.id, reason="try")
        assert denied.value.code == "policy_denied"
        assert denied.value.details["rule_ids"] == ["permission.vpn.session.revoke"]
    assert len(rig.gateway.snapshot()) == 1
    denials = [e for e in rig.world.audit.events if e.outcome is AuditOutcome.DENIED]
    assert {e.actor for e in denials} >= {TRAINER.id, TRAINEE.id}
    with pytest.raises(VpnPermissionError):
        rig.service.get(TRAINEE, alice.id)


def test_a_gateway_that_cannot_drop_the_peer_leaves_the_session_untouched(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.gateway.fail_next("remove_peer")
    with pytest.raises(SessionRevocationFailed) as failed:
        rig.service.revoke(ADMIN, alice.id, reason="cut")
    assert failed.value.details["gateway_error"] == "gateway_unreachable"
    assert rig.world.access.get_grant(alice.id).status is GrantStatus.ACTIVE
    assert len(rig.gateway.snapshot()) == 1
    assert any(
        e.action == "vpn.session.revoke" and e.outcome is AuditOutcome.FAILURE
        for e in rig.world.audit.events
    )
    rig.service.revoke(ADMIN, alice.id, reason="cut again")  # a retry completes it
    assert rig.gateway.snapshot() == ()


def test_a_peer_the_platform_did_not_create_is_never_removed_by_revoke(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.gateway.remove_peer(alice.public_key)
    rig.gateway.plant_foreign_peer(alice.public_key, alice.client_address, alice.route_prefixes)
    with pytest.raises(SessionRevocationFailed):
        rig.service.revoke(ADMIN, alice.id, reason="cut")
    assert len(rig.gateway.snapshot()) == 1


def test_expired_grants_lose_their_peer_in_the_sweep(rig: Rig) -> None:
    alice, bob = rig.grant("alice"), rig.grant("bob")
    assert rig.service.sweep_expired() == ()
    rig.world.clock.advance(5 * 3600)
    assert rig.service.list_for(ADMIN) == ()  # expired sessions are not listed
    assert rig.service.sweep_expired() == tuple(sorted((alice.id, bob.id)))
    assert rig.gateway.snapshot() == ()
    assert rig.world.access.get_grant(alice.id).status is GrantStatus.EXPIRED


def test_the_sweep_skips_a_reservation_whose_peer_cannot_be_dropped(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.world.clock.advance(5 * 3600)
    rig.gateway.fail_next("remove_peer")
    assert rig.service.sweep_expired() == ()
    assert rig.world.access.get_grant(alice.id).status is GrantStatus.ACTIVE
    assert rig.service.sweep_expired() == (alice.id,)


def test_a_credential_failure_is_audited_and_the_retry_finishes_the_job(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.world.keys.fail("revoke")
    before = len(rig.world.audit.events)
    with pytest.raises(CredentialRevocationFailed):
        rig.service.revoke(ADMIN, alice.id, reason="cut")
    assert rig.gateway.snapshot() == ()  # the peer is gone: access is cut
    stored = rig.world.access.get_grant(alice.id)
    assert stored.status is GrantStatus.REVOKED and not stored.credentials_revoked
    failure = [
        e
        for e in rig.world.audit.events[before:]
        if e.action == "vpn.session.revoke" and e.outcome is AuditOutcome.FAILURE
    ]
    assert failure and failure[0].details["error_code"] == "credential_revocation_failed"
    assert failure[0].actor == ADMIN.id and failure[0].correlation_id == alice.correlation_id
    # not listed or readable any more, but the retry still reaches the grant
    assert rig.service.list_for(ADMIN) == ()
    with pytest.raises(VpnSessionNotFound):
        rig.service.get(ADMIN, alice.id)
    rig.service.revoke(ADMIN, alice.id, reason="cut again")
    assert rig.world.access.get_grant(alice.id).credentials_revoked
    done = [
        e
        for e in rig.world.audit.events
        if e.action == "vpn.session.revoke" and e.outcome is AuditOutcome.SUCCESS
    ]
    assert len(done) == 1
    with pytest.raises(VpnSessionNotFound):  # finished: nothing left to retry
        rig.service.revoke(ADMIN, alice.id, reason="again")


def test_an_unfinished_revocation_stays_invisible_to_other_tenants(rig: Rig) -> None:
    alice = rig.grant("alice")
    rig.world.keys.fail("revoke")
    with pytest.raises(CredentialRevocationFailed):
        rig.service.revoke(ADMIN, alice.id, reason="cut")
    with pytest.raises(VpnSessionNotFound) as foreign:
        rig.service.revoke(ADMIN_B, alice.id, reason="not mine")
    with pytest.raises(VpnSessionNotFound) as missing:
        rig.service.revoke(ADMIN_B, "grt_999999", reason="not mine")
    assert (foreign.value.code, foreign.value.message, foreign.value.details) == (
        missing.value.code,
        missing.value.message,
        missing.value.details,
    )
    assert not rig.world.access.get_grant(alice.id).credentials_revoked
