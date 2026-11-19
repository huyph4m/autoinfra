"""Errors raised by the workflow engine and range lifecycle (task T13).

Every error is a :class:`~cyberrange.domain.CyberRangeError` subclass carrying a stable
machine-readable ``code`` (``CLAUDE.md`` "Errors"). Operational problems inside an adapter
never raise - they come back as receipts - so these errors signal control-plane problems:
a bad request, a missing/unknown entity, or a workflow that could not reach a safe state.
"""

from __future__ import annotations

from cyberrange.domain import CyberRangeError


class WorkflowError(CyberRangeError):
    """Base for workflow-engine and range-lifecycle errors."""

    default_code = "workflow_error"


class WorkflowNotFoundError(WorkflowError):
    """No workflow (or range) with the given ID."""

    default_code = "workflow_not_found"


class WorkflowStateError(WorkflowError):
    """An operation was asked of a workflow or range in a state that does not allow it."""

    default_code = "workflow_state_error"
