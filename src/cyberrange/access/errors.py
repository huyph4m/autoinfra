"""Errors raised by ``cyberrange.access``. Every one carries a stable machine-readable code."""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    InvariantViolationError,
    NotFoundError,
    PolicyDeniedError,
)

# Stable codes (also used as audit ``details`` values).
ROUTE_POLICY_VIOLATION = "route_policy_violation"
ROUTE_MATRIX_INVALID = "route_matrix_invalid"
GRANT_NOT_ACTIVE = "grant_not_active"
RESERVATION_QUARANTINED = "reservation_quarantined"
RESERVATION_NOT_ACTIVE = "reservation_not_active"
GRANT_NOT_REQUESTED = "grant_not_requested"
CREDENTIAL_REVOCATION_FAILED = "credential_revocation_failed"
GATEWAY_PEER_FAILED = "gateway_peer_failed"
TEARDOWN_INCOMPLETE = "teardown_incomplete"
STOP_NOT_AUTHORISED = "stop_not_authorised"
MFA_REQUIRED = "mfa_required"


class AccessError(CyberRangeError):
    """Base class of access errors."""

    default_code = "access_error"


class RoutePolicyViolation(PolicyDeniedError):
    """Requested routes broke the route policy. ``details["violations"]`` lists each
    ``{code, prefix, reason}``; there is no override path."""

    default_code = ROUTE_POLICY_VIOLATION


class RouteMatrixInvalid(PolicyDeniedError):
    """A site-to-site route matrix failed validation (``details["findings"]``)."""

    default_code = ROUTE_MATRIX_INVALID


class AccessDeniedError(PolicyDeniedError):
    """Access refused: reservation not active, quarantined, MFA missing, unknown grant."""

    default_code = "access_denied"


class GrantNotActiveError(ConflictError):
    """The grant is expired or revoked; it cannot be rendered or used."""

    default_code = GRANT_NOT_ACTIVE


class CredentialRevocationFailed(AccessError):
    """The grant is revoked (no access) but the key provider failed to revoke credentials;
    retry ``revoke_grant`` for the same grant."""

    default_code = CREDENTIAL_REVOCATION_FAILED


class GatewayPeerFailed(CredentialRevocationFailed):
    """The gateway could not hold, or could not drop, the peer of a grant (``details["cause"]``
    is a stable code, never a message from the gateway). Subclasses
    :class:`CredentialRevocationFailed` so bulk revocation paths attempt every remaining grant
    before reporting failures. On issue nothing was stored; on revoke the grant is revoked, its
    credentials are untouched and the call can be repeated."""

    default_code = GATEWAY_PEER_FAILED


class TeardownIncompleteError(AccessError):
    """A site-to-site teardown did not complete: a path may remain. The record names the
    residual paths; retry the teardown. Raised by the reservation revoker so the lifecycle
    does not release addresses behind a live path (safety invariant 7)."""

    default_code = TEARDOWN_INCOMPLETE


class AccessInvariantError(InvariantViolationError):
    """A key provider or backend broke the access contract (e.g. shared key references)."""

    default_code = "access_invariant_violation"


class VpnSessionNotFound(NotFoundError):
    """No such VPN session for the caller's tenant (the same answer for a session that does
    not exist and one of another tenant)."""

    default_code = "vpn_session_not_found"


class VpnPermissionError(PolicyDeniedError):
    """The caller lacks ``vpn.session.view`` or ``vpn.session.revoke``. Shaped like a policy
    refusal (``policy_denied`` with ``details.rule_ids`` naming the permission)."""

    default_code = "policy_denied"


class SessionRevocationFailed(CredentialRevocationFailed):
    """The gateway could not be told to drop the peer, so the session was not revoked;
    nothing was changed and the call can be repeated."""

    default_code = "vpn_session_revocation_failed"
