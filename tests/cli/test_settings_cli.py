"""CLI tests for `cyberrange settings list/get/unset` and `cyberrange health` overrides (T70)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.api import Settings, build_services
from cyberrange.cli import EXIT_FAILED, EXIT_OK
from cyberrange.connections import ConnectionScope
from cyberrange.domain import PlatformRole, Principal
from cyberrange.platform_settings import (
    SETTINGS_CATALOG,
    SqliteSettingsStore,
    StoredSettingInvalidError,
)

from .conftest import Cli

ADMIN = Principal(id="usr_admin", tenant="acme", roles=(PlatformRole.PLATFORM_ADMIN,))


def test_cli_settings_list_get_unset_offline_and_health_override_reporting(
    cli: Cli, tmp_path: Path
) -> None:
    data_dir = tmp_path / "state"
    boot_marker = "CliBootstrapMarker#Secret5512!"
    conn_marker = "CliConnectionMarker#Secret6623!"
    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(data_dir),
        "CYBERRANGE_HEALTH_PERIOD_SECONDS": "15",
        "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": "root",
        "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "acme",
        "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": "secret://bootstrap/root",
        "CR_SECRET_BOOTSTRAP_ROOT_PASSWORD": boot_marker,
        "CR_SECRET_TENANTS_ACME_VC_PASSWORD": conn_marker,
    }

    # Seed a stored setting override and a connection with a secret:// ref, then close (offline!)
    services = build_services(Settings.from_env(env), environ=env)
    try:
        services.platform_settings.set_setting(ADMIN, "health_period_seconds", 45.0)
        services.connections.create(
            ADMIN,
            name="cli-vc",
            connection_type="vcenter",
            scope=ConnectionScope.TENANT,
            endpoint="vc.acme.internal:443",
            settings={"username": "svc-vcenter"},
            credential="secret://tenants/acme/vc",
        )
    finally:
        services.close()

    # 1. `cyberrange settings list` runs without a running server
    listed = cli("settings", "list", environ=env)
    assert listed.code == EXIT_OK, listed.err
    list_body = listed.json()
    assert list_body["count"] == len(SETTINGS_CATALOG)
    assert list_body["overridden_env_vars"] == [
        {
            "effective_value": 45.0,
            "environment_value": 15.0,
            "key": "health_period_seconds",
            "variable": "CYBERRANGE_HEALTH_PERIOD_SECONDS",
        }
    ]
    assert boot_marker not in listed.out + listed.err
    assert conn_marker not in listed.out + listed.err

    # Filter by source=settings
    stored_only = cli("settings", "list", "--source", "settings", environ=env)
    assert stored_only.code == EXIT_OK
    assert [s["key"] for s in stored_only.json()["settings"]] == ["health_period_seconds"]

    # 2. `cyberrange settings get`
    got = cli("settings", "get", "health_period_seconds", environ=env)
    assert got.code == EXIT_OK
    assert got.json()["effective_value"] == 45.0 and got.json()["source"] == "settings"
    assert boot_marker not in got.out + got.err and conn_marker not in got.out + got.err

    got_secret = cli("settings", "get", "secret_values", environ=env)
    assert got_secret.code == EXIT_OK
    assert boot_marker not in got_secret.out + got_secret.err
    assert conn_marker not in got_secret.out + got_secret.err

    missing = cli("settings", "get", "unknown_key", environ=env)
    assert missing.code == EXIT_FAILED and missing.json()["error"]["code"] == "setting_not_found"

    # 3. `cyberrange health` reports overridden environment variables
    health = cli("health", environ=env)
    assert health.code == EXIT_OK, health.out + health.err
    h_body = health.json()
    assert h_body["overridden_env_vars"] == [
        {
            "effective_value": 45.0,
            "environment_value": 15.0,
            "key": "health_period_seconds",
            "variable": "CYBERRANGE_HEALTH_PERIOD_SECONDS",
        }
    ]
    override_check = next(c for c in h_body["checks"] if c["name"] == "settings_overrides")
    assert override_check["status"] == "warn"
    assert "CYBERRANGE_HEALTH_PERIOD_SECONDS" in override_check["detail"]
    assert boot_marker not in health.out + health.err
    assert conn_marker not in health.out + health.err

    # 4. `cyberrange settings unset` removes the stored value
    unset = cli("settings", "unset", "health_period_seconds", environ=env)
    assert unset.code == EXIT_OK
    assert unset.json()["had_stored_value"] is True
    assert unset.json()["effective_value"] == 15.0

    got_after = cli("settings", "get", "health_period_seconds", environ=env).json()
    assert got_after["effective_value"] == 15.0 and got_after["source"] == "environment"


def test_cli_settings_unset_recovers_deployment_stopped_by_invalid_stored_value(
    cli: Cli, tmp_path: Path
) -> None:
    data_dir = tmp_path / "broken-state"
    bad_marker = "INVALID-STORED-SECRET-VALUE-9001"
    store = SqliteSettingsStore(data_dir / "settings.db")
    try:
        store.seed_raw(
            "job_workers",
            (
                '{"key":"job_workers","value":99999,"revision":1,"change_id":"stg_000001",'
                '"updated_at":"2026-01-01T00:00:00Z","updated_by":"usr_admin"}'
            ),
        )
        store.seed_raw("probe_seed", "{corrupt " + bad_marker)
    finally:
        store.close()

    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(data_dir),
    }

    # Start-up fails closed naming the corrupt key first and never any value
    with pytest.raises(StoredSettingInvalidError) as err1:
        build_services(Settings.from_env(env), environ=env)
    assert err1.value.code == "stored_setting_invalid"
    assert err1.value.details["key"] == "probe_seed"
    assert bad_marker not in str(err1.value) and bad_marker not in repr(err1.value.details)

    # CLI health also fails with stored_setting_invalid without leaking values
    failed_health = cli("health", environ=env)
    assert failed_health.code == EXIT_FAILED
    assert failed_health.json()["error"]["code"] == "stored_setting_invalid"
    assert bad_marker not in failed_health.out + failed_health.err

    # Unset probe_seed; next start now hits out-of-range job_workers=99999 without echoing 99999
    rec1 = cli("settings", "unset", "probe_seed", "--data-dir", str(data_dir))
    assert rec1.code == EXIT_OK and rec1.json()["unset"] is True
    assert bad_marker not in rec1.out + rec1.err

    with pytest.raises(StoredSettingInvalidError) as err2:
        build_services(Settings.from_env(env), environ=env)
    assert err2.value.details["key"] == "job_workers"
    assert "99999" not in str(err2.value) and "99999" not in repr(err2.value.details)

    # Unset job_workers; next start and `cyberrange health` succeed cleanly!
    rec2 = cli("settings", "unset", "job_workers", "--data-dir", str(data_dir))
    assert rec2.code == EXIT_OK and rec2.json()["unset"] is True

    recovered = build_services(Settings.from_env(env), environ=env)
    try:
        assert recovered.settings.job_workers == 4
        assert recovered.settings.probe_seed == 11
    finally:
        recovered.close()

    assert cli("health", environ=env).code == EXIT_OK
