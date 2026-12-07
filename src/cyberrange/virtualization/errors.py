"""Errors of the virtualization monitoring package (task T75; amendment A4.3, A4.4).

Every error subclasses :class:`~cyberrange.domain.CyberRangeError` with a stable
machine-readable ``code``. Per decision D21, a monitored vCenter is always called a
virtualization platform, never a "tenant".
"""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
)


class VirtualizationError(CyberRangeError):
    """Base error of the virtualization package."""

    default_code = "virtualization_error"


class VirtualizationPermissionError(PolicyDeniedError):
    """Caller lacks ``virtualization.view`` or ``virtualization.manage`` (HTTP 403)."""

    default_code = "policy_denied"


class VirtualizationScopeError(PolicyDeniedError):
    """A non-platform-administrator requested another tenant's virtualization view (HTTP 403)."""

    default_code = "tenant_scope_violation"


class PlatformNotFoundError(NotFoundError):
    """Virtualization platform does not exist or is invisible to the caller (HTTP 404)."""

    default_code = "virtualization_platform_not_found"


class PlatformRevisionConflictError(ConflictError):
    """Optimistic concurrency revision did not match the stored platform revision (HTTP 409)."""

    default_code = "revision_conflict"


class PlatformProbeFailedError(ConflictError):
    """Enabling a virtualization platform requires a passing connection probe (HTTP 409)."""

    default_code = "platform_probe_failed"


class RealVCenterOptInRequiredError(ConflictError):
    """A real vCenter requires explicit platform-admin opt-in before probe/poll (HTTP 409)."""

    default_code = "real_vcenter_not_opted_in"


class PlatformDisabledError(ConflictError):
    """A disabled virtualization platform cannot be polled until enabled (HTTP 409)."""

    default_code = "platform_disabled"


class PollInProgressError(ConflictError):
    """A poll of the virtualization platform is already running concurrently (HTTP 409)."""

    default_code = "poll_in_progress"


class InventoryPlatformUndeletableError(ConflictError):
    """An inventory-site virtualization platform comes from the site inventory (HTTP 409)."""

    default_code = "inventory_platform_undeletable"


class UnsupportedPlatformKindError(DomainValidationError):
    """Requested platform kind is not offered by the setup API (HTTP 422)."""

    default_code = "unsupported_platform_kind"
