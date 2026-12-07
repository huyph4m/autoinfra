"""T70 acceptance 2-9: service validation, D19 precedence, read-only enforcement, secret
non-leakage, RBAC, invalid-stored-value startup refusal, CAS/idempotency, and audit."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Settings, build_services
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.connections import ConnectionScope
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AuditOutcome,
    DomainValidationError,
    FixedClock,
    IdempotencyConflictError,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
    SettingApply,
)
from cyberrange.inventory import sample_inventory_text
from cyberrange.platform_settings import (
    CATALOG_ENTRIES,
    SETTINGS_CATALOG,
    CatalogSettingsPermissions,
    InMemorySettingsStore,
    PlatformSettingsService,
    SettingNotEditableError,
    SettingNotFoundError,
    SettingRevisionConflictError,
    SettingSource,
    SettingsPermissionError,
    SqliteSettingsStore,
    StoredSettingInvalidError,
    resolve_effective_settings,
)
from cyberrange.policy import RoleDefinition, StaticRoleResolver

ADMIN = Principal(id="usr_admin", tenant="acme", roles=(PlatformRole.PLATFORM_ADMIN,))
VIEWER = Principal(id="usr_viewer", tenant="acme", roles=(PlatformRole.VIEWER,))
TENANT_ADMIN = Principal(id="usr_tadmin", tenant="acme", roles=(Role.TENANT_ADMIN,))


def _make_service(
    tmp_path: Path,
    *,
    base: Settings | None = None,
    store: InMemorySettingsStore | SqliteSettingsStore | None = None,
    environ: dict[str, str] | None = None,
    custom_roles: list[RoleDefinition] | None = None,
) -> tuple[
    PlatformSettingsService, RecordingAuditSink, InMemorySettingsStore | SqliteSettingsStore
]:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    st = store or InMemorySettingsStore()
    base_settings = base or Settings(storage="sqlite", data_dir=tmp_path)
    resolution = resolve_effective_settings(
        base_settings, store=st, data_dir=tmp_path, environ=environ
    )
    resolver = StaticRoleResolver(custom_roles or ())
    service = PlatformSettingsService(
        resolution=resolution,
        store=st,
        data_dir=tmp_path,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=CatalogSettingsPermissions(resolver),
        environ=environ,
    )
    return service, audit, st


def _valid_values_for_every_editable_item(data_dir: Path) -> dict[str, Any]:
    inv_dir = data_dir / "inventory"
    inv_dir.mkdir(parents=True, exist_ok=True)
    inv_file = inv_dir / "sites.yaml"
    inv_file.write_text(sample_inventory_text("mock"), encoding="utf-8")
    return {
        "job_executor": "inline",
        "job_workers": 12,
        "max_request_bytes": 4 * 1024 * 1024,
        "health_scheduler": True,
        "health_period_seconds": 15.0,
        "instance_sweeper": True,
        "instance_sweeper_period_seconds": 45.0,
        "inventory_file": str(inv_file.resolve()),
        "access_client_pool": "10.120.0.0/24",
        "access_gateway_endpoint": "vpn.acme.example:51821",
        "access_gateway_public_key": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        "identity_config.password_policy": {
            "min_length": 14,
            "max_length": 128,
            "min_character_classes": 4,
        },
        "identity_config.lockout": {
            "max_failed_attempts": 8,
            "lockout_seconds": 1200,
        },
        "identity_config.sessions": {
            "session_idle_seconds": 900,
            "session_absolute_seconds": 28800,
            "activity_interval_seconds": 120,
        },
        "identity_config.tokens": {
            "invitation_ttl_seconds": 3 * 86400,
            "reset_ttl_seconds": 1800,
        },
        "tenant_quotas": {
            "acme": {
                "vcpu": 32,
                "memory_mb": 65536,
                "storage_gb": 500,
                "physical_duts": 2,
                "generator_ports": 2,
                "licenses": 4,
                "access_grants": 10,
            }
        },
        "knowledge_max_video_bytes": 250 * 1024 * 1024,
        "knowledge_max_attachment_bytes": 10 * 1024 * 1024,
        "knowledge_tenant_quota_bytes": 2 * 1024 * 1024 * 1024,
        "knowledge_upload_ttl_seconds": 3600,
        "knowledge_max_uploads_per_tenant": 50,
        "knowledge_max_presentation_bytes": 64 * 1024 * 1024,
        "knowledge_max_document_bytes": 16 * 1024 * 1024,
        "signing_key_ref": "secret://runs/acme/custom-manifest-key",
        "audit_page_max": 1000,
        "probe_seed": 42,
        "virtualization_monitor": True,
        "virtualization_poll_seconds": 180,
        "virtualization_poll_timeout_seconds": 25,
        "virtualization_history_days": 14,
        "virtualization_issue_thresholds": {
            "host_cpu_percent": 85,
            "host_memory_percent": 88,
            "datastore_used_percent": 80,
        },
    }


def test_every_editable_item_stores_valid_value_and_is_effective_after_restart(
    tmp_path: Path,
) -> None:
    editable_keys = {e.key for e in CATALOG_ENTRIES if e.editable}
    valid_map = _valid_values_for_every_editable_item(tmp_path)
    assert set(valid_map.keys()) == editable_keys

    store = SqliteSettingsStore(tmp_path / "settings.db")
    base = Settings(storage="sqlite", data_dir=tmp_path)
    service, audit, _ = _make_service(tmp_path, base=base, store=store)
    try:
        for key, new_val in valid_map.items():
            updated, replayed = service.set_setting(ADMIN, key, new_val)
            assert not replayed
            assert updated.has_stored_value is True
            assert updated.stored_value == new_val
            if updated.entry.apply is SettingApply.LIVE:
                assert updated.effective_value == new_val, key
                assert updated.source is SettingSource.SETTINGS, key
                assert updated.pending_restart is False, key
                assert updated.pending_value is None, key
            else:
                assert updated.pending_restart is True, key
                assert updated.pending_value == new_val, key
        assert len(audit.find(action="settings.update", outcome=AuditOutcome.SUCCESS)) == len(
            editable_keys
        )
    finally:
        store.close()

    # Restart against the same sqlite store: every editable item is effective with source=settings!
    reopened_store = SqliteSettingsStore(tmp_path / "settings.db")
    restarted, _, _ = _make_service(tmp_path, base=base, store=reopened_store)
    try:
        for key, expected_val in valid_map.items():
            state = restarted.get_setting(ADMIN, key)
            assert state.effective_value == expected_val, key
            assert state.source is SettingSource.SETTINGS, key
            assert state.pending_restart is False, key
            assert state.revision == 1, key
    finally:
        reopened_store.close()


@pytest.mark.parametrize(
    "key,bad_value,expected_code",
    [
        ("job_workers", 0, "invalid_setting_value"),
        ("job_workers", 65, "invalid_setting_value"),
        ("job_workers", True, "invalid_setting_value"),
        ("job_executor", "fork", "invalid_setting_value"),
        ("max_request_bytes", 512, "invalid_setting_value"),
        ("health_scheduler", "yes", "invalid_setting_value"),
        ("health_period_seconds", 0, "invalid_setting_value"),
        ("health_period_seconds", 3601, "invalid_setting_value"),
        ("access_client_pool", "10.99.0.1/24", "invalid_cidr"),
        ("access_client_pool", "2001:db8::/32", "invalid_cidr"),
        ("access_gateway_endpoint", "https://vpn.example.org", "invalid_endpoint"),
        ("access_gateway_endpoint", "vpn.example.org:70000", "invalid_endpoint"),
        (
            "access_gateway_public_key",
            "-----BEGIN PRIVATE KEY-----",
            "invalid_public_key",
        ),
        ("signing_key_ref", "hunter2-literal", "invalid_secret_ref"),
        ("signing_key_ref", "secret://UPPERCASE", "invalid_secret_ref"),
        (
            "identity_config.password_policy",
            {"min_length": 64, "max_length": 32, "min_character_classes": 3},
            "invalid_settings",
        ),
        (
            "identity_config.sessions",
            {
                "session_idle_seconds": 7200,
                "session_absolute_seconds": 3600,
                "activity_interval_seconds": 60,
            },
            "invalid_settings",
        ),
        (
            "tenant_quotas",
            {"acme": {"vcpu": -1}},
            "validation_error",
        ),
        (
            "tenant_quotas",
            {"acme": {"bogus_dim": 1}},
            "validation_error",
        ),
        ("virtualization_poll_seconds", 10, "invalid_setting_value"),
        ("virtualization_poll_timeout_seconds", 2, "invalid_setting_value"),
        ("virtualization_history_days", 400, "invalid_setting_value"),
        (
            "virtualization_issue_thresholds",
            {"host_cpu_percent": 105, "host_memory_percent": 90, "datastore_used_percent": 85},
            "invalid_setting_value",
        ),
        ("knowledge_max_presentation_bytes", 100, "invalid_setting_value"),
        ("knowledge_max_document_bytes", 100, "invalid_setting_value"),
    ],
)
def test_invalid_values_are_refused_with_stable_code_and_nothing_stored(
    tmp_path: Path, key: str, bad_value: Any, expected_code: str
) -> None:
    service, _, store = _make_service(tmp_path)
    with pytest.raises(DomainValidationError) as err:
        service.set_setting(ADMIN, key, bad_value)
    assert err.value.code == expected_code
    assert store.list_all() == ()


def test_inventory_file_is_constrained_under_data_dir_inventory(tmp_path: Path) -> None:
    outside = tmp_path / "outside.yaml"
    outside.write_text(sample_inventory_text("mock"), encoding="utf-8")
    inv_dir = tmp_path / "inventory"
    inv_dir.mkdir(parents=True, exist_ok=True)
    symlink_escape = inv_dir / "escape.yaml"
    symlink_escape.symlink_to(outside)

    service, _, store = _make_service(tmp_path)
    for bad_path, expected_code in (
        ("../outside.yaml", "inventory_path_outside_data_dir"),
        (str(outside), "inventory_path_outside_data_dir"),
        ("/etc/passwd", "inventory_path_outside_data_dir"),
        (str(symlink_escape), "inventory_path_outside_data_dir"),
        ("missing.yaml", "inventory_file_not_found"),
    ):
        with pytest.raises(DomainValidationError) as err:
            service.set_setting(ADMIN, "inventory_file", bad_path)
        assert err.value.code == expected_code
    assert store.list_all() == ()

    good = inv_dir / "valid.yaml"
    good.write_text(sample_inventory_text("mock"), encoding="utf-8")
    saved, _ = service.set_setting(ADMIN, "inventory_file", "valid.yaml")
    assert saved.stored_value == str(good.resolve())


def test_precedence_d19_and_single_startup_override_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # 1. Default only
    env_empty = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(tmp_path),
    }
    s_default = build_services(Settings.from_env(env_empty), environ=env_empty)
    try:
        st = s_default.platform_settings.get_setting(ADMIN, "health_period_seconds")
        assert (st.effective_value, st.source) == (5.0, SettingSource.DEFAULT)
        assert s_default.platform_settings.overridden_env_vars() == ()
    finally:
        s_default.close()

    # 2. Environment overrides default
    env_with_period = {
        **env_empty,
        "CYBERRANGE_HEALTH_PERIOD_SECONDS": "15",
    }
    s_env = build_services(Settings.from_env(env_with_period), environ=env_with_period)
    try:
        st_env = s_env.platform_settings.get_setting(ADMIN, "health_period_seconds")
        assert (st_env.effective_value, st_env.source) == (15.0, SettingSource.ENVIRONMENT)
        assert s_env.platform_settings.overridden_env_vars() == ()
        # Store 30.0 in Settings while CYBERRANGE_HEALTH_PERIOD_SECONDS=15 is set
        s_env.platform_settings.set_setting(ADMIN, "health_period_seconds", 30.0)
    finally:
        s_env.close()

    # 3. Stored Settings value overrides environment at next start, and logs warning ONCE
    caplog.set_level(logging.WARNING, logger="cyberrange.api")
    caplog.clear()
    s_stored = build_services(Settings.from_env(env_with_period), environ=env_with_period)
    try:
        st_stored = s_stored.platform_settings.get_setting(ADMIN, "health_period_seconds")
        assert (st_stored.effective_value, st_stored.source) == (30.0, SettingSource.SETTINGS)
        overrides = s_stored.platform_settings.overridden_env_vars()
        assert len(overrides) == 1
        assert overrides[0].key == "health_period_seconds"
        assert overrides[0].variable == "CYBERRANGE_HEALTH_PERIOD_SECONDS"
        assert overrides[0].environment_value == 15.0
        assert overrides[0].effective_value == 30.0

        # Calling log_startup_overrides_once again is a no-op (logged once per startup)
        assert (
            s_stored.platform_settings.log_startup_overrides_once(
                logging.getLogger("cyberrange.api")
            )
            is False
        )
        warnings = [
            r.getMessage()
            for r in caplog.records
            if "CYBERRANGE_HEALTH_PERIOD_SECONDS" in r.getMessage()
        ]
        assert len(warnings) == 1
    finally:
        s_stored.close()


def test_deployment_and_uneditable_items_refuse_writes_and_report_value_and_source(
    tmp_path: Path,
) -> None:
    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(tmp_path),
    }
    base = Settings.from_env(env)
    service, audit, store = _make_service(tmp_path, base=base, environ=env)
    uneditable = [e for e in CATALOG_ENTRIES if not e.editable]
    assert {e.key for e in uneditable} >= {
        "storage",
        "data_dir",
        "knowledge_dir",
        "esxi_sites",
        "identity_config.scrypt",
        "bootstrap_admin",
        "bootstrap_assignments",
        "secret_values",
        "secret_store_key_ref",
        "identity",
    }
    for entry in uneditable:
        state = service.get_setting(ADMIN, entry.key)
        if entry.key in ("storage", "data_dir"):
            assert state.source is SettingSource.ENVIRONMENT
        else:
            assert state.source is SettingSource.DEFAULT
        with pytest.raises(SettingNotEditableError) as err:
            service.set_setting(ADMIN, entry.key, state.effective_value)
        assert err.value.code == "setting_not_editable"
        with pytest.raises(SettingNotEditableError) as r_err:
            service.reset_setting(ADMIN, entry.key)
        assert r_err.value.code == "setting_not_editable"
    assert store.list_all() == ()
    assert len(audit.find(outcome=AuditOutcome.FAILURE)) == 2 * len(uneditable)


def test_permissions_enforce_view_and_approver_grade_manage_and_audit_denials(
    tmp_path: Path,
) -> None:
    custom_view = RoleDefinition(id="acme.settings_reader", permissions=("settings.view",))
    service, audit, _ = _make_service(tmp_path, custom_roles=[custom_view])
    reader = Principal(id="usr_reader", tenant="acme", roles=("acme.settings_reader",))

    # Viewer and tenant_admin lack settings.view -> 403 and audited.
    for denied_caller in (VIEWER, TENANT_ADMIN):
        with pytest.raises(SettingsPermissionError) as err:
            service.list_settings(denied_caller)
        assert err.value.code == "policy_denied"
        with pytest.raises(SettingsPermissionError):
            service.status(denied_caller)
    assert len(audit.find(action="settings.view", outcome=AuditOutcome.DENIED)) == 4

    # Custom role with settings.view can read catalog, item and status, but cannot write/reset.
    assert len(service.list_settings(reader)) == len(SETTINGS_CATALOG)
    assert service.get_setting(reader, "job_workers").effective_value == 4
    assert service.status(reader).storage == "sqlite"

    with pytest.raises(SettingsPermissionError) as write_err:
        service.set_setting(reader, "job_workers", 8)
    assert write_err.value.code == "policy_denied"
    with pytest.raises(SettingsPermissionError):
        service.reset_setting(reader, "job_workers")
    assert len(audit.find(action="settings.manage", outcome=AuditOutcome.DENIED)) == 2


def test_unknown_key_and_audit_events_on_change_and_reset(tmp_path: Path) -> None:
    service, audit, _ = _make_service(tmp_path)
    with pytest.raises(SettingNotFoundError) as nf:
        service.get_setting(ADMIN, "no_such_setting")
    assert nf.value.code == "setting_not_found"

    updated, _ = service.set_setting(ADMIN, "job_workers", 16, expected_revision=0)
    assert updated.revision == 1
    with pytest.raises(SettingRevisionConflictError):
        service.set_setting(ADMIN, "job_workers", 20, expected_revision=0)

    # Idempotency replay emits no duplicate audit event.
    idem1, rep1 = service.set_setting(
        ADMIN, "probe_seed", 77, expected_revision=0, idempotency_key="k-seed"
    )
    idem2, rep2 = service.set_setting(
        ADMIN, "probe_seed", 77, expected_revision=0, idempotency_key="k-seed"
    )
    assert (rep1, rep2) == (False, True)
    assert idem1 == idem2
    with pytest.raises(IdempotencyConflictError):
        service.set_setting(ADMIN, "probe_seed", 88, idempotency_key="k-seed")

    reset_state = service.reset_setting(ADMIN, "job_workers", expected_revision=1)
    assert reset_state.has_stored_value is False and reset_state.revision == 2

    updates = audit.find(action="settings.update", outcome=AuditOutcome.SUCCESS)
    assert len(updates) == 2
    first_evt = updates[0]
    assert first_evt.actor == ADMIN.id
    assert first_evt.subject_id == "job_workers"
    assert first_evt.details["key"] == "job_workers"
    assert first_evt.details["old_value"] == 4
    assert first_evt.details["new_value"] == 16

    resets = audit.find(action="settings.reset", outcome=AuditOutcome.SUCCESS)
    assert len(resets) == 1
    assert resets[0].actor == ADMIN.id
    assert resets[0].details["key"] == "job_workers"
    assert resets[0].details["old_value"] == 16
    assert resets[0].details["new_value"] == 4


def test_invalid_stored_value_stops_startup_naming_key_and_never_value(tmp_path: Path) -> None:
    secret_like_bad = "BAD-STORED-MARKER-SECRET-VALUE-7741"
    store = SqliteSettingsStore(tmp_path / "settings.db")
    try:
        store.seed_raw(
            "job_workers",
            (
                '{"key":"job_workers","value":"'
                + secret_like_bad
                + '","revision":1,"change_id":"stg_000001",'
                '"updated_at":"2026-01-01T00:00:00Z","updated_by":"usr_admin"}'
            ),
        )
    finally:
        store.close()

    with pytest.raises(StoredSettingInvalidError) as err:
        build_services(Settings(storage="sqlite", data_dir=tmp_path))
    assert err.value.code == "stored_setting_invalid"
    assert err.value.details["key"] == "job_workers"
    assert secret_like_bad not in str(err.value)
    assert secret_like_bad not in repr(err.value.details)


def test_marker_secrets_planted_in_bootstrap_and_connection_never_appear_anywhere(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    boot_marker = "MarkerBootstrap#Pass991827!"
    conn_marker = "MarkerConnection#Cred445566!"
    env = {
        "CR_SECRET_BOOTSTRAP_ROOT_PASSWORD": boot_marker,
        "CR_SECRET_TENANTS_ACME_VC1_PASSWORD": conn_marker,
        "CR_SECRET_TENANTS_ACME_VC1_USERNAME": "svc-vcenter",
    }
    caplog.set_level(logging.DEBUG)
    settings = Settings(
        storage="sqlite",
        data_dir=tmp_path,
        job_executor="inline",
        bootstrap_admin=BootstrapAdminSettings(
            login="root",
            tenant="acme",
            password_ref="secret://bootstrap/root",
        ),
    )
    services = build_services(settings, environ=env)
    try:
        services.connections.create(
            ADMIN,
            name="acme-vc",
            connection_type="vcenter",
            scope=ConnectionScope.TENANT,
            endpoint="vc.acme.internal:443",
            settings={"username": "svc-vcenter"},
            credential="secret://tenants/acme/vc1",
        )
        catalog_dump = [s.to_data() for s in services.platform_settings.list_settings(ADMIN)]
        status_dump = services.platform_settings.status(ADMIN).to_data()
        refs = {r["ref"]: r for r in status_dump["secret_references"]}
        assert "secret://bootstrap/root" in refs
        assert refs["secret://bootstrap/root"]["resolved"] is True
        assert "secret://tenants/acme/vc1" in refs
        assert refs["secret://tenants/acme/vc1"]["resolved"] is True
        assert (
            refs["secret://tenants/acme/vc1"]["versions"][0]["password_variable"]
            == "CR_SECRET_TENANTS_ACME_VC1_PASSWORD"
        )

        # Custom-role settings.view reader in another tenant never sees acme's connection ref.
        from cyberrange.rbac import RbacService

        rbac = RbacService(
            source=services.role_source,  # type: ignore[arg-type]
            identity=services.identity,
            bundle=services.policy.bundle,
            clock=services.clock,
            ids=services.ids,
            audit=services.audit,
        )
        rbac.create_role(
            ADMIN,
            role="globex.settings_reader",
            description="reads settings",
            permissions=["settings.view"],
            platform=True,
        )
        globex_reader = Principal(
            id="usr_globex",
            tenant="globex",
            roles=("globex.settings_reader",),
        )
        globex_status = services.platform_settings.status(globex_reader).to_data()
        globex_refs = {r["ref"] for r in globex_status["secret_references"]}
        assert "secret://tenants/acme/vc1" not in globex_refs
        assert "acme-vc" not in repr(globex_status)

        audit_records = services.audit.query()
        combined_text = (
            repr(catalog_dump)
            + repr(status_dump)
            + repr([r.to_data() for r in audit_records])
            + "\n".join(rec.getMessage() for rec in caplog.records)
        )
        assert boot_marker not in combined_text
        assert conn_marker not in combined_text
    finally:
        services.close()
