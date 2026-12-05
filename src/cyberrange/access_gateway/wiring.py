"""Composition helpers: reach the gateway through its connection; bridge it to sessions."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from cyberrange.access.models import AccessGrant
from cyberrange.access.sessions import PeerObservation
from cyberrange.access_gateway.adapter import GatewayFactory
from cyberrange.access_gateway.client import GatewayClient, ensure_peer, remove_platform_peer
from cyberrange.access_gateway.live import HttpGatewayClient, live_gateway_gate
from cyberrange.access_gateway.models import LABEL_PREFIX, GatewayHealth, GatewayPeer, PeerSpec
from cyberrange.access_gateway.simulated import SimulatedGateway
from cyberrange.adapters import ProbeTarget
from cyberrange.domain import Clock


class ConnectionGateway:
    """A gateway client that resolves its connection on every call (so a rotated credential
    or a disabled connection takes effect at once) and builds the real client from it."""

    def __init__(
        self,
        resolve: Callable[[], ProbeTarget],
        factory: Callable[[ProbeTarget], GatewayClient],
    ) -> None:
        self._resolve = resolve
        self._factory = factory

    def _client(self) -> GatewayClient:
        return self._factory(self._resolve())

    def health(self) -> GatewayHealth:
        return self._client().health()

    def list_peers(self) -> tuple[GatewayPeer, ...]:
        return self._client().list_peers()

    def add_peer(self, spec: PeerSpec) -> GatewayPeer:
        return self._client().add_peer(spec)

    def remove_peer(self, public_key: str) -> bool:
        return self._client().remove_peer(public_key)


class SessionBridge:
    """Adapts a gateway client to the session service's ``SessionGateway``."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    def observe(self) -> Mapping[str, PeerObservation]:
        return {
            p.public_key: PeerObservation(
                last_handshake=p.last_handshake,
                connected_since=p.connected_since,
                rx_bytes=p.rx_bytes,
                tx_bytes=p.tx_bytes,
                remote_endpoint=p.remote_endpoint,
            )
            for p in self._gateway.list_peers()
        }

    def disconnect(self, public_key: str) -> None:
        remove_platform_peer(self._gateway, public_key)


class GatewayGrantPeers:
    """The ``access.GrantPeers`` bridge: a grant is held on the gateway as exactly one peer
    (its key, its one tunnel address, the grant's routes), proven by read-back, and removed
    again only if the platform created it (a peer an administrator added by hand is refused)."""

    def __init__(self, gateway: GatewayClient) -> None:
        self._gateway = gateway

    @staticmethod
    def spec_of(grant: AccessGrant) -> PeerSpec:
        return PeerSpec(
            public_key=grant.public_key,
            client_address=grant.client_address,
            routes=tuple(r.prefix for r in grant.routes),
            label=f"{LABEL_PREFIX}access:{grant.reservation_id}:{grant.identity}",
            bandwidth_mbps=grant.bandwidth_limit_mbps,
        )

    def ensure(self, grant: AccessGrant) -> None:
        ensure_peer(self._gateway, self.spec_of(grant))

    def remove(self, grant: AccessGrant) -> None:
        remove_platform_peer(self._gateway, grant.public_key)


def gateway_factory(*, gateway: GatewayClient, environ: Mapping[str, str]) -> GatewayFactory:
    """How the adapter turns its resolved connection into a client: the live HTTPS client only
    on the owner's opt-in (the same gate as :func:`build_vpn_gateway`), otherwise the one
    simulated gateway, so nothing reaches a network by default."""
    gate = live_gateway_gate(environ)
    if gate.ok and gate.connection_id is not None:
        return lambda target: HttpGatewayClient(target, allow_live=True)
    return lambda _target: gateway


def build_vpn_gateway(
    *,
    clock: Clock,
    environ: Mapping[str, str],
    target_for: Callable[[str], ProbeTarget],
) -> GatewayClient:
    """The simulated gateway unless the owner opted in (``CYBERRANGE_LIVE_VPN_GATEWAY=1`` and
    ``CYBERRANGE_VPN_GATEWAY_CONNECTION``); then a live client reached only through that
    connection (``target_for(connection_id)``, e.g. ``ConnectionService.target_as_system``)."""
    gate = live_gateway_gate(environ)
    if not gate.ok or gate.connection_id is None:
        return SimulatedGateway(clock=clock)
    connection_id = gate.connection_id
    return ConnectionGateway(
        lambda: target_for(connection_id),
        lambda target: HttpGatewayClient(target, allow_live=True),
    )
