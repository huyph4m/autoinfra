"""Platform settings service, D19 start-up resolution and status queries (task T70).

Precedence (decision D19)
    1. Default (declared on ``Settings`` and in ``SETTINGS_CATALOG``)
    2. Environment variable or launcher argument
    3. Value stored in ``SettingsStore`` (non-deployment editable settings only)

Validation
    Every candidate write builds and validates the complete ``Settings`` object (plus inventory
    file containment under ``<data_dir>/inventory/`` and inventory parsing). Invalid values are
    refused with a stable ``CyberRangeError`` code and nothing is stored. If a stored record no
    longer validates at start-up, composition fails closed with ``stored_setting_invalid``
    naming the key and **never** the value; ``cyberrange settings unset <key>`` recovers.
"""

from __future__ import annotations

import logging
import math
import os
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from pydantic import ValidationError

from cyberrange.connections.errors import SecretUnresolvedError
from cyberrange.connections.secrets import EnvSecretStore, FileSecretStore, secret_variable
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    DomainValidationError,
    FrozenDict,
    IdFactory,
    IdPrefix,
    JsonData,
    PlatformRole,
    Principal,
    QuotaRequest,
    SecretRef,
    SettingApply,
    canonical_hash,
    find_forbidden_content,
    freeze,
    looks_like_secret_value,
    validation_error_from_pydantic,
)
from cyberrange.platform_settings.catalog import (
    CATALOG_ENTRIES,
    SETTINGS_CATALOG,
    extract_entry_value,
)
from cyberrange.platform_settings.errors import (
    SettingNotEditableError,
    SettingNotFoundError,
    SettingsPermissionError,
    StoredSettingInvalidError,
)
from cyberrange.platform_settings.live import (
    LiveSettingsProvider,
    SettingChangeCallback,
    SettingChangeEvent,
    SettingsChangeNotifier,
)
from cyberrange.platform_settings.models import (
    BootstrapAssignmentStatus,
    BootstrapStatus,
    CatalogEntry,
    OverriddenEnvVar,
    PendingRestartItem,
    PlatformSettingsStatus,
    SecretReferenceStatus,
    SecretReferenceUsage,
    SecretVersionStatus,
    SettingSource,
    SettingValueState,
    SettingValueType,
    SetupChecklistStatus,
    StoredSetting,
)
from cyberrange.platform_settings.store import SettingsStore
from cyberrange.policy import NoCustomRoles, RoleResolver, role_permissions
from cyberrange.policy.catalog import SETTINGS_MANAGE, SETTINGS_VIEW, range_role_permissions
from cyberrange.providers.esxi.credentials import env_var_names

if TYPE_CHECKING:
    from cyberrange.api.settings import Settings

SECRET_DIR_VARIABLE = "CR_SECRET_DIR"


@runtime_checkable
class SettingsPermissions(Protocol):
    def holds(self, principal: Principal, permission: str) -> bool: ...


class CatalogSettingsPermissions:
    """Checks ``settings.view`` and ``settings.manage`` through the permission catalog."""

    def __init__(self, resolver: RoleResolver | None = None) -> None:
        self._resolver: RoleResolver = resolver or NoCustomRoles()

    def holds(self, principal: Principal, permission: str) -> bool:
        if permission in range_role_permissions(principal.roles):
            return True
        held = role_permissions(principal.roles, tenant=principal.tenant, resolver=self._resolver)
        return any(permission in perms for perms in held.values())


@dataclass(frozen=True)
class SettingsResolution:
    """Start-up resolution result under decision D19."""

    base_settings: Settings
    effective_settings: Settings
    initial_sources: Mapping[str, SettingSource]
    startup_stored: Mapping[str, StoredSetting]
    overridden_env_vars: tuple[OverriddenEnvVar, ...]


def _settings_cls() -> type[Settings]:
    from cyberrange.api.settings import Settings

    return Settings


def _validate_inventory_file_for_settings(
    raw_value: Any,
    *,
    data_dir: Path | None,
    candidate_settings: Settings | None = None,
) -> str | None:
    """Enforce that an ``inventory_file`` stored in Settings lies inside ``<data_dir>/inventory/``
    and parses cleanly (invariant 14, amendment A4.2)."""
    if raw_value is None:
        return None
    if not isinstance(raw_value, str) or not raw_value.strip() or "\x00" in raw_value:
        raise DomainValidationError(
            "inventory_file must be a path inside inventory/ under data_dir, or null",
            code="invalid_inventory_path",
        )
    if data_dir is None:
        raise DomainValidationError(
            "inventory_file cannot be set in Settings without a configured data_dir",
            code="inventory_path_outside_data_dir",
        )
    inventory_root = (Path(data_dir) / "inventory").resolve()
    candidate = Path(raw_value)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    elif candidate.parts and candidate.parts[0] == "inventory":
        resolved = (Path(data_dir) / candidate).resolve()
    else:
        resolved = (inventory_root / candidate).resolve()

    if not resolved.is_relative_to(inventory_root) or resolved == inventory_root:
        raise DomainValidationError(
            "inventory_file set through Settings must lie inside inventory/ under data_dir",
            code="inventory_path_outside_data_dir",
        )
    if not resolved.is_file():
        raise DomainValidationError(
            "inventory_file does not exist inside inventory/ under data_dir",
            code="inventory_file_not_found",
        )
    from cyberrange.api.sites import load_inventory_checked, validate_site_settings

    try:
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise DomainValidationError(
            "inventory_file could not be read as UTF-8 YAML",
            code="invalid_inventory",
        ) from None
    inv = load_inventory_checked(text)
    if candidate_settings is not None:
        validate_site_settings(inv, candidate_settings)
    return str(resolved)


def _check_strict_json_shape(entry: CatalogEntry, value: Any) -> Any:
    """Strict type check before Pydantic validation so JSON writes never silently coerce."""
    vt = entry.value_type
    if vt is SettingValueType.BOOLEAN:
        if not isinstance(value, bool):
            raise DomainValidationError(
                f"setting {entry.key!r} requires a boolean value",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        return value
    if vt is SettingValueType.INTEGER:
        if not isinstance(value, int) or isinstance(value, bool):
            raise DomainValidationError(
                f"setting {entry.key!r} requires an integer value",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        return value
    if vt is SettingValueType.NUMBER:
        if (
            not isinstance(value, int | float)
            or isinstance(value, bool)
            or not math.isfinite(float(value))
        ):
            raise DomainValidationError(
                f"setting {entry.key!r} requires a finite numeric value",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        return float(value)
    if vt in (
        SettingValueType.CHOICE,
        SettingValueType.STRING,
        SettingValueType.CIDR,
        SettingValueType.ENDPOINT,
        SettingValueType.SECRET_REF,
    ):
        if not isinstance(value, str):
            raise DomainValidationError(
                f"setting {entry.key!r} requires a string value",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        if vt is SettingValueType.SECRET_REF:
            try:
                SecretRef.parse({"ref": value})
            except DomainValidationError:
                raise DomainValidationError(
                    f"setting {entry.key!r} must be a secret:// reference",
                    code="invalid_secret_ref",
                    details={"key": entry.key},
                ) from None
            return value
        if entry.key != "access_gateway_public_key":
            forbidden = find_forbidden_content({"v": value})
            if forbidden:
                raise DomainValidationError(
                    f"setting {entry.key!r} contains forbidden secret or command content",
                    code=forbidden[0][0],
                    details={"key": entry.key},
                )
        return value
    if vt is SettingValueType.PATH:
        if value is not None and not isinstance(value, str):
            raise DomainValidationError(
                f"setting {entry.key!r} requires a path string or null",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        return value
    if vt is SettingValueType.OBJECT:
        if not isinstance(value, Mapping):
            raise DomainValidationError(
                f"setting {entry.key!r} requires an object value",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        expected_props = (
            set(entry.bounds.properties.keys())
            if isinstance(entry.bounds.properties, Mapping)
            else set()
        )
        given_keys = set(value.keys())
        if not all(isinstance(k, str) for k in given_keys):
            raise DomainValidationError(
                f"setting {entry.key!r} keys must be strings",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        if expected_props and (given_keys - expected_props or not given_keys):
            raise DomainValidationError(
                f"setting {entry.key!r} contains unknown or empty properties",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        for sub_val in value.values():
            if not isinstance(sub_val, int) or isinstance(sub_val, bool):
                raise DomainValidationError(
                    f"setting {entry.key!r} properties must be integers",
                    code="invalid_setting_value",
                    details={"key": entry.key},
                )
        return dict(value)
    if vt is SettingValueType.TENANT_QUOTAS:
        if not isinstance(value, Mapping):
            raise DomainValidationError(
                "tenant_quotas requires a mapping of tenant -> quota limits",
                code="invalid_setting_value",
                details={"key": entry.key},
            )
        out: dict[str, dict[str, int]] = {}
        for tenant, limits in value.items():
            if not isinstance(tenant, str) or not tenant or tenant.strip() != tenant:
                raise DomainValidationError(
                    "tenant name in tenant_quotas must be a non-empty string",
                    code="invalid_settings",
                    details={"key": entry.key},
                )
            if not isinstance(limits, Mapping):
                raise DomainValidationError(
                    "each tenant entry in tenant_quotas must be a mapping",
                    code="invalid_setting_value",
                    details={"key": entry.key},
                )
            for dim_val in limits.values():
                if not isinstance(dim_val, int) or isinstance(dim_val, bool):
                    raise DomainValidationError(
                        "quota dimensions must be integers",
                        code="invalid_setting_value",
                        details={"key": entry.key},
                    )
            forbidden = find_forbidden_content({tenant: dict(limits)})
            if forbidden:
                raise DomainValidationError(
                    "tenant_quotas contains forbidden key or value",
                    code=forbidden[0][0],
                    details={"key": entry.key},
                )
            out[tenant] = {str(k): int(v) for k, v in limits.items()}
        return out
    raise DomainValidationError(
        f"setting {entry.key!r} cannot be parsed",
        code="invalid_setting_value",
        details={"key": entry.key},
    )


def _settings_to_raw_dict(settings: Settings) -> dict[str, Any]:
    """Dump ``Settings`` fields into a mutable dict ready for ``Settings.model_validate``."""
    data: dict[str, Any] = {}
    for field_name in settings.__class__.model_fields:
        val = getattr(settings, field_name)
        if field_name == "identity_config":
            data[field_name] = val.to_data()
        elif field_name == "esxi_sites":
            data[field_name] = {k: v.model_dump() for k, v in val.items()}
        elif field_name == "bootstrap_admin":
            data[field_name] = None if val is None else val.model_dump()
        elif field_name == "bootstrap_assignments":
            data[field_name] = [a.model_dump() for a in val]
        elif field_name == "virtualization_issue_thresholds":
            data[field_name] = val.model_dump()
        elif field_name == "tenant_quotas":
            data[field_name] = {t: dict(q) for t, q in val.items()}
        else:
            data[field_name] = val
    return data


def _apply_overlay_item(
    raw_settings: dict[str, Any],
    entry: CatalogEntry,
    checked_value: Any,
) -> None:
    """Apply one validated catalog item into a ``Settings`` dict in place."""
    assert entry.settings_field is not None
    if entry.settings_field == "identity_config":
        ic = dict(raw_settings["identity_config"])
        if entry.sub_fields == ("password_policy",):
            merged = dict(ic.get("password_policy", {}))
            merged.update(checked_value)
            ic["password_policy"] = merged
        elif entry.sub_fields == ("scrypt",):
            merged = dict(ic.get("scrypt", {}))
            merged.update(checked_value)
            ic["scrypt"] = merged
        else:
            for sub_key, sub_val in checked_value.items():
                ic[sub_key] = sub_val
        raw_settings["identity_config"] = ic
        return
    if entry.settings_field == "virtualization_issue_thresholds":
        merged_t = dict(raw_settings.get("virtualization_issue_thresholds", {}))
        merged_t.update(checked_value)
        raw_settings["virtualization_issue_thresholds"] = merged_t
        return
    if entry.settings_field == "inventory_file":
        raw_settings["inventory_file"] = Path(checked_value) if checked_value is not None else None
        return
    raw_settings[entry.settings_field] = checked_value


def _build_validated_settings(raw_settings: dict[str, Any], *, key: str) -> Settings:
    cls = _settings_cls()
    try:
        return cls.model_validate(raw_settings)
    except DomainValidationError:
        raise
    except ValidationError as exc:
        translated = validation_error_from_pydantic(exc, model="Settings")
        raise DomainValidationError(
            f"invalid value for setting {key!r}",
            code="invalid_setting_value",
            details={"key": key, **translated.details},
        ) from None


def validate_candidate_write(
    base_settings: Settings,
    existing_stored: Mapping[str, StoredSetting],
    entry: CatalogEntry,
    raw_value: Any,
    *,
    data_dir: Path | None,
) -> tuple[JsonData, Settings]:
    """Validate ``raw_value`` for ``entry`` by constructing the complete next-start ``Settings``.

    Returns ``(normalized_json_value, candidate_settings)`` or raises ``DomainValidationError``
    with a stable code."""
    checked = _check_strict_json_shape(entry, raw_value)
    if entry.key == "inventory_file":
        checked = _validate_inventory_file_for_settings(checked, data_dir=data_dir)

    raw_dict = _settings_to_raw_dict(base_settings)
    for k, record in sorted(existing_stored.items()):
        if k == entry.key:
            continue
        other_entry = SETTINGS_CATALOG.get(k)
        if other_entry is None or other_entry.settings_field is None:
            continue
        other_val = _check_strict_json_shape(other_entry, record.value)
        if other_entry.key == "inventory_file":
            other_val = _validate_inventory_file_for_settings(other_val, data_dir=data_dir)
        _apply_overlay_item(raw_dict, other_entry, other_val)

    _apply_overlay_item(raw_dict, entry, checked)
    built = _build_validated_settings(raw_dict, key=entry.key)
    if entry.key == "inventory_file" and checked is not None:
        _validate_inventory_file_for_settings(checked, data_dir=data_dir, candidate_settings=built)
    elif "inventory_file" in existing_stored and built.inventory_file is not None:
        _validate_inventory_file_for_settings(
            str(built.inventory_file), data_dir=data_dir, candidate_settings=built
        )
    elif built.inventory_file is not None:
        # Also verify against base inventory if esxi_sites or inventory_file is set on base
        from cyberrange.api.sites import load_inventory_checked, validate_site_settings

        inv_path = Path(built.inventory_file)
        if inv_path.is_file():
            inv = load_inventory_checked(inv_path.read_text(encoding="utf-8"))
            validate_site_settings(inv, built)

    normalized = extract_entry_value(built, entry)
    return normalized, built


def _non_stored_sources(
    base_settings: Settings, environ: Mapping[str, str] | None
) -> dict[str, SettingSource]:
    """Compute each catalog entry's source on ``base_settings`` (ignoring stored overrides)."""
    env = os.environ if environ is None else environ
    has_secret_env = bool(env.get(SECRET_DIR_VARIABLE)) or any(
        k.startswith("CR_SECRET_") and bool(v) for k, v in env.items()
    )
    sources: dict[str, SettingSource] = {}
    for entry in CATALOG_ENTRIES:
        if entry.settings_field is None:
            sources[entry.key] = (
                SettingSource.ENVIRONMENT if has_secret_env else SettingSource.DEFAULT
            )
        elif entry.settings_field in base_settings.env_variables_by_field:
            sources[entry.key] = SettingSource.ENVIRONMENT
        elif entry.settings_field == "identity_config":
            ic_set = (
                base_settings.identity_config.model_fields_set
                if "identity_config" in base_settings.model_fields_set
                else set()
            )
            sources[entry.key] = (
                SettingSource.ENVIRONMENT
                if bool(set(entry.sub_fields) & ic_set)
                else SettingSource.DEFAULT
            )
        elif entry.settings_field in base_settings.model_fields_set:
            sources[entry.key] = SettingSource.ENVIRONMENT
        else:
            sources[entry.key] = SettingSource.DEFAULT
    return sources


def resolve_effective_settings(
    base_settings: Settings,
    *,
    store: SettingsStore,
    data_dir: Path | None,
    environ: Mapping[str, str] | None = None,
) -> SettingsResolution:
    """Resolve effective settings at start-up under decision D19.

    Any invalid, unknown or deployment-class record in ``store`` stops start-up with
    :class:`StoredSettingInvalidError` naming the key and never the value.
    """
    stored_list = store.list_all()
    stored_by_key = {record.key: record for record in stored_list}
    raw_combined = _settings_to_raw_dict(base_settings)

    for record in stored_list:
        entry = SETTINGS_CATALOG.get(record.key)
        if entry is None:
            raise StoredSettingInvalidError(record.key, reason_code="unknown_setting")
        if (
            entry.apply is SettingApply.DEPLOYMENT
            or not entry.editable
            or entry.settings_field is None
        ):
            raise StoredSettingInvalidError(record.key, reason_code="setting_not_editable")
        try:
            checked = _check_strict_json_shape(entry, record.value)
            if entry.key == "inventory_file":
                checked = _validate_inventory_file_for_settings(checked, data_dir=data_dir)
            single_raw = _settings_to_raw_dict(base_settings)
            _apply_overlay_item(single_raw, entry, checked)
            single_built = _build_validated_settings(single_raw, key=entry.key)
            if entry.key == "inventory_file" and checked is not None:
                _validate_inventory_file_for_settings(
                    checked, data_dir=data_dir, candidate_settings=single_built
                )
        except CyberRangeError as exc:
            raise StoredSettingInvalidError(record.key, reason_code=exc.code) from None
        except Exception:
            raise StoredSettingInvalidError(
                record.key, reason_code="invalid_setting_value"
            ) from None
        _apply_overlay_item(raw_combined, entry, checked)

    if stored_list:
        last_key = stored_list[-1].key
        try:
            effective = _build_validated_settings(raw_combined, key=last_key)
            if "inventory_file" in stored_by_key and effective.inventory_file is not None:
                _validate_inventory_file_for_settings(
                    str(effective.inventory_file),
                    data_dir=data_dir,
                    candidate_settings=effective,
                )
        except CyberRangeError as exc:
            raise StoredSettingInvalidError(last_key, reason_code=exc.code) from None
        except Exception:
            raise StoredSettingInvalidError(last_key, reason_code="invalid_setting_value") from None
        effective = effective.with_env_provenance(base_settings.env_variables_by_field)
    else:
        effective = base_settings

    base_sources = _non_stored_sources(base_settings, environ)
    initial_sources: dict[str, SettingSource] = {
        entry.key: (
            SettingSource.SETTINGS if entry.key in stored_by_key else base_sources[entry.key]
        )
        for entry in CATALOG_ENTRIES
    }

    overridden: list[OverriddenEnvVar] = []
    for record in stored_list:
        entry = SETTINGS_CATALOG[record.key]
        if entry.settings_field is None:
            continue
        for var_name in base_settings.env_variables_by_field.get(entry.settings_field, ()):
            overridden.append(
                OverriddenEnvVar(
                    key=entry.key,
                    variable=var_name,
                    environment_value=extract_entry_value(base_settings, entry),
                    effective_value=extract_entry_value(effective, entry),
                )
            )

    return SettingsResolution(
        base_settings=base_settings,
        effective_settings=effective,
        initial_sources=initial_sources,
        startup_stored=stored_by_key,
        overridden_env_vars=tuple(overridden),
    )


def _audit_safe_value(entry: CatalogEntry, value: JsonData) -> JsonData:
    """Ensure public non-secret values (such as 44-char base64 WireGuard public keys) never trip
    the heuristic ``AuditDetails`` private-key shape detector while keeping exact visibility."""
    if (
        entry.key == "access_gateway_public_key"
        and isinstance(value, str)
        and looks_like_secret_value(value)
    ):
        return f"wg-public:{value}"
    return value


class PlatformSettingsService:
    """Catalog queries, validated updates/resets, audit emission and status reporting."""

    def __init__(
        self,
        *,
        resolution: SettingsResolution,
        store: SettingsStore,
        data_dir: Path | None,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: SettingsPermissions | None = None,
        environ: Mapping[str, str] | None = None,
        has_platform_admin: Callable[[], bool] | None = None,
        connections_provider: Callable[[], Iterable[Any]] | None = None,
        inventory_sites_provider: Callable[[], Iterable[Any]] | None = None,
    ) -> None:
        self.resolution = resolution
        self.store = store
        self.data_dir = data_dir
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.permissions: SettingsPermissions = permissions or CatalogSettingsPermissions()
        self._environ = environ
        self._has_platform_admin = has_platform_admin or (lambda: False)
        self._connections_provider = connections_provider or (lambda: ())
        self._inventory_sites_provider = inventory_sites_provider or (lambda: ())
        self._overrides_logged = False
        self._lock = threading.RLock()
        self._base_sources = _non_stored_sources(resolution.base_settings, environ)
        self._live_effective_settings: Settings = resolution.effective_settings
        self._live_sources: dict[str, SettingSource] = dict(resolution.initial_sources)
        self._parsed_tenant_quotas: FrozenDict[str, QuotaRequest] = self._parse_quotas(
            self._live_effective_settings
        )
        self.notifier = SettingsChangeNotifier()
        self.live = LiveSettingsProvider(self)

    @staticmethod
    def _parse_quotas(settings: Settings) -> FrozenDict[str, QuotaRequest]:
        return FrozenDict(
            {t: QuotaRequest.parse(dict(q)) for t, q in settings.tenant_quotas.items()}
        )

    def bind_status_providers(
        self,
        *,
        has_platform_admin: Callable[[], bool] | None = None,
        connections_provider: Callable[[], Iterable[Any]] | None = None,
        inventory_sites_provider: Callable[[], Iterable[Any]] | None = None,
    ) -> None:
        """Bind late-composed status inspection callbacks during service root assembly."""
        if has_platform_admin is not None:
            self._has_platform_admin = has_platform_admin
        if connections_provider is not None:
            self._connections_provider = connections_provider
        if inventory_sites_provider is not None:
            self._inventory_sites_provider = inventory_sites_provider

    @property
    def base_settings(self) -> Settings:
        return self.resolution.base_settings

    @property
    def effective_settings(self) -> Settings:
        with self._lock:
            return self._live_effective_settings

    def overridden_env_vars(self) -> tuple[OverriddenEnvVar, ...]:
        with self._lock:
            eff = self._live_effective_settings
            sources = dict(self._live_sources)
        overridden: list[OverriddenEnvVar] = []
        for key in sorted(SETTINGS_CATALOG):
            entry = SETTINGS_CATALOG[key]
            if entry.settings_field is None or sources.get(key) is not SettingSource.SETTINGS:
                continue
            for var_name in self.base_settings.env_variables_by_field.get(entry.settings_field, ()):
                overridden.append(
                    OverriddenEnvVar(
                        key=entry.key,
                        variable=var_name,
                        environment_value=extract_entry_value(self.base_settings, entry),
                        effective_value=extract_entry_value(eff, entry),
                    )
                )
        return tuple(overridden)

    # ---------------------------------------------- live notifier & accessors

    def subscribe(
        self,
        callback: SettingChangeCallback,
        *,
        keys: Iterable[str] | None = None,
    ) -> Callable[[], None]:
        """Subscribe ``callback`` to ``SettingApply.LIVE`` updates and resets (task T71)."""
        return self.notifier.subscribe(callback, keys=keys)

    def _apply_live_value(
        self, entry: CatalogEntry, raw_value: Any, *, source: SettingSource
    ) -> None:
        with self._lock:
            raw_live = _settings_to_raw_dict(self._live_effective_settings)
            checked = _check_strict_json_shape(entry, raw_value)
            _apply_overlay_item(raw_live, entry, checked)
            updated = _build_validated_settings(raw_live, key=entry.key).with_env_provenance(
                self.base_settings.env_variables_by_field
            )
            self._live_effective_settings = updated
            self._live_sources[entry.key] = source
            if entry.key == "tenant_quotas":
                self._parsed_tenant_quotas = self._parse_quotas(updated)

    def health_scheduler_enabled(self) -> bool:
        return self.effective_settings.health_scheduler

    def health_period_seconds(self) -> float:
        return float(self.effective_settings.health_period_seconds)

    def instance_sweeper_enabled(self) -> bool:
        return self.effective_settings.instance_sweeper

    def instance_sweeper_period_seconds(self) -> float:
        return float(self.effective_settings.instance_sweeper_period_seconds)

    def tenant_quotas(self) -> Mapping[str, QuotaRequest]:
        with self._lock:
            return self._parsed_tenant_quotas

    def knowledge_max_video_bytes(self) -> int:
        return self.effective_settings.knowledge_max_video_bytes

    def knowledge_max_attachment_bytes(self) -> int:
        return self.effective_settings.knowledge_max_attachment_bytes

    def knowledge_max_presentation_bytes(self) -> int:
        return self.effective_settings.knowledge_max_presentation_bytes

    def knowledge_max_document_bytes(self) -> int:
        return self.effective_settings.knowledge_max_document_bytes

    def knowledge_tenant_quota_bytes(self) -> int:
        return self.effective_settings.knowledge_tenant_quota_bytes

    def knowledge_upload_ttl_seconds(self) -> int:
        return self.effective_settings.knowledge_upload_ttl_seconds

    def knowledge_max_uploads_per_tenant(self) -> int:
        return self.effective_settings.knowledge_max_uploads_per_tenant

    def virtualization_monitor_enabled(self) -> bool:
        return self.effective_settings.virtualization_monitor

    def virtualization_poll_seconds(self) -> int:
        return self.effective_settings.virtualization_poll_seconds

    def virtualization_poll_timeout_seconds(self) -> int:
        return self.effective_settings.virtualization_poll_timeout_seconds

    def virtualization_history_days(self) -> int:
        return self.effective_settings.virtualization_history_days

    def virtualization_issue_thresholds(self) -> Any:
        return self.effective_settings.virtualization_issue_thresholds

    def log_startup_overrides_once(self, logger: logging.Logger) -> bool:
        """Emit a single start-up warning when stored settings override environment variables."""
        if self._overrides_logged or not self.resolution.overridden_env_vars:
            return False
        self._overrides_logged = True
        pairs = ", ".join(
            f"{item.variable} (overridden by stored setting {item.key!r})"
            for item in self.resolution.overridden_env_vars
        )
        logger.warning("stored platform settings override environment variables: %s", pairs)
        return True

    # ------------------------------------------------------------------ rights

    def can_manage(self, principal: Principal) -> bool:
        return self.permissions.holds(principal, SETTINGS_MANAGE)

    def can_view(self, principal: Principal) -> bool:
        return self.can_manage(principal) or self.permissions.holds(principal, SETTINGS_VIEW)

    def require_view(self, principal: Principal) -> None:
        if not self.can_view(principal):
            self._emit(
                principal,
                "settings.view",
                "-",
                AuditOutcome.DENIED,
                {"permission": SETTINGS_VIEW},
            )
            raise SettingsPermissionError(
                f"the {SETTINGS_VIEW} permission is required",
                details={"permission": SETTINGS_VIEW, "rule_ids": [f"permission.{SETTINGS_VIEW}"]},
            )

    def require_manage(self, principal: Principal, *, subject: str = "-") -> None:
        if not self.can_manage(principal):
            safe_subject = subject[:120] if subject else "-"
            self._emit(
                principal,
                "settings.manage",
                safe_subject,
                AuditOutcome.DENIED,
                {"permission": SETTINGS_MANAGE},
            )
            raise SettingsPermissionError(
                f"the {SETTINGS_MANAGE} permission is required",
                details={
                    "permission": SETTINGS_MANAGE,
                    "rule_ids": [f"permission.{SETTINGS_MANAGE}"],
                },
            )

    def _is_platform_admin(self, principal: Principal) -> bool:
        return PlatformRole.PLATFORM_ADMIN.value in principal.roles

    def _emit(
        self,
        principal: Principal,
        action: str,
        subject_id: str,
        outcome: AuditOutcome,
        details: Mapping[str, Any] | None,
    ) -> None:
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor=principal.id,
                action=action,
                subject_type="setting",
                subject_id=subject_id,
                tenant=principal.tenant,
                correlation_id=self.ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    # ---------------------------------------------------- secret ref inspection

    def _probe_secret_version(self, ref: SecretRef, version: int = 1) -> SecretVersionStatus:
        """Check whether ``(ref, version)`` resolves, discarding the value immediately."""
        env = os.environ if self._environ is None else self._environ
        user_var, _ = env_var_names(ref)
        pass_var = secret_variable(ref, version)
        env_store = EnvSecretStore(env)
        try:
            _ = env_store.resolve(ref, version)
            return SecretVersionStatus(
                version=version,
                username_variable=user_var,
                password_variable=pass_var,
                file_dir_variable=SECRET_DIR_VARIABLE,
                resolved=True,
                resolved_from="environment",
            )
        except SecretUnresolvedError:
            pass

        secret_dir = env.get(SECRET_DIR_VARIABLE, "")
        if secret_dir:
            file_store = FileSecretStore(Path(secret_dir))
            try:
                _ = file_store.resolve(ref, version)
                return SecretVersionStatus(
                    version=version,
                    username_variable=user_var,
                    password_variable=pass_var,
                    file_dir_variable=SECRET_DIR_VARIABLE,
                    resolved=True,
                    resolved_from="file",
                )
            except SecretUnresolvedError:
                pass

        return SecretVersionStatus(
            version=version,
            username_variable=user_var,
            password_variable=pass_var,
            file_dir_variable=SECRET_DIR_VARIABLE,
            resolved=False,
            resolved_from=None,
        )

    def _collect_secret_references(
        self, principal: Principal | None
    ) -> tuple[SecretReferenceStatus, ...]:
        """All ``secret://`` references in use visible to ``principal`` (never secret values)."""
        platform_wide = principal is None or self._is_platform_admin(principal)
        usages: dict[str, list[SecretReferenceUsage]] = {}
        versions_needed: dict[str, set[int]] = {}

        def record_ref(
            ref_text: str,
            *,
            version: int,
            kind: str,
            item_id: str,
            name: str,
            tenant: str | None = None,
        ) -> None:
            usages.setdefault(ref_text, []).append(
                SecretReferenceUsage(kind=kind, id=item_id, name=name, tenant=tenant)
            )
            versions_needed.setdefault(ref_text, set()).add(version)

        eff = self.effective_settings
        if eff.bootstrap_admin is not None:
            record_ref(
                eff.bootstrap_admin.password_ref,
                version=1,
                kind="bootstrap_admin",
                item_id=eff.bootstrap_admin.login,
                name=eff.bootstrap_admin.display_name,
                tenant=eff.bootstrap_admin.tenant,
            )
        record_ref(
            eff.signing_key_ref,
            version=1,
            kind="setting",
            item_id="signing_key_ref",
            name="Run-manifest signing",
        )
        if eff.secret_store_key_ref is not None:
            record_ref(
                eff.secret_store_key_ref,
                version=1,
                kind="setting",
                item_id="secret_store_key_ref",
                name="Credential store",
            )
        for site in self._inventory_sites_provider():
            esxi = getattr(site, "esxi", None)
            if esxi is not None and getattr(esxi, "vcenter", None) is not None:
                cred = esxi.vcenter.credentials
                record_ref(
                    str(cred),
                    version=1,
                    kind="inventory_site",
                    item_id=site.name,
                    name=site.name,
                )

        for conn in self._connections_provider():
            if not platform_wide:
                assert principal is not None
                if conn.tenant != principal.tenant and not conn.usable_by(principal.tenant):
                    continue
                if conn.tenant is not None and conn.tenant != principal.tenant:
                    continue
            for cred_ver in conn.credentials:
                record_ref(
                    str(cred_ver.ref),
                    version=cred_ver.version,
                    kind="connection",
                    item_id=conn.id,
                    name=conn.name,
                    tenant=conn.tenant,
                )
            if conn.ca_ref is not None:
                record_ref(
                    str(conn.ca_ref),
                    version=1,
                    kind="connection_ca",
                    item_id=conn.id,
                    name=conn.name,
                    tenant=conn.tenant,
                )

        statuses: list[SecretReferenceStatus] = []
        for ref_str in sorted(usages):
            parsed_ref = SecretRef.parse({"ref": ref_str})
            ver_statuses = tuple(
                self._probe_secret_version(parsed_ref, v) for v in sorted(versions_needed[ref_str])
            )
            dedup_usages = tuple(
                sorted(
                    set(usages[ref_str]),
                    key=lambda u: (u.kind, u.id, u.name, u.tenant or ""),
                )
            )
            statuses.append(
                SecretReferenceStatus(
                    ref=ref_str,
                    used_by=dedup_usages,
                    versions=ver_statuses,
                    resolved=all(v.resolved for v in ver_statuses),
                )
            )
        return tuple(statuses)

    def _secret_summary_for_catalog(self, principal: Principal | None) -> JsonData:
        refs = self._collect_secret_references(principal)
        return freeze(
            {
                "secret_dir_variable": SECRET_DIR_VARIABLE,
                "reference_count": len(refs),
                "resolved_count": sum(1 for r in refs if r.resolved),
                "all_resolved": all(r.resolved for r in refs),
                "references": [
                    {
                        "ref": r.ref,
                        "resolved": r.resolved,
                        "variables": [v.password_variable for v in r.versions],
                    }
                    for r in refs
                ],
            }
        )

    def _entry_secret_resolved(self, entry: CatalogEntry, effective_val: JsonData) -> bool | None:
        if entry.key in ("signing_key_ref", "secret_store_key_ref"):
            if isinstance(effective_val, str) and effective_val.startswith("secret://"):
                return self._probe_secret_version(
                    SecretRef.parse({"ref": effective_val}), 1
                ).resolved
            return None
        if entry.key == "bootstrap_admin":
            if isinstance(effective_val, Mapping) and isinstance(
                effective_val.get("password_ref"), str
            ):
                ref = SecretRef.parse({"ref": effective_val["password_ref"]})
                return self._probe_secret_version(ref, 1).resolved
            return None
        if entry.key == "secret_values" and isinstance(effective_val, Mapping):
            all_res = effective_val.get("all_resolved")
            return bool(all_res) if isinstance(all_res, bool) else None
        return None

    # --------------------------------------------------------- state per entry

    def _state_for(
        self,
        entry: CatalogEntry,
        *,
        principal: Principal | None,
        stored_by_key: Mapping[str, StoredSetting] | None = None,
        secret_summary: JsonData = None,
    ) -> SettingValueState:
        summary = (
            self._secret_summary_for_catalog(principal)
            if entry.settings_field is None and secret_summary is None
            else secret_summary
        )
        with self._lock:
            eff_settings = self._live_effective_settings
            source = self._live_sources[entry.key]
        effective_val = extract_entry_value(eff_settings, entry, secret_summary=summary)
        stored = (
            stored_by_key.get(entry.key) if stored_by_key is not None else self.store.get(entry.key)
        )
        rev = self.store.current_revision(entry.key)
        base_val = extract_entry_value(self.base_settings, entry, secret_summary=summary)
        next_val = stored.value if stored is not None else base_val
        pending = (
            entry.apply is SettingApply.RESTART and entry.editable and (next_val != effective_val)
        )

        return SettingValueState(
            entry=entry,
            effective_value=effective_val,
            stored_value=stored.value if stored is not None else None,
            has_stored_value=stored is not None,
            pending_value=next_val if pending else None,
            pending_restart=pending,
            source=source,
            revision=rev,
            change_id=stored.change_id if stored is not None else None,
            updated_at=stored.updated_at if stored is not None else None,
            updated_by=stored.updated_by if stored is not None else None,
            secret_resolved=self._entry_secret_resolved(entry, effective_val),
        )

    # -------------------------------------------------------- public operations

    def list_settings(self, principal: Principal) -> tuple[SettingValueState, ...]:
        self.require_view(principal)
        return self.list_settings_as_system(principal=principal)

    def list_settings_as_system(
        self, *, principal: Principal | None = None
    ) -> tuple[SettingValueState, ...]:
        stored_by_key = {r.key: r for r in self.store.list_all()}
        summary = self._secret_summary_for_catalog(principal)
        return tuple(
            self._state_for(
                entry,
                principal=principal,
                stored_by_key=stored_by_key,
                secret_summary=summary,
            )
            for entry in CATALOG_ENTRIES
        )

    def get_setting(self, principal: Principal, key: str) -> SettingValueState:
        self.require_view(principal)
        return self.get_setting_as_system(key, principal=principal)

    def get_setting_as_system(
        self, key: str, *, principal: Principal | None = None
    ) -> SettingValueState:
        entry = SETTINGS_CATALOG.get(key)
        if entry is None:
            raise SettingNotFoundError(f"setting {key!r} not found", details={"key": key})
        return self._state_for(entry, principal=principal)

    def set_setting(
        self,
        principal: Principal,
        key: str,
        value: Any,
        *,
        expected_revision: int | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[SettingValueState, bool]:
        self.require_manage(principal, subject=key)
        entry = SETTINGS_CATALOG.get(key)
        if entry is None:
            raise SettingNotFoundError(f"setting {key!r} not found", details={"key": key})
        if (
            entry.apply is SettingApply.DEPLOYMENT
            or not entry.editable
            or entry.settings_field is None
        ):
            self._emit(
                principal,
                "settings.update",
                key,
                AuditOutcome.FAILURE,
                {"key": key, "reason": "setting_not_editable"},
            )
            raise SettingNotEditableError(
                f"setting {key!r} is not editable",
                details={"key": key, "apply": entry.apply.value},
            )

        existing_stored = {r.key: r for r in self.store.list_all()}
        normalized, _ = validate_candidate_write(
            self.base_settings,
            existing_stored,
            entry,
            value,
            data_dir=self.data_dir,
        )
        prior_stored = existing_stored.get(key)
        old_value = (
            prior_stored.value
            if prior_stored is not None
            else extract_entry_value(self.effective_settings, entry)
        )
        payload_hash = canonical_hash({"key": key, "value": normalized})
        record, replayed = self.store.put(
            key=key,
            value=normalized,
            expected_revision=expected_revision,
            change_id=self.ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=self.clock.now(),
            updated_by=principal.id,
            idempotency_key=idempotency_key,
            payload_hash=payload_hash,
        )
        if not replayed:
            if entry.apply is SettingApply.LIVE:
                self._apply_live_value(entry, record.value, source=SettingSource.SETTINGS)
            self._emit(
                principal,
                "settings.update",
                key,
                AuditOutcome.SUCCESS,
                {
                    "key": key,
                    "old_value": _audit_safe_value(entry, old_value),
                    "new_value": _audit_safe_value(entry, record.value),
                    "apply": entry.apply.value,
                    "revision": record.revision,
                    "change_id": record.change_id,
                },
            )
            if entry.apply is SettingApply.LIVE:
                self.notifier.notify(
                    SettingChangeEvent(
                        key=key,
                        old_value=old_value,
                        new_value=record.value,
                        source=SettingSource.SETTINGS,
                        revision=record.revision,
                        change_id=record.change_id,
                        updated_at=record.updated_at,
                        updated_by=record.updated_by,
                    )
                )
        return self._state_for(entry, principal=principal), replayed

    def reset_setting(
        self,
        principal: Principal,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> SettingValueState:
        self.require_manage(principal, subject=key)
        entry = SETTINGS_CATALOG.get(key)
        if entry is None:
            raise SettingNotFoundError(f"setting {key!r} not found", details={"key": key})
        if (
            entry.apply is SettingApply.DEPLOYMENT
            or not entry.editable
            or entry.settings_field is None
        ):
            self._emit(
                principal,
                "settings.reset",
                key,
                AuditOutcome.FAILURE,
                {"key": key, "reason": "setting_not_editable"},
            )
            raise SettingNotEditableError(
                f"setting {key!r} is not editable",
                details={"key": key, "apply": entry.apply.value},
            )

        existing_stored = {r.key: r for r in self.store.list_all()}
        prior_stored = existing_stored.get(key)
        old_value = (
            prior_stored.value
            if prior_stored is not None
            else extract_entry_value(self.effective_settings, entry)
        )
        # Ensure remaining stored overrides still compose cleanly with base_settings
        remaining_raw = _settings_to_raw_dict(self.base_settings)
        for other_key, record in sorted(existing_stored.items()):
            if other_key == key:
                continue
            other_entry = SETTINGS_CATALOG[other_key]
            other_checked = _check_strict_json_shape(other_entry, record.value)
            if other_entry.key == "inventory_file":
                other_checked = _validate_inventory_file_for_settings(
                    other_checked, data_dir=self.data_dir
                )
            _apply_overlay_item(remaining_raw, other_entry, other_checked)
        _build_validated_settings(remaining_raw, key=key)

        had_stored, new_rev = self.store.unset(key, expected_revision=expected_revision)
        new_value = extract_entry_value(self.base_settings, entry)
        reset_at = self.clock.now()
        if entry.apply is SettingApply.LIVE:
            self._apply_live_value(entry, new_value, source=self._base_sources[key])
        self._emit(
            principal,
            "settings.reset",
            key,
            AuditOutcome.SUCCESS,
            {
                "key": key,
                "old_value": _audit_safe_value(entry, old_value),
                "new_value": _audit_safe_value(entry, new_value),
                "had_stored_value": had_stored,
                "apply": entry.apply.value,
                "revision": new_rev,
            },
        )
        if entry.apply is SettingApply.LIVE:
            self.notifier.notify(
                SettingChangeEvent(
                    key=key,
                    old_value=old_value,
                    new_value=new_value,
                    source=self._base_sources[key],
                    revision=new_rev,
                    change_id=None,
                    updated_at=reset_at,
                    updated_by=principal.id,
                )
            )
        return self._state_for(entry, principal=principal)

    def status(self, principal: Principal) -> PlatformSettingsStatus:
        self.require_view(principal)
        states = self.list_settings_as_system(principal=principal)
        pending_items = tuple(
            PendingRestartItem(
                key=s.entry.key,
                label=s.entry.label,
                page=s.entry.page,
                page_id=s.entry.page_id,
                apply=s.entry.apply,
                effective_value=s.effective_value,
                pending_value=s.pending_value,
                revision=s.revision,
                change_id=s.change_id,
                updated_at=s.updated_at,
                updated_by=s.updated_by,
            )
            for s in states
            if s.pending_restart
        )
        redundant = tuple(
            s.entry.key for s in states if s.has_stored_value and s.stored_value == s.entry.default
        )

        eff = self.effective_settings
        admin_exists = self._has_platform_admin()
        assignments = tuple(
            BootstrapAssignmentStatus(user=a.user, role=a.role, tenant=a.tenant)
            for a in eff.bootstrap_assignments
        )
        if eff.bootstrap_admin is not None:
            boot_ref = SecretRef.parse({"ref": eff.bootstrap_admin.password_ref})
            boot_probe = self._probe_secret_version(boot_ref, 1)
            bootstrap = BootstrapStatus(
                configured=True,
                login=eff.bootstrap_admin.login,
                display_name=eff.bootstrap_admin.display_name,
                tenant=eff.bootstrap_admin.tenant,
                password_ref=eff.bootstrap_admin.password_ref,
                password_variable=boot_probe.password_variable,
                password_ref_resolved=boot_probe.resolved,
                platform_admin_exists=admin_exists,
                assignments=assignments,
            )
        else:
            bootstrap = BootstrapStatus(
                configured=False,
                platform_admin_exists=admin_exists,
                assignments=assignments,
            )

        secret_refs = self._collect_secret_references(principal)
        in_memory = eff.storage == "memory"
        checklist = SetupChecklistStatus(
            platform_admin_exists=admin_exists,
            durable_storage=not in_memory,
            tenant_quota_configured=bool(eff.tenant_quotas),
            health_scheduler_enabled=eff.health_scheduler,
            instance_sweeper_enabled=eff.instance_sweeper,
            all_secrets_resolved=all(r.resolved for r in secret_refs),
        )
        return PlatformSettingsStatus(
            storage=eff.storage,
            storage_persistent=not in_memory,
            storage_warning=(
                "Storage is in-memory: stored settings are lost when this process exits. "
                "Set CYBERRANGE_STORAGE=sqlite and CYBERRANGE_DATA_DIR for durable settings."
                if in_memory
                else None
            ),
            pending_restarts=pending_items,
            overridden_env_vars=self.overridden_env_vars(),
            redundant_stored_settings=redundant,
            bootstrap=bootstrap,
            secret_references=secret_refs,
            setup_checklist=checklist,
            encrypted_secret_store_available=False,
        )
