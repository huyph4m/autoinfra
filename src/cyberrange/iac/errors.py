"""Errors of the IaC runner. All carry a stable ``code`` and never a credential, engine
state or raw engine output (invariants 12 and 13)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from cyberrange.domain import CyberRangeError

if TYPE_CHECKING:
    from cyberrange.iac.engine import EngineOutcome


class IacError(CyberRangeError):
    default_code = "iac_error"


class DefinitionRefusedError(IacError):
    """The definition may not run: unknown, unapproved, deprecated, changed, or not what the
    plan pinned. Raised before any side effect (invariant 11)."""

    default_code = "definition_refused"


class EngineUnavailableError(IacError):
    """No engine of that name is configured. Nothing is substituted (invariant 2)."""

    default_code = "engine_unavailable"


class LiveEngineDisabledError(IacError):
    """A live engine was asked for without the explicit opt-in and configuration."""

    default_code = "live_engine_disabled"


class IacConnectionError(IacError):
    """The connection is missing, of the wrong type, or not allowed for a live run."""

    default_code = "iac_connection_refused"


class IacCapacityError(IacError):
    """The concurrency cap is reached; retry later. Nothing was started."""

    default_code = "iac_capacity"


class StateIntegrityError(IacError):
    """Recorded engine state is unreadable or does not belong to the requested owner."""

    default_code = "iac_state_integrity"


class EngineFailure(IacError):
    """An engine run failed. ``partial`` is what the engine says exists afterwards (its
    state), so the runner can keep the state and report truthfully."""

    default_code = "engine_failed"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        partial: EngineOutcome | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message, code=code, details=details)
        self.partial = partial
        self.retryable = retryable


class EngineTimeout(EngineFailure):
    default_code = "engine_timeout"


class EngineCancelled(EngineFailure):
    default_code = "engine_cancelled"
