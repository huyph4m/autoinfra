"""Stable error codes of the instance service (task T53).

Every error is a ``CyberRangeError`` with a machine-readable ``code``. Messages never carry
variable values, secrets or other tenants' identifiers, and an instance the caller may not
see is always :class:`InstanceNotFoundError` with no details (invariant 16).
"""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
)


class InstanceNotFoundError(NotFoundError):
    """Missing or another tenant's: one indistinguishable answer."""

    default_code = "instance_not_found"


class InstanceStateError(ConflictError):
    """The operation is not allowed in the instance's current state."""

    default_code = "instance_state"


class InstanceBusyError(ConflictError):
    """An operation or a run is active on the instance; wait for it (evidence is kept)."""

    default_code = "instance_busy"


class LaunchRefusedError(PolicyDeniedError):
    """A launch was refused by the policy; ``details`` carry the rule IDs and reasons."""

    default_code = "launch_refused"


class PreflightFailedError(ConflictError):
    """An integration the launch depends on could not be shown to be available. Fail closed:
    an unreadable health record is a refusal, never an allow."""

    default_code = "preflight_failed"


class ConfirmationRequiredError(DomainValidationError):
    """A destructive operator action needs the explicit confirmation text."""

    default_code = "confirmation_required"


class LaunchVariablesError(DomainValidationError):
    """Launch variables that the scenario does not declare, or of the wrong kind."""

    default_code = "launch_variables_invalid"
