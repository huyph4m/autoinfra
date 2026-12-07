"""Models of the platform settings catalog, store and status views (task T70; amendment A4)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from cyberrange.domain import (
    DomainModel,
    JsonData,
    SettingApply,
    SettingChangeId,
    UtcDatetime,
)


class SettingSource(StrEnum):
    """Where an effective setting value came from (decision D19)."""

    DEFAULT = "default"
    ENVIRONMENT = "environment"
    SETTINGS = "settings"


class SettingValueType(StrEnum):
    """Typed UI/API representation of a catalog setting (amendment A4.1, A4.2)."""

    BOOLEAN = "boolean"
    INTEGER = "integer"
    NUMBER = "number"
    CHOICE = "choice"
    STRING = "string"
    PATH = "path"
    SECRET_REF = "secret_ref"
    CIDR = "cidr"
    ENDPOINT = "endpoint"
    LIST = "list"
    OBJECT = "object"
    TENANT_QUOTAS = "tenant_quotas"
    STATUS = "status"


class SettingBounds(DomainModel):
    """Allowed values and numeric/choice bounds of a setting."""

    minimum: int | float | None = None
    exclusive_minimum: int | float | None = None
    maximum: int | float | None = None
    choices: tuple[str, ...] = ()
    unit: str | None = None
    pattern: str | None = None
    properties: JsonData = None
    summary: str = ""


class CatalogEntry(DomainModel):
    """One configuration item of the platform settings catalog (amendment A4.2)."""

    key: str
    settings_field: str | None
    """Attribute name on ``cyberrange.api.settings.Settings``, or ``None`` for the read-only
    ``secret_values`` status entry (A4.2 Table 1)."""
    sub_fields: tuple[str, ...] = ()
    """Sub-attributes owned on a composite field (the five ``identity_config.*`` groups)."""
    section: str
    page: str
    page_id: str
    label: str
    description: str
    value_type: SettingValueType
    bounds: SettingBounds
    default: JsonData
    source_variables: tuple[str, ...] = ()
    """Environment variable(s) supplying this item; empty for launcher-only items."""
    apply: SettingApply
    editable: bool
    sensitive: bool = False
    """True when the item carries or summarizes ``secret://`` references."""
    warning: str | None = None
    read_only_reason: str | None = None


class StoredSetting(DomainModel):
    """One persisted setting override in ``SettingsStore``."""

    key: str
    value: JsonData
    revision: int = Field(ge=1)
    change_id: SettingChangeId
    updated_at: UtcDatetime
    updated_by: str


class SettingValueState(DomainModel):
    """Resolved runtime state of one catalog entry."""

    entry: CatalogEntry
    effective_value: JsonData
    stored_value: JsonData = None
    has_stored_value: bool = False
    pending_value: JsonData = None
    pending_restart: bool = False
    source: SettingSource
    revision: int = Field(default=0, ge=0)
    change_id: SettingChangeId | None = None
    updated_at: UtcDatetime | None = None
    updated_by: str | None = None
    secret_resolved: bool | None = None


class PendingRestartItem(DomainModel):
    """A stored setting change waiting for the next server restart."""

    key: str
    label: str
    page: str
    page_id: str
    apply: SettingApply
    effective_value: JsonData
    pending_value: JsonData
    revision: int = Field(ge=0)
    change_id: SettingChangeId | None = None
    updated_at: UtcDatetime | None = None
    updated_by: str | None = None


class OverriddenEnvVar(DomainModel):
    """An environment variable overridden by a stored setting at start-up (decision D19)."""

    key: str
    variable: str
    environment_value: JsonData
    effective_value: JsonData


class BootstrapAssignmentStatus(DomainModel):
    """Read-only summary of one configured bootstrap role assignment."""

    user: str
    role: str
    tenant: str


class BootstrapStatus(DomainModel):
    """Read-only status of the bootstrap platform administrator (never a password)."""

    configured: bool
    login: str | None = None
    display_name: str | None = None
    tenant: str | None = None
    password_ref: str | None = None
    password_variable: str | None = None
    password_ref_resolved: bool | None = None
    platform_admin_exists: bool = False
    assignments: tuple[BootstrapAssignmentStatus, ...] = ()


class SecretReferenceUsage(DomainModel):
    """One place where a ``secret://`` reference is used."""

    kind: str
    id: str
    name: str
    tenant: str | None = None


class SecretVersionStatus(DomainModel):
    """Resolution status of one version of a ``secret://`` reference (never a value)."""

    version: int = Field(ge=1)
    username_variable: str
    password_variable: str
    file_dir_variable: str = "CR_SECRET_DIR"
    resolved: bool
    resolved_from: str | None = None


class SecretReferenceStatus(DomainModel):
    """Resolution status and variable names for one ``secret://`` reference in use."""

    ref: str
    used_by: tuple[SecretReferenceUsage, ...]
    versions: tuple[SecretVersionStatus, ...]
    resolved: bool


class SetupChecklistStatus(DomainModel):
    """Read-only setup checklist flags of amendment A4.1."""

    platform_admin_exists: bool
    durable_storage: bool
    tenant_quota_configured: bool
    health_scheduler_enabled: bool
    instance_sweeper_enabled: bool
    all_secrets_resolved: bool


class PlatformSettingsStatus(DomainModel):
    """Environment, restart, bootstrap and secret-reference status (GET /settings/status)."""

    storage: str
    storage_persistent: bool
    storage_warning: str | None = None
    pending_restarts: tuple[PendingRestartItem, ...]
    overridden_env_vars: tuple[OverriddenEnvVar, ...]
    redundant_stored_settings: tuple[str, ...]
    bootstrap: BootstrapStatus
    secret_references: tuple[SecretReferenceStatus, ...]
    setup_checklist: SetupChecklistStatus
    encrypted_secret_store_available: bool = False
