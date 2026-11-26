"""Errors raised by the run controller (stable ``code`` values, plan §9, CLAUDE.md errors)."""

from __future__ import annotations

from cyberrange.domain import ConflictError, CyberRangeError, PolicyDeniedError


class RunError(CyberRangeError):
    """Base class for run-controller errors."""

    default_code = "run_error"


class RunNotFoundError(RunError):
    default_code = "run_not_found"


class RunStateError(RunError):
    """The operation is not legal in the run's current lifecycle state."""

    default_code = "run_state_invalid"


class RunNotApprovedError(PolicyDeniedError):
    """A run cannot start: required approvals bound to the manifest hash are missing."""

    default_code = "run_not_approved"


class ManifestIntegrityError(PolicyDeniedError):
    """The run manifest's signature is missing or does not verify (it changed, or was
    signed by another key). A run never starts from such a manifest."""

    default_code = "manifest_integrity_failed"


class RunRequestConflictError(ConflictError):
    """An idempotency key was reused with a different request."""

    default_code = "run_request_conflict"


class RunPreconditionError(RunError):
    """A pinned input does not match what is deployed (topology, test case, adapters,
    checkpoint, snapshot). Nothing is substituted; the run does not start."""

    default_code = "run_precondition_failed"


class RunIdentityRevokedError(RunError):
    """The run's runner identity was revoked; no further stimulus may be issued."""

    default_code = "run_identity_revoked"


class AdapterCallError(RunError):
    """A stimulus adapter call the run depends on did not succeed. The adapter's own error
    code is carried in ``details["adapter_code"]``."""

    default_code = "adapter_call_failed"
