"""WireGuard gateway access adapter (task T56; decision D16).

``WireGuardGatewayAdapter`` applies user grants as peers on a WireGuard gateway through its
management agent, reached only via a saved ``vpn_gateway`` connection (T46). ``SimulatedGateway``
is the default, in-memory gateway with the same protocol; ``HttpGatewayClient`` is the opt-in
live client (stdlib HTTPS). ``reconcile_peers`` reports peers no grant accounts for and never
removes one the platform did not create. See ``docs/runbooks/vpn.md``.
"""

from cyberrange.access_gateway.adapter import (
    ADAPTER_NAME,
    GATEWAY_CONNECTION_TYPE,
    GatewayFactory,
    TargetResolver,
    WireGuardGatewayAdapter,
    gateway_manifest,
)
from cyberrange.access_gateway.client import (
    GatewayClient,
    ensure_peer,
    find_peer,
    remove_platform_peer,
)
from cyberrange.access_gateway.errors import (
    GatewayConflictError,
    GatewayError,
    LiveGatewayDisabledError,
    PeerNotManagedError,
)
from cyberrange.access_gateway.live import (
    CONNECTION_VARIABLE,
    LIVE_VARIABLE,
    HttpGatewayClient,
    LiveGate,
    live_gateway_gate,
)
from cyberrange.access_gateway.models import (
    LABEL_PREFIX,
    GatewayHealth,
    GatewayPeer,
    PeerSpec,
)
from cyberrange.access_gateway.reconcile import ReconciliationReport, reconcile_peers
from cyberrange.access_gateway.simulated import SimulatedGateway
from cyberrange.access_gateway.wiring import (
    ConnectionGateway,
    GatewayGrantPeers,
    SessionBridge,
    build_vpn_gateway,
    gateway_factory,
)

__all__ = [
    "ADAPTER_NAME",
    "CONNECTION_VARIABLE",
    "GATEWAY_CONNECTION_TYPE",
    "LABEL_PREFIX",
    "LIVE_VARIABLE",
    "ConnectionGateway",
    "GatewayClient",
    "GatewayConflictError",
    "GatewayError",
    "GatewayFactory",
    "GatewayGrantPeers",
    "GatewayHealth",
    "GatewayPeer",
    "HttpGatewayClient",
    "LiveGate",
    "LiveGatewayDisabledError",
    "PeerNotManagedError",
    "PeerSpec",
    "ReconciliationReport",
    "SessionBridge",
    "SimulatedGateway",
    "TargetResolver",
    "WireGuardGatewayAdapter",
    "build_vpn_gateway",
    "ensure_peer",
    "find_peer",
    "gateway_factory",
    "gateway_manifest",
    "live_gateway_gate",
    "reconcile_peers",
    "remove_platform_peer",
]
