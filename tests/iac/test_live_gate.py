"""AC8 (default side): live engines are opt-in, configured explicitly and absent by default."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from cyberrange.iac import EngineUnavailableError, LiveEngineDisabledError
from cyberrange.iac.live import (
    ENV_BINARY,
    ENV_CONNECTIONS,
    ENV_STATE_DIR,
    ENV_WORKDIR_ROOT,
    LIVE_FLAG,
    LiveSettings,
)
from cyberrange.iac.testing import make_env

GOOD = {
    LIVE_FLAG: "1",
    ENV_BINARY["opentofu"]: "/opt/engines/tofu",
    "CYBERRANGE_IAC_OPENTOFU_SHA256": "a" * 64,
    ENV_CONNECTIONS: "con_000001, con_000002",
    ENV_WORKDIR_ROOT: "/var/lib/cyberrange/iac/work",
    ENV_STATE_DIR: "/var/lib/cyberrange/iac/state",
}


def test_live_settings_refuse_without_the_explicit_flag() -> None:
    with pytest.raises(LiveEngineDisabledError) as exc:
        LiveSettings.from_environment({})
    assert exc.value.code == "live_engine_disabled"
    for value in ("", "0", "true", "yes"):
        with pytest.raises(LiveEngineDisabledError):
            LiveSettings.from_environment({**GOOD, LIVE_FLAG: value})


def test_live_settings_read_a_complete_configuration() -> None:
    settings = LiveSettings.from_environment(GOOD)
    assert sorted(settings.binaries) == ["opentofu"]
    assert settings.binaries["opentofu"].version_prefix == "1.8."
    assert settings.allowed_connections == {"con_000001", "con_000002"}
    assert settings.provider_mirror is None


def test_live_settings_require_a_sha_pin_for_every_configured_binary() -> None:
    without = {k: v for k, v in GOOD.items() if k != "CYBERRANGE_IAC_OPENTOFU_SHA256"}
    with pytest.raises(LiveEngineDisabledError) as exc:
        LiveSettings.from_environment(without)
    assert exc.value.details["variable"] == "CYBERRANGE_IAC_OPENTOFU_SHA256"
    with pytest.raises(LiveEngineDisabledError):
        LiveSettings.from_environment({**GOOD, "CYBERRANGE_IAC_OPENTOFU_SHA256": ""})


@pytest.mark.parametrize(
    "broken",
    [
        {ENV_BINARY["opentofu"]: "tofu"},  # not absolute
        {ENV_BINARY["opentofu"]: ""},  # no binary at all
        {"CYBERRANGE_IAC_OPENTOFU_SHA256": "xyz"},
        {ENV_CONNECTIONS: ""},
        {ENV_CONNECTIONS: "not-an-id"},
        {ENV_WORKDIR_ROOT: "relative/path"},
        {ENV_STATE_DIR: ""},
    ],
)
def test_live_settings_fail_closed_on_anything_missing_or_malformed(broken: dict[str, str]) -> None:
    with pytest.raises(LiveEngineDisabledError):
        LiveSettings.from_environment({**GOOD, **broken})


def test_the_default_environment_has_no_live_engine(tmp_path: Path) -> None:
    env = make_env(workdir_root=tmp_path / "w")
    assert [e.live for e in env.runner._engines.values()] == [False]
    record = env.publish(engine={"name": "opentofu", "entry_point": "iac/main.sim.yaml"})
    with pytest.raises(EngineUnavailableError):
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert env.infra.inventory() == ()


@pytest.mark.fake_binary  # starts the Python interpreter itself, never an IaC tool
def test_importing_the_package_loads_no_process_code() -> None:
    src = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import cyberrange.iac, cyberrange.iac.testing;"
        "bad = [m for m in ('cyberrange.iac.live', 'cyberrange.iac.worker') if m in sys.modules];"
        "print(','.join(bad))"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, str(src)], capture_output=True, text=True, check=True
    )
    assert done.stdout.strip() == ""
