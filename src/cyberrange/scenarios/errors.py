"""Stable error codes of the scenario service (task T47).

Every error is a ``CyberRangeError`` with a machine-readable ``code``. Messages never carry
parameter or secret values, and an object the caller may not see is always
:class:`ScenarioNotFoundError` with no details (invariant 16).
"""

from __future__ import annotations

from cyberrange.domain import ConflictError, DomainValidationError, NotFoundError


class ScenarioNotFoundError(NotFoundError):
    """Missing, another tenant's, or not shared with the caller: one indistinguishable answer."""

    default_code = "scenario_not_found"


class ScenarioVersionConflictError(ConflictError):
    """The caller saved against a stale version; ``details.current_version`` names the live one."""

    default_code = "version_conflict"


class ScenarioStateError(ConflictError):
    """The operation is not allowed in the scenario's current status."""

    default_code = "scenario_state"


class ScenarioInUseError(ConflictError):
    """Delete refused: an instance of the scenario is not archived (criterion 5)."""

    default_code = "scenario_in_use"


class ScenarioInvalidError(DomainValidationError):
    """The scenario has error diagnostics and cannot be submitted or approved."""

    default_code = "scenario_has_errors"


class ScenarioTooLargeError(DomainValidationError):
    """A document exceeds a size or count limit (checked before it is parsed or stored)."""

    default_code = "scenario_too_large"


class ValidationBudgetError(DomainValidationError):
    """The scenario would cost more to validate than the per-scenario budget allows."""

    default_code = "validation_budget_exceeded"
