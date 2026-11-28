"""Error hierarchy shared by every package.

Every error raised by platform code is a :class:`CyberRangeError` carrying a stable,
machine-readable ``code`` (used by the API to build problem responses), a human message,
and JSON-friendly ``details``. Subclasses fix a default code; callers may pass a more
specific one (e.g. ``ConflictError("...", code="lock_conflict")``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, ClassVar

_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class CyberRangeError(Exception):
    """Base class for all platform errors."""

    default_code: ClassVar[str] = "cyberrange_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        resolved = code if code is not None else type(self).default_code
        if not _CODE_RE.match(resolved):
            raise ValueError(f"error code must be snake_case, got {resolved!r}")
        super().__init__(message)
        self.code: str = resolved
        self.message: str = message
        self.details: dict[str, Any] = dict(details) if details else {}

    def to_dict(self) -> dict[str, Any]:
        """A JSON-friendly representation (code, message, details)."""
        return {"code": self.code, "message": self.message, "details": dict(self.details)}

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


class DomainValidationError(CyberRangeError):
    """Input failed validation (schema, structure, or content rules).

    Named ``DomainValidationError`` rather than ``ValidationError`` so it never shadows
    ``pydantic.ValidationError`` in modules that use both.
    """

    default_code = "validation_error"


class NotFoundError(CyberRangeError):
    """A referenced entity does not exist (or is not visible to the caller)."""

    default_code = "not_found"


class ConflictError(CyberRangeError):
    """The request conflicts with existing state (locks, duplicates, versions)."""

    default_code = "conflict"


class IdempotencyConflictError(ConflictError):
    """An idempotency key was reused with a different request payload."""

    default_code = "idempotency_conflict"


class PocSessionRequiredError(ConflictError):
    """The reservation is bound to a POC charter, and this call did not come through the POC
    services (task T29/T32). The charter, safety and design-gate checks live there, so every
    direct caller (run controller, lifecycle, plain routes) refuses with this one error.
    Fail closed: nothing is created."""

    default_code = "poc_session_required"


class PolicyDeniedError(CyberRangeError):
    """Policy denied the action. Never carries an override path."""

    default_code = "policy_denied"


class UnauthenticatedError(CyberRangeError):
    """No valid identity was presented."""

    default_code = "unauthenticated"


class InvalidTransitionError(CyberRangeError):
    """A lifecycle state machine was asked to make an illegal transition."""

    default_code = "invalid_transition"


class InvariantViolationError(CyberRangeError):
    """An internal invariant was broken (a bug or tampering, never user error)."""

    default_code = "invariant_violation"


class ImmutableError(InvariantViolationError, TypeError):
    """Attempt to mutate an immutable value. Also a ``TypeError`` like builtin frozen types."""

    default_code = "immutable"
