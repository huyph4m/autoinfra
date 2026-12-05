"""Access: user VPN (WireGuard/OpenVPN) and site-to-site tunnels (task T08; plan §8, §10.2,
§10.5, §9). Everything is simulated: configuration is rendered as text, no interface is
touched, and private key material never exists here, only ``secret://`` references from an
injected ``KeyProvider``.

User access
    ``AccessService.issue_grant(scope, spec, actor=...)`` - individual, time-bound grant;
    routes derive from the reservation's targets (``route_policy``); idempotent per
    identity and reservation. ``render_config``, ``start_session``/``end_session``,
    ``active_grants``/``active_sessions``, ``revoke_grant``, ``sweep_expired``,
    ``emergency_disconnect`` (quarantine first), ``lift_quarantine``,
    ``revoke_reservation``. Scope comes from ``build_scope(reservation, topology, ...)``.

Site to site
    ``RouteMatrix`` + ``validate_route_matrix`` (every finding rejects);
    ``SiteToSiteService`` - ``create_tunnel`` (per-POC VRF, default-deny firewall),
    ``validate_tunnel`` (activates and advertises), ``suspend_tunnel``,
    ``request_stop`` (stop authority only), ``teardown`` -> hashed ``TeardownRecord``
    (withdraw routes, revoke credentials, remove keys and firewall rules, verify no path).

Integration
    ``SimulatedAccessAdapter`` (access family, passes the adapter conformance suite) and
    ``ReservationAccessRevoker`` (implements the workflow ``AccessRevoker`` hook).
    Depends on ``cyberrange.policy`` for the shared egress prefix rules.
"""

from cyberrange.access.adapter import (
    ACCESS_VERSION,
    SimulatedAccessAdapter,
    access_manifest,
)
from cyberrange.access.backends import (
    OpenVpnBackend,
    VpnBackend,
    WireGuardBackend,
    default_backends,
)
from cyberrange.access.dataplane import (
    FirewallRule,
    InMemoryTunnelBackend,
    TunnelBackend,
    rules_for,
)
from cyberrange.access.errors import (
    AccessDeniedError,
    AccessError,
    CredentialRevocationFailed,
    GatewayPeerFailed,
    GrantNotActiveError,
    RouteMatrixInvalid,
    RoutePolicyViolation,
    SessionRevocationFailed,
    TeardownIncompleteError,
    VpnPermissionError,
    VpnSessionNotFound,
)
from cyberrange.access.keys import KeyMaterial, KeyProvider
from cyberrange.access.matrix import (
    DnsMode,
    DnsPolicy,
    MatrixContext,
    MatrixFinding,
    MatrixValidation,
    NatDesign,
    RouteEntry,
    RouteMatrix,
    validate_route_matrix,
)
from cyberrange.access.models import (
    AccessGrant,
    AccessSession,
    AssignedRoute,
    EmergencyDisconnectResult,
    GatewaySettings,
    GrantStatus,
    QuarantineRecord,
    RenderedConfig,
    ReservationAccessScope,
    TargetRoute,
)
from cyberrange.access.peers import GrantPeers
from cyberrange.access.revoker import ReservationAccessRevoker
from cyberrange.access.route_policy import AccessPolicy, RouteViolation
from cyberrange.access.scope import build_scope, grantable_nodes
from cyberrange.access.service import AccessService
from cyberrange.access.sessions import (
    VPN_SESSION_REVOKE,
    VPN_SESSION_VIEW,
    PeerObservation,
    SessionGateway,
    VpnSession,
    VpnSessionService,
)
from cyberrange.access.store import AccessStore, InMemoryAccessStore, SqliteAccessStore
from cyberrange.access.tunnel_models import (
    TEARDOWN_ORDER,
    TUNNEL_TRANSITIONS,
    StepStatus,
    TeardownRecord,
    TeardownStep,
    TeardownStepName,
    Tunnel,
    TunnelState,
)
from cyberrange.access.tunnels import SiteToSiteService, TunnelValidationReport, ValidationCheck

__all__ = [
    "ACCESS_VERSION",
    "TEARDOWN_ORDER",
    "TUNNEL_TRANSITIONS",
    "VPN_SESSION_REVOKE",
    "VPN_SESSION_VIEW",
    "AccessDeniedError",
    "AccessError",
    "AccessGrant",
    "AccessPolicy",
    "AccessService",
    "AccessSession",
    "AccessStore",
    "AssignedRoute",
    "CredentialRevocationFailed",
    "DnsMode",
    "DnsPolicy",
    "EmergencyDisconnectResult",
    "FirewallRule",
    "GatewayPeerFailed",
    "GatewaySettings",
    "GrantNotActiveError",
    "GrantPeers",
    "GrantStatus",
    "InMemoryAccessStore",
    "InMemoryTunnelBackend",
    "KeyMaterial",
    "KeyProvider",
    "MatrixContext",
    "MatrixFinding",
    "MatrixValidation",
    "NatDesign",
    "OpenVpnBackend",
    "PeerObservation",
    "QuarantineRecord",
    "RenderedConfig",
    "ReservationAccessRevoker",
    "ReservationAccessScope",
    "RouteEntry",
    "RouteMatrix",
    "RouteMatrixInvalid",
    "RoutePolicyViolation",
    "RouteViolation",
    "SessionGateway",
    "SessionRevocationFailed",
    "SimulatedAccessAdapter",
    "SiteToSiteService",
    "SqliteAccessStore",
    "StepStatus",
    "TargetRoute",
    "TeardownIncompleteError",
    "TeardownRecord",
    "TeardownStep",
    "TeardownStepName",
    "Tunnel",
    "TunnelBackend",
    "TunnelState",
    "TunnelValidationReport",
    "ValidationCheck",
    "VpnBackend",
    "VpnPermissionError",
    "VpnSession",
    "VpnSessionNotFound",
    "VpnSessionService",
    "WireGuardBackend",
    "access_manifest",
    "build_scope",
    "default_backends",
    "grantable_nodes",
    "rules_for",
    "validate_route_matrix",
]
