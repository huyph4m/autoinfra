"""Errors of the platform settings package (task T70; amendment A4.2)."""

from __future__ import annotations

from typing import Any

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
)


class SettingsPermissionError(PolicyDeniedError):
    """Caller lacks ``settings.view`` or ``settings.manage`` (HTTP 403)."""

    default_code = "policy_denied"


class SettingNotFoundError(NotFoundError):
    """Unknown setting key (HTTP 404)."""

    default_code = "setting_not_found"


class SettingNotEditableError(DomainValidationError):
    """Deployment-only or read-only setting cannot be modified via API/UI (HTTP 422)."""

    default_code = "setting_not_editable"


class SettingRevisionConflictError(ConflictError):
    """Compare-and-set revision did not match the current revision (HTTP 409)."""

    default_code = "revision_conflict"


class StoredSettingInvalidError(DomainValidationError):
    """A stored setting failed start-up validation; names the key, never the value."""

    default_code = "stored_setting_invalid"

    def __init__(self, key: str, *, reason_code: str = "invalid_setting_value") -> None:
        details: dict[str, Any] = {"key": key, "reason_code": reason_code}
        super().__init__(
            f"stored setting {key!r} is invalid ({reason_code}); "
            f"run 'cyberrange settings unset {key}' to recover",
            code=self.default_code,
            details=details,
        )
