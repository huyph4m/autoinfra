"""The ``cyberrange`` operator CLI (T18 acceptance 3): every command has a success and a
failure exit-code test; ``scenario run`` produces a verifiable evidence package on disk."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from cyberrange.cli import EXIT_FAILED, EXIT_OK, EXIT_USAGE, build_parser, main
from cyberrange.evidence import verify_package_dir, verify_package_zip

from .conftest import Cli, Deployment, write_topology

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------------------ validate


def test_validate_accepts_a_good_topology(cli: Cli, tmp_path: Path) -> None:
    result = cli("validate", str(write_topology(tmp_path)))
    assert result.code == EXIT_OK
    body = result.json()
    assert body["ok"] is True and body["error_count"] == 0
    assert body["topology_hash"].startswith("sha256:")
    assert "valid" in result.err


def test_validate_reports_every_error_with_exit_1(cli: Cli, tmp_path: Path) -> None:
    path = write_topology(tmp_path)
    data = yaml.safe_load(path.read_text())
    subnets = [link for link in data["links"] if link.get("subnet")]
    subnets[1]["subnet"] = subnets[0]["subnet"]
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = cli("validate", str(path))
    assert result.code == EXIT_FAILED
    body = result.json()
    assert body["ok"] is False and body["error_count"] >= 1
    assert {d["code"] for d in body["diagnostics"]} & {"address_outside_subnet"}
    assert "INVALID" in result.err


def test_validate_rejects_a_malformed_document_with_exit_1(cli: Cli, tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("name: x\nnodes: [{id: a}, {id: a}]\n", encoding="utf-8")
    result = cli("validate", str(path))
    assert result.code == EXIT_FAILED
    assert result.json()["error"]["code"]


def test_validate_missing_file_is_a_usage_error(cli: Cli, tmp_path: Path) -> None:
    result = cli("validate", str(tmp_path / "absent.yaml"))
    assert result.code == EXIT_USAGE and "cannot read" in result.err and result.out == ""


# ---------------------------------------------------------------------------------- diff


def test_diff_of_identical_documents_is_empty(cli: Cli, tmp_path: Path) -> None:
    a = write_topology(tmp_path, "a.yaml")
    result = cli("diff", str(a), str(a), "--exit-code")
    assert result.code == EXIT_OK and result.json()["empty"] is True


def test_diff_lists_changes_and_can_signal_them_by_exit_code(cli: Cli, tmp_path: Path) -> None:
    a = write_topology(tmp_path, "a.yaml")
    b = write_topology(tmp_path, "b.yaml", with_endpoint=True)
    plain = cli("diff", str(a), str(b))
    assert plain.code == EXIT_OK
    body = plain.json()
    assert body["empty"] is False and body["changes"] and body["old_hash"] != body["new_hash"]
    assert sum(body["summary"].values()) == len(body["changes"])
    flagged = cli("diff", str(a), str(b), "--exit-code")
    assert flagged.code == EXIT_FAILED


def test_diff_with_an_unreadable_side_is_a_usage_error(cli: Cli, tmp_path: Path) -> None:
    a = write_topology(tmp_path, "a.yaml")
    assert cli("diff", str(a), str(tmp_path / "nope.yaml")).code == EXIT_USAGE


# -------------------------------------------------------------------------------- template


def test_template_list_names_every_shipped_template(cli: Cli) -> None:
    result = cli("template", "list")
    assert result.code == EXIT_OK
    ids = {t["id"] for t in result.json()["templates"]}
    assert {"inline-dut", "passive-ids", "database-firewall", "edr", "trainee-sandbox"} <= ids


def test_template_instantiate_writes_a_valid_document(cli: Cli, tmp_path: Path) -> None:
    target = tmp_path / "out.yaml"
    result = cli(
        "template", "instantiate", "inline-dut", "--var", "with_endpoint=true", "-o", str(target)
    )
    assert result.code == EXIT_OK
    assert cli("validate", str(target)).code == EXIT_OK
    assert any(n["role"] == "endpoint" for n in yaml.safe_load(target.read_text())["nodes"])


def test_template_instantiate_prints_yaml_without_output_flag(cli: Cli) -> None:
    result = cli("template", "instantiate", "passive-ids")
    assert result.code == EXIT_OK
    assert yaml.safe_load(result.out)["tenant"] == "tenant-a"


def test_template_instantiate_failures(cli: Cli) -> None:
    unknown = cli("template", "instantiate", "no-such-template")
    assert unknown.code == EXIT_FAILED and unknown.json()["error"]["code"]
    bad_var = cli("template", "instantiate", "inline-dut", "--var", "no_such_variable=1")
    assert bad_var.code == EXIT_FAILED
    malformed = cli("template", "instantiate", "inline-dut", "--var", "novalue")
    assert malformed.code == EXIT_USAGE
    twice = cli("template", "instantiate", "inline-dut", "--var", "a=1", "--var", "a=2")
    assert twice.code == EXIT_USAGE


# ------------------------------------------------------------------------------- compile


def test_compile_is_a_dry_run_that_provisions_nothing(
    cli: Cli, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cyberrange.cli as module

    built: list[Any] = []
    real = module.build_services

    def spy(*args: Any, **kwargs: Any) -> Any:
        services = real(*args, **kwargs)
        built.append(services)
        return services

    monkeypatch.setattr(module, "build_services", spy)
    result = cli("compile", str(write_topology(tmp_path)), "--dry-run")
    assert result.code == EXIT_OK
    body = result.json()
    assert body["compiled"] is True and body["dry_run"] is True
    assert body["plan_hash"].startswith("sha256:") and body["steps"] and body["teardown_steps"]
    assert {s["operation"] for s in body["steps"]} >= {"compute.vm.clone", "network.segment.create"}
    assert body["connectivity"]["allowed"] and body["allocations"]
    (services,) = built
    assert services.provider.inventory() == (), "no adapter was called"
    assert not services.workflow_store.list_ranges(), "no range was created"


def test_compile_is_deterministic(cli: Cli, tmp_path: Path) -> None:
    path = str(write_topology(tmp_path))
    assert cli("compile", path).json() == cli("compile", path).json()


def test_compile_refuses_an_invalid_topology_with_exit_1(cli: Cli, tmp_path: Path) -> None:
    path = write_topology(tmp_path)
    data = yaml.safe_load(path.read_text())
    next(n for n in data["nodes"] if n.get("image"))["image"] = {
        "name": "unapproved-image",
        "version": "9.9",
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = cli("compile", str(path))
    assert result.code == EXIT_FAILED and result.json()["compiled"] is False


def test_compile_missing_file_is_a_usage_error(cli: Cli, tmp_path: Path) -> None:
    assert cli("compile", str(tmp_path / "absent.yaml")).code == EXIT_USAGE


# ------------------------------------------------------------------------------ scenario


def test_scenario_run_produces_a_verifiable_evidence_package(cli: Cli, tmp_path: Path) -> None:
    out = tmp_path / "run"
    result = cli("scenario", "run", "--out", str(out))
    assert result.code == EXIT_OK, result.out + result.err
    body = result.json()
    assert body["ok"] is True and body["validity"] == "valid" and body["run_state"] == "closed"
    assert body["teardown_clean"] is True and body["teardown_state"] == "archived"
    assert body["audit_chain_ok"] is True
    assert body["steps"] == ["validated", "compiled", "provisioned", "resolved", "run", "torn_down"]
    # the package is on disk and verifies, as a directory and as an archive
    package_dir, archive = Path(body["package_dir"]), Path(body["package_zip"])
    assert package_dir.is_dir() and archive.is_file()
    assert verify_package_dir(package_dir).ok and verify_package_zip(archive).ok
    assert "scorecard.json" in {p.name for p in (package_dir / "artifacts").iterdir()}
    # ... and `cyberrange verify` agrees, from the command line
    assert cli("verify", str(package_dir)).code == EXIT_OK
    assert cli("verify", str(archive)).code == EXIT_OK


def test_scenario_run_is_reproducible(cli: Cli, tmp_path: Path) -> None:
    first = cli("scenario", "run", "--out", str(tmp_path / "a")).json()
    second = cli("scenario", "run", "--out", str(tmp_path / "b")).json()
    assert first["package_digest"] == second["package_digest"]
    different = cli("scenario", "run", "--out", str(tmp_path / "c"), "--seed", "99").json()
    assert different["ok"] is True


def test_scenario_run_other_templates_and_cases(cli: Cli, tmp_path: Path) -> None:
    ids = cli(
        "scenario", "run", "--template", "passive-ids", "--test-case", "tcs_idsBaselineVisibility",
        "--out", str(tmp_path / "ids"),
    )  # fmt: skip
    assert ids.code == EXIT_OK, ids.out + ids.err
    edr = cli(
        "scenario", "run", "--template", "edr", "--test-case", "tcs_edrDiscovery",
        "--out", str(tmp_path / "edr"),
    )  # fmt: skip
    assert edr.code == EXIT_OK, edr.out + edr.err


def test_scenario_run_with_an_incompatible_case_fails_and_leaves_nothing(
    cli: Cli, tmp_path: Path
) -> None:
    result = cli(
        "scenario", "run", "--test-case", "tcs_dbfwBaselineSql", "--out", str(tmp_path / "x")
    )
    assert result.code == EXIT_FAILED
    body = result.json()
    assert body["ok"] is False and body["stage"] == "resolve"
    assert "rejected" in body["reason"] and body["teardown_state"] == "archived"
    assert not (tmp_path / "x" / "evidence").exists(), "no evidence package without a run"


def test_scenario_run_with_an_unknown_case_is_a_platform_error(cli: Cli, tmp_path: Path) -> None:
    result = cli("scenario", "run", "--test-case", "tcs_noSuchCase", "--out", str(tmp_path / "x"))
    assert result.code == EXIT_FAILED and result.json()["error"]["code"]


def test_scenario_run_usage_errors(cli: Cli, tmp_path: Path) -> None:
    out = str(tmp_path / "x")
    assert cli("scenario", "run", "--out", out, "--start", "yesterday").code == EXIT_USAGE
    assert cli("scenario", "run", "--out", out, "--start", "2026-01-01T00:00:00").code == EXIT_USAGE
    blocked = tmp_path / "file"
    blocked.write_text("x")
    assert cli("scenario", "run", "--out", str(blocked / "sub")).code == EXIT_USAGE


def test_scenario_run_refuses_to_overwrite_existing_evidence(cli: Cli, tmp_path: Path) -> None:
    out = str(tmp_path / "x")
    assert cli("scenario", "run", "--out", out).code == EXIT_OK
    again = cli("scenario", "run", "--out", out)
    assert again.code == EXIT_FAILED
    assert again.json()["error"]["code"] in ("evidence_dir_exists", "evidence_archive_exists")


# --------------------------------------------------------------------------------- verify


@pytest.fixture
def package(cli: Cli, tmp_path: Path) -> dict[str, Path]:
    body = cli("scenario", "run", "--out", str(tmp_path / "pkg")).json()
    return {"dir": Path(body["package_dir"]), "zip": Path(body["package_zip"])}


def test_verify_detects_a_tampered_artifact(cli: Cli, package: dict[str, Path]) -> None:
    target = package["dir"] / "artifacts" / "scorecard.json"
    target.write_bytes(target.read_bytes() + b" ")
    result = cli("verify", str(package["dir"]))
    assert result.code == EXIT_FAILED
    assert result.json()["problems"] == ["altered:scorecard.json"]


def test_verify_detects_a_removed_artifact_and_a_tampered_archive(
    cli: Cli, package: dict[str, Path], tmp_path: Path
) -> None:
    (package["dir"] / "artifacts" / "run_manifest.json").unlink()
    assert cli("verify", str(package["dir"])).json()["problems"] == ["missing:run_manifest.json"]
    forged = tmp_path / "forged.zip"
    with zipfile.ZipFile(package["zip"]) as zin, zipfile.ZipFile(forged, "w") as zout:
        for name in zin.namelist():
            data = zin.read(name)
            zout.writestr(name, data + b"x" if name.endswith("telemetry.flow.json") else data)
    assert cli("verify", str(forged)).code == EXIT_FAILED


def test_verify_reports_a_truncated_archive_as_failed(
    cli: Cli, package: dict[str, Path], tmp_path: Path
) -> None:
    data = package["zip"].read_bytes()
    cut = tmp_path / "cut.zip"
    cut.write_bytes(data[: len(data) // 2])
    result = cli("verify", str(cut))
    assert result.code == EXIT_FAILED and result.json()["problems"] == ["archive_unreadable"]


def test_verify_input_exit_codes_follow_the_one_rule(cli: Cli, tmp_path: Path) -> None:
    """Missing input: 2. Readable but not a package: 1 (as a malformed topology is for
    ``validate``), reported as a failed verification, never a pass."""
    assert cli("verify", str(tmp_path / "absent")).code == EXIT_USAGE
    empty = tmp_path / "empty"
    empty.mkdir()
    result = cli("verify", str(empty))
    assert result.code == EXIT_FAILED and result.json()["problems"] == ["package_not_found"]
    zero = tmp_path / "empty.zip"
    with zipfile.ZipFile(zero, "w"):
        pass
    assert cli("verify", str(zero)).code == EXIT_FAILED
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"not a zip")
    assert cli("verify", str(junk)).code == EXIT_FAILED


# ---------------------------------------------------------------------------- health, reconcile


def test_health_of_a_clean_deployment_is_healthy(cli: Cli, deployment: Deployment) -> None:
    result = cli("health", services_factory=deployment.factory)
    assert result.code == EXIT_OK, result.out
    body = result.json()
    assert body["healthy"] is True and body["failed"] == []
    names = {c["name"] for c in body["checks"]}
    assert {"policy", "inventory", "audit_chain", "orphans", "reservation_expiry"} <= names
    assert any(n.startswith("adapter:mock-1:") for n in names)
    assert body["not_checked"], "what the CLI cannot see is said out loud"
    storage = next(c for c in body["checks"] if c["name"] == "storage")
    assert storage["status"] == "warn" and "CYBERRANGE_STORAGE=sqlite" in storage["detail"]


def test_health_fails_on_a_reservation_held_past_its_expiry(
    cli: Cli, deployment: Deployment
) -> None:
    reservation_id = deployment.compile_and_hold()
    from datetime import timedelta

    deployment.clock.set(deployment.clock.now() + timedelta(days=10))
    result = cli("health", services_factory=deployment.factory)
    assert result.code == EXIT_FAILED
    body = result.json()
    assert "reservation_expiry" in body["failed"]
    detail = next(c["detail"] for c in body["checks"] if c["name"] == "reservation_expiry")
    assert reservation_id in detail


def test_health_fails_on_an_orphaned_resource(cli: Cli, deployment: Deployment) -> None:
    deployment.services.sites["mock-1"].backend.add(  # type: ignore[attr-defined]
        kind="vm", name="stray", reservation_id="res_999999", tenant="tenant-a"
    )
    result = cli("health", services_factory=deployment.factory)
    assert result.code == EXIT_FAILED and "orphans" in result.json()["failed"]


def test_reconcile_reports_orphans_and_never_deletes(cli: Cli, deployment: Deployment) -> None:
    backend: Any = deployment.services.sites["mock-1"].backend
    assert cli("reconcile", services_factory=deployment.factory).code == EXIT_OK
    stray = backend.add(kind="vm", name="stray", reservation_id="res_999999", tenant="tenant-a")
    before = backend.inventory()
    result = cli("reconcile", services_factory=deployment.factory)
    assert result.code == EXIT_FAILED
    (site,) = result.json()["sites"]
    assert [o["resource_id"] for o in site["orphans"]] == [stray.id]
    assert backend.inventory() == before, "reconcile is read-only"
    assert "nothing was changed" in result.err


def test_reconcile_and_health_are_clean_for_an_active_range_and_after_its_teardown(
    cli: Cli, deployment: Deployment
) -> None:
    range_id = deployment.provision()
    for command in ("reconcile", "health"):
        live = cli(command, services_factory=deployment.factory)
        assert live.code == EXIT_OK, live.out
    body = cli("reconcile", services_factory=deployment.factory).json()
    assert body["sites"][0]["matched"] > 0 and body["sites"][0]["ranges"][0]["state"] == "active"
    torn = deployment.services.lifecycle.teardown(range_id, actor="op")
    assert torn.state.value == "archived"
    for command in ("reconcile", "health"):
        done = cli(command, services_factory=deployment.factory)
        assert done.code == EXIT_OK, done.out
    assert cli("reconcile", services_factory=deployment.factory).json()["sites"][0]["ranges"] == [
        {"range_id": range_id, "state": "archived"}
    ]


def test_health_and_reconcile_read_a_sqlite_deployment_from_flags(cli: Cli, tmp_path: Path) -> None:
    """The default factory builds the API composition from the environment and flags."""
    data = tmp_path / "state"
    for command in ("health", "reconcile"):
        result = cli(command, "--data-dir", str(data))
        assert result.code == EXIT_OK, result.out
        if command == "health":
            storage = next(c for c in result.json()["checks"] if c["name"] == "storage")
            assert storage["status"] == "ok"
    assert (data / "audit.db").is_file(), "the sqlite deployment was opened from --data-dir"


def test_a_bad_inventory_is_a_platform_error(cli: Cli, tmp_path: Path) -> None:
    bad = tmp_path / "inventory.yaml"
    bad.write_text("sites: []\n", encoding="utf-8")
    result = cli("health", "--inventory", str(bad))
    assert result.code == EXIT_FAILED and result.json()["error"]["code"]


# ------------------------------------------------------------------------------------ serve


def test_serve_runs_uvicorn_with_the_app_factory_and_binds_nothing_in_tests(
    cli: Cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    result = cli("serve", "--host", "127.0.0.1", "--port", "9123")
    assert result.code == EXIT_OK
    ((args, kwargs),) = calls
    assert args == ("cyberrange.api:create_app",)
    assert kwargs["factory"] is True and kwargs["host"] == "127.0.0.1" and kwargs["port"] == 9123


def test_serve_defaults_to_loopback(cli: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: seen.append(k))
    assert cli("serve").code == EXIT_OK
    assert seen[0]["host"] == "127.0.0.1" and seen[0]["port"] == 8000


# ------------------------------------------------------------------------------- the entry point


def test_no_command_and_bad_flags_exit_2() -> None:
    for argv in ([], ["nope"], ["validate"], ["scenario", "run"]):
        with pytest.raises(SystemExit) as raised:
            main(argv)
        assert raised.value.code == 2


def test_the_module_runs_as_a_process_and_propagates_the_exit_code(tmp_path: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    ok = subprocess.run(
        [sys.executable, "-m", "cyberrange.cli", "template", "list"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0 and json.loads(ok.stdout)["count"] >= 5
    missing = subprocess.run(
        [sys.executable, "-m", "cyberrange.cli", "verify", str(tmp_path / "absent")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 2


def test_the_console_script_points_at_main() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'cyberrange = "cyberrange.cli:main"' in text
    assert callable(main) and build_parser().prog == "cyberrange"
