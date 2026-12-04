"""Errors of the connection service (task T46). Messages and details never carry a secret
value: they name the *reference* (``secret://...``), the connection ID or a stable code."""

from __future__ import annotations

from cyberrange.domain import ConflictError, DomainValidationError, PolicyDeniedError


class SecretUnresolvedError(DomainValidationError):
    """A ``secret://`` reference could not be resolved (missing, empty or unreadable)."""

    default_code = "secret_unresolved"


class ConnectionInUseError(ConflictError):
    """The connection is referenced; ``details["used_by"]`` lists what refers to it."""

    default_code = "connection_in_use"


class ConnectionDisabledError(ConflictError):
    """A disabled connection cannot serve a new launch (existing instances can still be torn
    down)."""

    default_code = "connection_disabled"


class ConnectionPermissionError(PolicyDeniedError):
    """The caller lacks ``connection.use`` / ``connection.manage`` for the request. Shaped like
    a policy refusal (``policy_denied``, ``details.rule_ids`` naming the permission)."""

    default_code = "policy_denied"
