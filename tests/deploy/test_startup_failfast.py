"""T58 criterion 2: a missing or invalid setting stops start-up at once, with nothing created."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from .conftest import DEPLOY, ROOT

PASSWORD_VAR = "CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD"


def _good(data: Path, **extra: str) -> dict[str, str]:
    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(data),
        "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": "root",
        "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "acme",
        "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": "secret://bootstrap/admin",
        PASSWORD_VAR: "Correct-Horse-9-Battery",
    }
    env.update(extra)
    return env


def test_a_complete_configuration_passes_and_creates_nothing(
    entrypoint_module: ModuleType, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    settings = entrypoint_module.preflight(_good(data))
    assert settings.storage == "sqlite"
    assert not data.exists()  # preflight never creates anything


CASES = {
    "sqlite_without_data_dir": ({"CYBERRANGE_DATA_DIR": ""}, "needs data_dir"),
    "retired_identity": ({"CYBERRANGE_IDENTITY": "test_headers"}, "identity_setting_retired"),
    "bound_too_low": ({"CYBERRANGE_MAX_REQUEST_BYTES": "5"}, "max_request_bytes"),
    "not_a_number": ({"CYBERRANGE_JOB_EXECUTOR": "fork"}, "job_executor"),
    "bad_storage": ({"CYBERRANGE_STORAGE": "postgres"}, "storage"),
    "bad_assignment": ({"CYBERRANGE_BOOTSTRAP_ASSIGNMENTS": "just-a-name"}, "login:role:tenant"),
    "memory_storage": ({"CYBERRANGE_STORAGE": "memory"}, "durable storage"),
    "missing_inventory": ({"CYBERRANGE_INVENTORY_FILE": "/nonexistent/inv.yaml"}, "INVENTORY_FILE"),
    "unresolved_bootstrap_secret": ({PASSWORD_VAR: ""}, "CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD"),
    "no_administrator_configured": (
        {
            "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": "",
            "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "",
            "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": "",
        },
        "no platform administrator",
    ),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_preflight_refuses_and_leaves_no_artifacts(
    entrypoint_module: ModuleType, tmp_path: Path, name: str
) -> None:
    override, message = CASES[name]
    data = tmp_path / "data"
    with pytest.raises(entrypoint_module.PreflightError) as err:
        entrypoint_module.preflight(_good(data, **override))
    assert message in str(err.value)
    assert "Correct-Horse-9-Battery" not in str(err.value)
    assert not data.exists()


def test_an_unwritable_data_directory_is_refused(
    entrypoint_module: ModuleType, tmp_path: Path
) -> None:
    locked = tmp_path / "ro"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        if os.access(locked, os.W_OK):
            pytest.skip("running as a user that ignores directory permissions")
        with pytest.raises(entrypoint_module.PreflightError, match="not writable"):
            entrypoint_module.preflight(_good(locked / "data"))
    finally:
        locked.chmod(0o700)


def test_an_existing_installation_does_not_need_the_bootstrap_password_again(
    entrypoint_module: ModuleType, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "users.db").write_bytes(b"")
    env = _good(data, **{PASSWORD_VAR: ""})
    assert entrypoint_module.preflight(env).data_dir == data


def test_the_entrypoint_process_exits_78_with_one_clear_line_and_no_state(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    env = {
        **os.environ,
        **_good(data),
        "CYBERRANGE_IDENTITY": "test_headers",
        "PYTHONPATH": str(ROOT / "src"),
    }
    done = subprocess.run(
        [sys.executable, str(DEPLOY / "entrypoint.py"), "true"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 78
    assert done.stdout == ""
    assert done.stderr.count("\n") == 1 and "identity_setting_retired" in done.stderr
    assert not data.exists()
