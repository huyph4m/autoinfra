"""Errors of the WireGuard gateway access adapter. Every one carries a stable code.

Messages and details name *what* failed (an operation, an HTTP status class, a reference
name); they never carry the gateway's response body, the endpoint, a token or a key.
"""

from __future__ import annotations

from cyberrange.access import AccessError

UNREACHABLE = "gateway_unreachable"
TIMEOUT = "gateway_timeout"
AUTH_FAILED = "gateway_auth_failed"
TLS_FAILED = "gateway_tls_verification_failed"
PROTOCOL = "gateway_protocol_error"
REJECTED = "gateway_rejected"
PEER_CONFLICT = "gateway_peer_conflict"
PEER_NOT_MANAGED = "gateway_peer_not_managed"
LIVE_DISABLED = "gateway_live_disabled"


class GatewayError(AccessError):
    """The gateway (or its management agent) could not do what was asked."""

    default_code = "gateway_error"

    @property
    def retryable(self) -> bool:
        return self.code in {UNREACHABLE, TIMEOUT, PROTOCOL}


class GatewayConflictError(GatewayError):
    """The gateway already holds a peer with this public key but not the one asked for."""

    default_code = PEER_CONFLICT


class PeerNotManagedError(GatewayError):
    """The peer was not created by this platform; the platform never changes it."""

    default_code = PEER_NOT_MANAGED


class LiveGatewayDisabledError(GatewayError):
    """A live gateway client was requested without the owner's explicit opt-in."""

    default_code = LIVE_DISABLED
