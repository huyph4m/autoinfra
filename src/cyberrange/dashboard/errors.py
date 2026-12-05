"""Dashboard errors (task T59): subclasses of ``CyberRangeError`` with stable codes."""

from __future__ import annotations

from cyberrange.domain import CyberRangeError, PolicyDeniedError


class DashboardError(CyberRangeError):
    """Base error of the dashboard package."""

    default_code = "dashboard_error"


class DashboardPermissionError(PolicyDeniedError):
    """Caller lacks the ``dashboard.view`` permission."""

    default_code = "policy_denied"


class DashboardScopeError(PolicyDeniedError):
    """A non-platform-administrator requested another tenant's dashboard."""

    default_code = "tenant_scope_violation"
