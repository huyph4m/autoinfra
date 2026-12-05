"""T57 carry A (from the T56 review): issuing a grant adds its peer to the gateway, revoking
removes it before the keys are revoked, and the session list says truthfully whether the
peer exists. No test touches a network: the gateway is the in-memory simulated one."""

from __future__ import annotations

import pytest

from cyberrange.access import (
    AccessService,
    GatewayPeerFailed,
    GrantStatus,
    InMemoryAccessStore,
    VpnSessionService,
)
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.access_gateway import (
    GatewayGrantPeers,
    SessionBridge,
    SimulatedGateway,
)
from cyberrange.connections import CatalogConnectionPermissions
from cyberrange.domain import FixedClock, Principal, RecordingAuditSink, Role, SequentialIdFactory

from .world import GATEWAY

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
