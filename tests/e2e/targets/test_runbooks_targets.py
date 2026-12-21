"""T66 acceptance criterion 5: runbooks for daily health check, stuck instance, orphan
clean-up, credential rotation, and backup and restore exist, and their extracted command
snippets execute in dry-run mode with zero failures."""

from __future__ import annotations

import io
import json
import re
import shlex
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import ProbeResult, ProbeTarget
from cyberrange.api import Services, Settings, build_services
from cyberrange.cli import EXIT_OK, main
from cyberrange.connections import ConnectionScope, secret_variable
from cyberrange.connections.secrets import tenant_segment
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    HealthStatus,
    PlatformRole,
    Principal,
    Role,
    SecretRef,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.instances import LaunchRequest
from cyberrange.platform_settings import SqliteSettingsStore, StoredSettingInvalidError
from cyberrange.scenarios import Caller

from .harness import BIG_QUOTA, _esxi_inventory_with_access_pool

ROOT = Path(__file__).resolve().parents[3]
RUNBOOKS_DIR = ROOT / "docs" / "runbooks"
OPENAPI = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
TENANT = "tenant-a"
FENCE_RE = re.compile(r"^```(?:bash|sh)\n(.*?)^```", re.S | re.M)

TARGET_RUNBOOKS = (
    "daily-health-check.md",
    "stuck-instance.md",
    "orphan-cleanup.md",
    "credential-rotation.md",
    "backup-and-restore.md",
    "bad-stored-setting.md",
    "vcenter-monitoring.md",
)


def _logical_lines(block: str) -> list[str]:
    lines: list[str] = []
    pending = ""
    for raw in block.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        joined = (pending + line).strip()
        pending = ""
        if joined and not joined.startswith("#"):
            lines.append(joined)
    return lines


def _extract_snippets(prefix: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name in TARGET_RUNBOOKS:
        text = (RUNBOOKS_DIR / name).read_text(encoding="utf-8")
        for block in FENCE_RE.findall(text):
            for line in _logical_lines(block):
                if line.split()[0] == prefix:
                    found.append((name, line))
    return found


class _BorrowedServices:
    """Keep a seeded deployment open across multiple CLI invocations in one dry-run test."""

    def __init__(self, services: Services) -> None:
        self._services = services

    def __getattr__(self, attr: str) -> Any:
        return (lambda: None) if attr == "close" else getattr(self._services, attr)


def test_required_target_runbooks_exist_and_are_indexed() -> None:
    readme = (RUNBOOKS_DIR / "README.md").read_text(encoding="utf-8")
    for name in TARGET_RUNBOOKS:
        path = RUNBOOKS_DIR / name
        assert path.is_file(), f"missing required runbook {name}"
        assert f"({name})" in readme, f"{name} is not linked from docs/runbooks/README.md"

    # T57 Finding 3 is documented in `docs/runbooks/iac.md`.
    iac_doc = (RUNBOOKS_DIR / "iac.md").read_text(encoding="utf-8")
    assert "plan_unreadable" in iac_doc
    assert "uplink_not_approved" in iac_doc
    assert "route_not_approved" in iac_doc

    # T86 c5: Revision 3 vCenter monitoring runbook enforces D21 vocabulary and links rotation.
    vc_mon_doc = (RUNBOOKS_DIR / "vcenter-monitoring.md").read_text(encoding="utf-8")
    assert "virtualization platform" in vc_mon_doc.lower()
    assert "(credential-rotation.md)" in vc_mon_doc
    assert "System.Anonymous" in vc_mon_doc and "System.View" in vc_mon_doc
    assert "System.Read" in vc_mon_doc

    bad_setting_doc = (RUNBOOKS_DIR / "bad-stored-setting.md").read_text(encoding="utf-8")
    assert "stored_setting_invalid" in bad_setting_doc
    assert "cyberrange settings unset" in bad_setting_doc

    assert len(_extract_snippets("cyberrange")) >= 22
    assert len(_extract_snippets("curl")) >= 28


@pytest.mark.parametrize(
    ("runbook_name", "cli_line"),
    _extract_snippets("cyberrange"),
    ids=[f"{name}:{line[:55]}" for name, line in _extract_snippets("cyberrange")],
)
def test_target_runbook_cli_snippets_execute_in_dry_run_mode(
    runbook_name: str, cli_line: str, tmp_path: Path
) -> None:
    seg = tenant_segment(TENANT)
    cred_ref = SecretRef(ref=f"secret://tenants/{seg}/vc")
    env = {
        secret_variable(cred_ref, 1): "RunbookDryRun-V1-Secret!",
        secret_variable(cred_ref, 2): "RunbookDryRun-V2-Secret!",
    }
    clock = FixedClock(DEFAULT_EPOCH)
    services = build_services(
        Settings(
            job_executor="inline",
            inventory_file=_esxi_inventory_with_access_pool(tmp_path),
            tenant_quotas={TENANT: BIG_QUOTA},
        ),
        clock=clock,
        ids=SequentialIdFactory(),
        environ=env,
    )
    try:
        admin = Principal(
            id="usr_ops",
            tenant=TENANT,
            roles=(
                PlatformRole.PLATFORM_ADMIN,
                Role.TENANT_ADMIN,
                Role.RANGE_OPERATOR,
                Role.TRAINER,
            ),
        )
        caller = Caller(id="usr_ops", tenant=TENANT, administrator=True)
        scn = services.scenarios.create_from_template(
            caller, template_id="inline-dut", title="Runbook Dry-Run Scenario"
        )
        services.scenarios.submit(caller, scn.id)
        services.scenarios.approve(caller, scn.id)
        start = clock.now() + timedelta(minutes=10)
        ticket = services.instances.launch(
            admin,
            LaunchRequest(
                scenario_id=scn.id,
                window=TimeWindow(start=start, end=start + timedelta(hours=2)),
            ),
        )
        services.instances.run_launch(TENANT, ticket.instance.id, actor=admin.id)

        class _DryRunVcenterProber:
            def probe(self, target: ProbeTarget, *, timeout_seconds: float) -> ProbeResult:
                del target, timeout_seconds
                return ProbeResult(
                    status=HealthStatus.HEALTHY,
                    reason="ok",
                    latency_ms=1,
                    observed_at=clock.now(),
                )

        services.connections.register_probe("vcenter", _DryRunVcenterProber())  # type: ignore[arg-type]
        conn = services.connections.create(
            admin,
            name="runbook-vc",
            connection_type="vcenter",
            scope=ConnectionScope.TENANT,
            endpoint="vc.runbook.internal:443",
            settings={"username": "svc-vc"},
            credential=str(cred_ref),
        )

        stand_ins = {
            "TENANT": TENANT,
            "INSTANCE_ID": ticket.instance.id,
            "CONNECTION_ID": conn.id,
            "SETTING_KEY": "job_workers",
            "DATA_DIR": str(tmp_path / "offline-settings"),
        }
        rendered = re.sub(
            r"\$(?:\{(\w+)\}|(\w+))",
            lambda m: stand_ins[m.group(1) or m.group(2)],
            cli_line,
        )
        argv = shlex.split(rendered)
        assert argv[0] == "cyberrange", (runbook_name, cli_line)
        out, err = io.StringIO(), io.StringIO()
        code = main(
            argv[1:],
            stdout=out,
            stderr=err,
            environ=env,
            services_factory=lambda _env: _BorrowedServices(services),  # type: ignore[arg-type,return-value]
        )
        assert code == EXIT_OK, (
            f"{runbook_name}: `{cli_line}` exited {code}\n"
            f"stdout={out.getvalue()}\nstderr={err.getvalue()}"
        )
        parsed = json.loads(out.getvalue())
        assert "RunbookDryRun-V1-Secret!" not in out.getvalue() + err.getvalue()
        assert "RunbookDryRun-V2-Secret!" not in out.getvalue() + err.getvalue()
        assert isinstance(parsed, dict)
    finally:
        services.close()


@pytest.mark.parametrize(
    ("runbook_name", "curl_line"),
    _extract_snippets("curl"),
    ids=[f"{name}:{line[:55]}" for name, line in _extract_snippets("curl")],
)
def test_target_runbook_curl_snippets_match_openapi_routes(
    runbook_name: str, curl_line: str
) -> None:
    tokens = shlex.split(curl_line)
    method, url, body = "GET", None, None
    it = iter(range(len(tokens)))
    for idx in it:
        tok = tokens[idx]
        if tok in ("-X", "--request"):
            method = tokens[idx + 1].upper()
            next(it)
        elif tok in ("-d", "--data"):
            body = tokens[idx + 1]
            next(it)
        elif tok in ("-H", "-o"):
            next(it)
        elif tok.startswith("$API") or "$API/" in tok:
            url = tok
    assert url is not None, f"{runbook_name}: missing $API URL in {curl_line}"
    route_path = re.sub(r"\$\{?\w+\}?", "ID", url.split("$API", 1)[1].split("?", 1)[0])
    matched = False
    for oa_path, methods in OPENAPI["paths"].items():
        pat = re.compile(
            "^" + re.sub(r"\{[^}]+\}", r"[^/]+", oa_path.removeprefix("/api/v1")) + "$"
        )
        if method.lower() in methods and pat.match(route_path):
            matched = True
            break
    assert matched, f"{runbook_name}: {method} {route_path} is not in docs/openapi.json"
    if body is not None:
        json.loads(body)


def test_backup_and_restore_runbook_roundtrip_on_sqlite_deployment(tmp_path: Path) -> None:
    """Dry-run execution of the SQLite online backup + restore + post-restore `cyberrange health`
    verification documented in `docs/runbooks/backup-and-restore.md`."""
    live_dir = tmp_path / "live_data"
    backup_stage = tmp_path / "backup_stage" / "db"
    restore_dir = tmp_path / "restored_data"
    live_dir.mkdir(parents=True)
    backup_stage.mkdir(parents=True)
    restore_dir.mkdir(parents=True)

    services = build_services(
        Settings(
            storage="sqlite",
            data_dir=live_dir,
            job_executor="inline",
            tenant_quotas={TENANT: BIG_QUOTA},
        ),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    try:
        caller = Caller(id="usr_sre", tenant=TENANT, administrator=True)
        scn = services.scenarios.create_from_template(
            caller, template_id="inline-dut", title="Persisted Before Backup"
        )
        scn_id = scn.id
    finally:
        services.close()

    # Step 2 of `backup-and-restore.md`: online SQLite `.backup` of every `*.db`.
    db_files = sorted(live_dir.glob("*.db"))
    assert db_files, "expected sqlite database files in data_dir"
    for src_db in db_files:
        dst_db = backup_stage / src_db.name
        with sqlite3.connect(src_db) as src_conn, sqlite3.connect(dst_db) as dst_conn:
            src_conn.backup(dst_conn)

    # Step 3 of `backup-and-restore.md`: restore `*.db` into a clean data directory.
    for backed_db in sorted(backup_stage.glob("*.db")):
        shutil.copy2(backed_db, restore_dir / backed_db.name)

    # Step 4 of `backup-and-restore.md`: verify `cyberrange health` and `scenarios list`.
    restore_env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(restore_dir),
    }
    h_out, h_err = io.StringIO(), io.StringIO()
    h_code = main(["health"], stdout=h_out, stderr=h_err, environ=restore_env)
    assert h_code == EXIT_OK, h_out.getvalue() + h_err.getvalue()
    health_doc = json.loads(h_out.getvalue())
    assert health_doc["healthy"] is True
    assert any(c["name"] == "audit_chain" and c["status"] == "ok" for c in health_doc["checks"])

    s_out, s_err = io.StringIO(), io.StringIO()
    s_code = main(
        ["scenarios", "list", "--tenant", TENANT],
        stdout=s_out,
        stderr=s_err,
        environ=restore_env,
    )
    assert s_code == EXIT_OK, s_out.getvalue() + s_err.getvalue()
    listed = json.loads(s_out.getvalue())
    assert [s["id"] for s in listed["scenarios"]] == [scn_id]


def test_bad_stored_setting_runbook_offline_recovery_on_sqlite_deployment(
    tmp_path: Path,
) -> None:
    """Dry-run execution of the offline ``cyberrange settings unset`` recovery documented in
    ``docs/runbooks/bad-stored-setting.md`` against a SQLite deployment halted by an invalid
    stored setting."""
    data_dir = tmp_path / "halted_data"
    data_dir.mkdir(parents=True)
    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(data_dir),
    }

    store = SqliteSettingsStore(data_dir / "settings.db")
    try:
        store.seed_raw(
            "job_workers",
            (
                '{"key":"job_workers","value":99999,"revision":1,"change_id":"stg_000001",'
                '"updated_at":"2026-01-01T00:00:00Z","updated_by":"usr_admin"}'
            ),
        )
    finally:
        store.close()

    # Step 1 of `bad-stored-setting.md`: start-up and `cyberrange health` fail closed naming key
    # (`job_workers`) without echoing the bad value (`99999`).
    with pytest.raises(StoredSettingInvalidError) as exc_info:
        build_services(Settings.from_env(env), environ=env)
    assert exc_info.value.code == "stored_setting_invalid"
    assert exc_info.value.details["key"] == "job_workers"
    assert "99999" not in str(exc_info.value)

    h_fail_out, h_fail_err = io.StringIO(), io.StringIO()
    h_fail_code = main(["health"], stdout=h_fail_out, stderr=h_fail_err, environ=env)
    assert h_fail_code != EXIT_OK
    assert json.loads(h_fail_out.getvalue())["error"]["code"] == "stored_setting_invalid"
    assert "99999" not in h_fail_out.getvalue() + h_fail_err.getvalue()

    # Step 2 of `bad-stored-setting.md`: offline `cyberrange settings unset job_workers`.
    u_out, u_err = io.StringIO(), io.StringIO()
    u_code = main(
        ["settings", "unset", "job_workers", "--data-dir", str(data_dir)],
        stdout=u_out,
        stderr=u_err,
        environ=env,
    )
    assert u_code == EXIT_OK, u_out.getvalue() + u_err.getvalue()
    unset_doc = json.loads(u_out.getvalue())
    assert unset_doc["unset"] is True and unset_doc["effective_value"] == 4

    # Step 3 of `bad-stored-setting.md`: `cyberrange health` and `settings list` succeed cleanly.
    h_ok_out, h_ok_err = io.StringIO(), io.StringIO()
    assert main(["health"], stdout=h_ok_out, stderr=h_ok_err, environ=env) == EXIT_OK
    health_doc = json.loads(h_ok_out.getvalue())
    assert health_doc["healthy"] is True
    assert any(c["name"] == "audit_chain" and c["status"] == "ok" for c in health_doc["checks"])

    l_out, l_err = io.StringIO(), io.StringIO()
    assert (
        main(["settings", "list", "--source", "settings"], stdout=l_out, stderr=l_err, environ=env)
        == EXIT_OK
    )
    assert json.loads(l_out.getvalue())["settings"] == []
