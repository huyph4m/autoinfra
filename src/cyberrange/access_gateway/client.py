"""The gateway client protocol and the platform-side safety helpers around it.

A :class:`GatewayClient` is the platform's view of the management agent on a WireGuard
gateway (see ``docs/runbooks/vpn.md`` for the proposed agent API). Implementations:
:class:`~cyberrange.access_gateway.simulated.SimulatedGateway` (default, in memory) and
:class:`~cyberrange.access_gateway.live.HttpGatewayClient` (opt-in, stdlib HTTPS).

The helpers here hold the rules that must not depend on the agent being well behaved: a peer
the platform did not create is never removed or changed, and a peer is verified by reading it
back.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from cyberrange.access_gateway.errors import (
    GatewayConflictError,
    GatewayError,
    PeerNotManagedError,
)
from cyberrange.access_gateway.models import LABEL_PREFIX, GatewayHealth, GatewayPeer, PeerSpec


@runtime_checkable
class GatewayClient(Protocol):
    def health(self) -> GatewayHealth:
        """Reachability and agent health (no side effects)."""
        ...

    def list_peers(self) -> tuple[GatewayPeer, ...]:
        """Every peer on the interface (platform-created or not) with live state, sorted by
        public key."""
        ...

    def add_peer(self, spec: PeerSpec) -> GatewayPeer:
        """Create the peer (marked ``managed`` by the agent). Repeating an identical request
        returns the existing peer; a different peer under the same key is a
        :class:`GatewayConflictError`, never an overwrite."""
        ...

    def remove_peer(self, public_key: str) -> bool:
        """Remove a **managed** peer. ``False`` if it is absent; an unmanaged peer is refused
        with :class:`PeerNotManagedError`."""
        ...


def find_peer(gateway: GatewayClient, public_key: str) -> GatewayPeer | None:
    return next((p for p in gateway.list_peers() if p.public_key == public_key), None)


def ensure_peer(gateway: GatewayClient, spec: PeerSpec) -> GatewayPeer:
    """Make the gateway hold exactly ``spec`` for its key and prove it by reading it back.

    An existing identical platform peer is left alone; anything else under the same key (a
    foreign peer, other routes or address) is a conflict and nothing is changed."""
    existing = find_peer(gateway, spec.public_key)
    if existing is not None and not (existing.created_by_platform and existing.matches(spec)):
        raise GatewayConflictError(
            "the gateway already holds a different peer for this key",
            details={"managed": existing.managed},
        )
    if existing is None:
        gateway.add_peer(spec)
    peer = find_peer(gateway, spec.public_key)
    if peer is None or not peer.created_by_platform or not peer.matches(spec):
        raise GatewayError(
            "the gateway did not report the peer that was just added",
            code="gateway_readback_mismatch",
        )
    return peer


def remove_platform_peer(
    gateway: GatewayClient, public_key: str, *, label_prefix: str = LABEL_PREFIX
) -> bool:
    """Remove the peer if it exists and the platform created it; verify it is gone.

    Returns ``True`` if a peer was removed, ``False`` if none existed. A peer that is not
    ``managed`` or lacks ``label_prefix`` is refused (invariant 3)."""
    existing = find_peer(gateway, public_key)
    if existing is None:
        return False
    if not (existing.created_by_platform and existing.label.startswith(label_prefix)):
        raise PeerNotManagedError("the peer was not created by this platform; it is not removed")
    gateway.remove_peer(public_key)
    if find_peer(gateway, public_key) is not None:
        raise GatewayError("the peer is still present after removal", code="gateway_peer_remains")
    return True
