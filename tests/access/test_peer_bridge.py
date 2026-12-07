"""T57 carry A (from the T56 review): issuing a grant adds its peer to the gateway, revoking
removes it before the keys are revoked, and the session list says truthfully whether the
peer exists. No test touches a network: the gateway is the in-memory simulated one."""

from __future__ import annotations

import pytest

from cyberrange.access import (
    AccessService,
    CredentialRevocationFailed,
    GatewayPeerFailed,
    GrantStatus,
    InMemoryAccessStore,
    InMemoryTunnelBackend,
    ReservationAccessRevoker,
    SiteToSiteService,
    TeardownIncompleteError,
    VpnSessionService,
)
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.access_gateway import (
    GatewayGrantPeers,
    SessionBridge,
    SimulatedGateway,
)
from cyberrange.connections import CatalogConnectionPermissions
from cyberrange.domain import (
    AuditOutcome,
    FixedClock,
    Principal,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
)

from .world import GATEWAY, good_matrix

ADMIN = Principal(id="admin-a", tenant="tenant-a", roles=(Role.TENANT_ADMIN.value,))


class Rig:
    def __init__(self, *, bridged: bool = True) -> None:
        self.clock, self.ids, self.audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
        self.log: list[str] = []
        self.keys = FakeKeyProvider(self.log)
        self.gateway = SimulatedGateway(clock=self.clock)
        remove = self.gateway.remove_peer

        def logged_remove(public_key: str) -> bool:
            self.log.append("gateway.remove_peer")
            return remove(public_key)

        self.gateway.remove_peer = logged_remove  # type: ignore[method-assign]
        self.store = InMemoryAccessStore()
        self.scope = sample_scope()
        self.access = AccessService(
            store=self.store,
            keys=self.keys,
            gateway=GATEWAY,
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
            peers=GatewayGrantPeers(self.gateway) if bridged else None,
        )
        self.sessions = VpnSessionService(
            store=self.store,
            access=self.access,
            gateway=SessionBridge(self.gateway),
            permissions=CatalogConnectionPermissions(None),
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
        )
        self.tunnel_backend = InMemoryTunnelBackend(self.log)
        self.s2s = SiteToSiteService(
            store=self.store,
            keys=self.keys,
            backend=self.tunnel_backend,
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
        )
        self.revoker = ReservationAccessRevoker(self.access, self.s2s)

    def issue(self, who: str = "alice"):  # type: ignore[no-untyped-def]
        spec = next(s for s in self.scope.requested_grants if s.principal == who)
        return self.access.issue_grant(self.scope, spec, actor="issuer")

    def peer_keys(self) -> set[str]:
        return {p.public_key for p in self.gateway.list_peers()}


def test_an_issued_grant_is_a_peer_and_the_session_list_says_so() -> None:
    rig = Rig()
    grant = rig.issue()
    (peer,) = rig.gateway.list_peers()
    assert peer.public_key == grant.public_key
    assert peer.client_address == grant.client_address
    assert tuple(sorted(peer.routes)) == grant.route_prefixes
    assert peer.created_by_platform and peer.label.startswith("cyberrange:")
    (session,) = rig.sessions.list_for(ADMIN)
    assert session.peer_present is True and session.gateway_readable is True


def test_without_the_bridge_peer_present_is_false() -> None:
    rig = Rig(bridged=False)
    rig.issue()
    (session,) = rig.sessions.list_for(ADMIN)
    assert session.peer_present is False


def test_a_repeated_issue_returns_the_grant_and_holds_one_peer() -> None:
    rig = Rig()
    first, again = rig.issue(), rig.issue()
    assert again.id == first.id and len(rig.gateway.list_peers()) == 1


def test_revoking_a_grant_removes_the_peer_before_the_keys_are_revoked() -> None:
    rig = Rig()
    grant = rig.issue()
    mark = len(rig.log)
    rig.access.revoke_grant(grant.id, actor="issuer", reason="done")
    assert rig.peer_keys() == set()
    after = rig.log[mark:]
    # the peer went first; only then was the key provider asked to revoke and destroy
    assert after.index("gateway.remove_peer") < min(
        i for i, line in enumerate(after) if line.startswith("keys.revoke")
    )
    assert rig.sessions.list_for(ADMIN) == ()


def test_a_gateway_that_cannot_hold_the_peer_means_no_grant_and_no_key() -> None:
    rig = Rig()
    rig.gateway.fail_next("add_peer")
    spec = next(s for s in rig.scope.requested_grants if s.principal == "alice")
    with pytest.raises(GatewayPeerFailed) as raised:
        rig.access.issue_grant(rig.scope, spec, actor="issuer")
    assert raised.value.code == "gateway_peer_failed"
    assert rig.store.grants_for(rig.scope.reservation_id) == ()
    assert rig.peer_keys() == set()
    assert rig.keys._live == {}  # the key issued for the refused grant was destroyed
    again = rig.access.issue_grant(rig.scope, spec, actor="issuer")  # retry works
    assert again.status is GrantStatus.ACTIVE and len(rig.gateway.list_peers()) == 1


def test_a_peer_that_cannot_be_removed_leaves_the_credentials_and_can_be_retried() -> None:
    rig = Rig()
    grant = rig.issue()
    rig.gateway.fail_next("remove_peer")
    with pytest.raises(GatewayPeerFailed):
        rig.access.revoke_grant(grant.id, actor="issuer", reason="done")
    stored = rig.store.get_grant(grant.id)
    assert stored.status is GrantStatus.REVOKED and stored.credentials_revoked is False
    done = rig.access.revoke_grant(grant.id, actor="issuer", reason="done")
    assert done.credentials_revoked is True and rig.peer_keys() == set()


def test_a_peer_the_platform_did_not_create_is_never_removed() -> None:
    rig = Rig()
    grant = rig.issue()
    rig.gateway.remove_peer(grant.public_key)
    rig.gateway.plant_foreign_peer(grant.public_key, "10.250.0.9/32", ("10.20.1.10/32",))
    with pytest.raises(GatewayPeerFailed):
        rig.access.revoke_grant(grant.id, actor="issuer", reason="done")
    assert grant.public_key in rig.peer_keys()  # the administrator's peer is untouched


def test_attach_peers_binds_once() -> None:
    rig = Rig(bridged=False)
    rig.access.attach_peers(GatewayGrantPeers(rig.gateway))
    rig.issue()
    assert len(rig.gateway.list_peers()) == 1
    with pytest.raises(Exception) as raised:
        rig.access.attach_peers(GatewayGrantPeers(rig.gateway))
    assert getattr(raised.value, "code", "") == "peers_attached"


def test_issue_grant_removes_stray_peer_when_readback_fails() -> None:
    rig = Rig()
    add_peer = rig.gateway.add_peer

    def add_then_fail_readback(spec):  # type: ignore[no-untyped-def]
        peer = add_peer(spec)
        rig.gateway.fail_next("list_peers")
        return peer

    rig.gateway.add_peer = add_then_fail_readback  # type: ignore[method-assign]
    spec = next(s for s in rig.scope.requested_grants if s.principal == "alice")
    with pytest.raises(GatewayPeerFailed) as raised:
        rig.access.issue_grant(rig.scope, spec, actor="issuer")
    assert raised.value.code == "gateway_peer_failed"
    assert rig.store.grants_for(rig.scope.reservation_id) == ()
    assert rig.peer_keys() == set()  # stray peer added before read-back failure was dropped
    assert rig.keys._live == {}


def test_emergency_disconnect_revokes_remaining_grants_when_one_peer_fails() -> None:
    rig = Rig()
    alice, bob = rig.issue("alice"), rig.issue("bob")
    rig.gateway.fail_next("remove_peer")
    before = len(rig.audit.events)
    result = rig.access.emergency_disconnect(
        rig.scope.reservation_id,
        correlation_id=rig.scope.correlation_id,
        actor="trainer",
        reason="containment",
        tenant=rig.scope.tenant,
    )
    assert set(result.revoked_grants) == {alice.id, bob.id}
    assert result.failures == (alice.id,)
    assert (
        rig.quarantine_active()
        if hasattr(rig, "quarantine_active")
        else (result.quarantine is not None and result.quarantine.active)
    )
    # bob was still fully revoked (peer and keys gone); alice's peer remains for retry
    assert rig.peer_keys() == {alice.public_key}
    assert not rig.keys.exists(bob.key_id)
    assert rig.keys.exists(alice.key_id)
    assert rig.store.get_grant(bob.id).credentials_revoked is True
    assert rig.store.get_grant(alice.id).status is GrantStatus.REVOKED
    assert rig.store.get_grant(alice.id).credentials_revoked is False
    events = rig.audit.events[before:]
    peer_failures = [
        e
        for e in events
        if e.action == "access.grant.revoke"
        and e.outcome is AuditOutcome.FAILURE
        and e.details.get("error_code") == "gateway_peer_failed"
    ]
    assert [e.subject_id for e in peer_failures] == [alice.id]
    emergency = [e for e in events if e.action == "access.emergency.disconnect"][-1]
    assert emergency.outcome is AuditOutcome.FAILURE
    assert tuple(emergency.details["revocation_failures"]) == (alice.id,)

    # retry completes cleanly once the gateway responds again
    retried = rig.access.emergency_disconnect(
        rig.scope.reservation_id,
        correlation_id=rig.scope.correlation_id,
        actor="trainer",
        reason="containment",
        tenant=rig.scope.tenant,
    )
    assert retried.failures == ()
    assert rig.peer_keys() == set()
    assert not rig.keys.exists(alice.key_id)
    assert rig.store.get_grant(alice.id).credentials_revoked is True
    assert rig.audit.events[-1].action == "access.emergency.disconnect"
    assert rig.audit.events[-1].outcome is AuditOutcome.SUCCESS


def test_reservation_closeout_revokes_remaining_grants_and_tunnels_when_one_peer_fails() -> None:
    rig = Rig()
    alice, bob = rig.issue("alice"), rig.issue("bob")
    tunnel = rig.s2s.create_tunnel(rig.scope, good_matrix(), actor="poc-owner")
    rig.clock.advance(15 * 60)
    assert rig.s2s.validate_tunnel(tunnel.id, actor="poc-owner").activated
    rig.gateway.fail_next("remove_peer")
    before = len(rig.audit.events)
    with pytest.raises(TeardownIncompleteError) as raised:
        rig.revoker.revoke(
            reservation_id=rig.scope.reservation_id,
            correlation_id=rig.scope.correlation_id,
            actor="workflow-engine",
        )
    assert raised.value.details["grant_ids"] == [alice.id]
    assert raised.value.details["tunnel_ids"] == []
    # bob's grant and the site-to-site tunnel were still revoked/torn down
    assert rig.peer_keys() == {alice.public_key}
    assert not rig.keys.exists(bob.key_id)
    assert rig.store.get_grant(bob.id).credentials_revoked is True
    assert rig.tunnel_backend.remaining_paths(tunnel.id) == ()
    peer_failures = [
        e
        for e in rig.audit.events[before:]
        if e.action == "access.grant.revoke"
        and e.outcome is AuditOutcome.FAILURE
        and e.details.get("error_code") == "gateway_peer_failed"
    ]
    assert [e.subject_id for e in peer_failures] == [alice.id]

    # retry finishes the one remaining peer and credential cleanup
    done = rig.revoker.revoke(
        reservation_id=rig.scope.reservation_id,
        correlation_id=rig.scope.correlation_id,
        actor="workflow-engine",
    )
    assert done == (alice.id,)
    assert rig.peer_keys() == set()
    assert not rig.keys.exists(alice.key_id)
    assert rig.store.get_grant(alice.id).credentials_revoked is True


def test_sweep_expired_continues_past_a_peer_removal_failure_and_retry_completes() -> None:
    rig = Rig()
    alice, bob = rig.issue("alice"), rig.issue("bob")
    rig.clock.advance(5 * 3600)
    rig.gateway.fail_next("remove_peer")
    with pytest.raises(CredentialRevocationFailed) as raised:
        rig.access.sweep_expired()
    assert raised.value.details["grant_ids"] == [alice.id]
    assert rig.peer_keys() == {alice.public_key}
    assert rig.store.get_grant(bob.id).status is GrantStatus.EXPIRED
    assert rig.store.get_grant(bob.id).credentials_revoked is True
    assert rig.store.get_grant(alice.id).status is GrantStatus.EXPIRED
    assert rig.store.get_grant(alice.id).credentials_revoked is False
    swept = rig.access.sweep_expired()
    assert [g.id for g in swept] == [alice.id]
    assert rig.peer_keys() == set()
    assert rig.store.get_grant(alice.id).credentials_revoked is True
