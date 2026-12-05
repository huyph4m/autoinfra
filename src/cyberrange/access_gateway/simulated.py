"""An in-memory gateway with the same protocol as the live management agent.

It is the default for every test and for development: no socket, no process. It mirrors the
agent's rules (a request cannot set ``managed``; an identical add is idempotent; a different
add under the same key conflicts; an unmanaged peer cannot be removed or changed) and offers
hooks to plant foreign peers, drive handshakes with the injected clock, and inject failures.
"""

from __future__ import annotations

import ipaddress
import threading
from datetime import datetime

from cyberrange.access_gateway.errors import (
    PEER_NOT_MANAGED,
    UNREACHABLE,
    GatewayConflictError,
    GatewayError,
    PeerNotManagedError,
)
from cyberrange.access_gateway.models import GatewayHealth, GatewayPeer, PeerSpec
from cyberrange.domain import Clock


class SimulatedGateway:
    def __init__(self, *, clock: Clock, interface: str = "wg0") -> None:
        self._clock = clock
        self._interface = interface
        self._peers: dict[str, GatewayPeer] = {}
        self._lock = threading.RLock()
        self._healthy = True
        self._fail: dict[str, int] = {}
        self.calls: list[str] = []
        """Operation names in order (no keys, no addresses): what the gateway was asked."""

    # -- test hooks -----------------------------------------------------------------

    def set_healthy(self, healthy: bool) -> None:
        self._healthy = healthy

    def fail_next(self, operation: str, times: int = 1) -> None:
        """Make the next ``times`` calls of ``operation`` fail as an unreachable agent."""
        self._fail[operation] = times

    def plant_foreign_peer(
        self,
        public_key: str,
        client_address: str,
        routes: tuple[str, ...] = (),
        label: str = "hand-made",
        *,
        managed: bool = False,
    ) -> GatewayPeer:
        """A peer an administrator added by hand (the platform did not create it)."""
        peer = GatewayPeer(
            public_key=public_key,
            client_address=client_address,
            routes=routes,
            label=label,
            managed=managed,
        )
        with self._lock:
            self._peers[public_key] = peer
        return peer

    def handshake(
        self,
        public_key: str,
        *,
        at: datetime | None = None,
        since: datetime | None = None,
        remote_endpoint: str = "203.0.113.7:51820",
        rx_bytes: int = 1000,
        tx_bytes: int = 2000,
    ) -> None:
        """Record a client handshake (state only; the peer must exist)."""
        now = at or self._clock.now()
        with self._lock:
            peer = self._peers[public_key]
            self._peers[public_key] = peer.evolve(
                last_handshake=now,
                connected_since=peer.connected_since or since or now,
                remote_endpoint=remote_endpoint,
                rx_bytes=rx_bytes,
                tx_bytes=tx_bytes,
            )

    def snapshot(self) -> tuple[GatewayPeer, ...]:
        """The full state, without counting as a call."""
        with self._lock:
            return tuple(self._peers[k] for k in sorted(self._peers))

    # -- the protocol ---------------------------------------------------------------

    def _enter(self, operation: str) -> None:
        self.calls.append(operation)
        if self._fail.get(operation, 0) > 0:
            self._fail[operation] -= 1
            raise GatewayError("the gateway agent is unreachable", code=UNREACHABLE)

    def health(self) -> GatewayHealth:
        self._enter("health")
        return GatewayHealth(
            healthy=self._healthy, interface=self._interface, peers=len(self._peers)
        )

    def list_peers(self) -> tuple[GatewayPeer, ...]:
        self._enter("list_peers")
        return self.snapshot()

    def add_peer(self, spec: PeerSpec) -> GatewayPeer:
        self._enter("add_peer")
        with self._lock:
            existing = self._peers.get(spec.public_key)
            if existing is not None:
                if existing.created_by_platform and existing.matches(spec):
                    return existing
                raise GatewayConflictError("a different peer holds this key")
            address = ipaddress.ip_network(spec.client_address)
            for other in self._peers.values():
                if ipaddress.ip_network(other.client_address) == address:
                    raise GatewayConflictError("the client address is already in use")
            peer = GatewayPeer(
                public_key=spec.public_key,
                client_address=spec.client_address,
                routes=spec.routes,
                label=spec.label,
                managed=True,
                bandwidth_mbps=spec.bandwidth_mbps,
            )
            self._peers[spec.public_key] = peer
            return peer

    def remove_peer(self, public_key: str) -> bool:
        self._enter("remove_peer")
        with self._lock:
            peer = self._peers.get(public_key)
            if peer is None:
                return False
            if not peer.managed:
                raise PeerNotManagedError("the peer is not managed", code=PEER_NOT_MANAGED)
            del self._peers[public_key]
            return True
