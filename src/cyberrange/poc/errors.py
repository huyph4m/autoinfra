"""Errors raised by the POC package (stable ``code`` values; CLAUDE.md "Errors")."""

from __future__ import annotations

from cyberrange.domain import ConflictError, CyberRangeError, NotFoundError, PolicyDeniedError


class PocError(CyberRangeError):
    """Base class for POC errors."""

    default_code = "poc_error"


class PocGuardUnavailableError(CyberRangeError):
    """The POC guard could not tell whether a reservation is charter-bound (its stores could
    not be read). Every caller is refused (fail closed); it is never read as "not bound". The
    underlying error is chained but not echoed."""

    default_code = "poc_guard_unavailable"


class CharterNotFoundError(NotFoundError):
    """No charter with that ID is visible to the caller (never reveals other tenants')."""

    default_code = "charter_not_found"


class CharterNotApprovedError(PolicyDeniedError):
    """The charter is not approved for its *current* content hash (unsubmitted, pending,
    rejected, revoked, expired, or changed after approval). Nothing proceeds."""

    default_code = "charter_not_approved"


class CharterConflictError(ConflictError):
    """An idempotency key or reservation binding conflicts with existing state."""

    default_code = "charter_conflict"


class AttestationDeniedError(PolicyDeniedError):
    """The actor may not attest, revoke or change POC session state (invariant 1: the
    party under test never vouches for its own gates)."""

    default_code = "attestation_not_permitted"


class PocGateError(PolicyDeniedError):
    """A blueprint special gate, baseline, or enforcement gate is not satisfied."""

    default_code = "poc_gate_failed"


class OutsideCharterError(PolicyDeniedError):
    """A request names something the approved charter does not permit (test case, target,
    control class, safety class, topology, reservation, stop authority)."""

    default_code = "outside_charter"


class PinMismatchError(PocError):
    """Bake-off inputs are not identical in every pinned field."""

    default_code = "bakeoff_pin_mismatch"


class EvidenceNotValidError(PocError):
    """A bake-off comparison was asked to use evidence that is not ``valid``."""

    default_code = "bakeoff_evidence_not_valid"


class VendorAccessDeniedError(PolicyDeniedError):
    """A vendor management access request or use was denied."""

    default_code = "vendor_access_denied"


class CloseoutIncompleteError(PocError):
    """A closeout step was attempted out of order or without its prerequisite."""

    default_code = "closeout_incomplete"


class BakeOffRefusedError(PocError):
    """A bake-off cannot be prepared or compared (unresolvable candidate, shared range,
    mismatched candidate set). ``details`` carry every reason."""

    default_code = "bakeoff_refused"
