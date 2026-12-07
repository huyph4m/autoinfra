"""The live IaC run's gate fails closed and, in the default gate, nothing is configured: the
default environment is never opted in, and each missing piece names itself."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from cyberrange.iac.live import ENV_BINARY, ENV_CONNECTIONS, ENV_STATE_DIR, ENV_WORKDIR_ROOT
from cyberrange.inventory import sample_inventory

from .vcenter_iac import (
    CONNECTION_VAR,
    HOLDING_VAR,
    OPT_IN,
    TEMPLATE_VAR,
    live_iac_gate,
)

LIVE_FLAG = "CYBERRANGE_LIVE_IAC"

pytestmark = pytest.mark.filterwarnings("ignore")


def good_environment(tmp_path: Path) -> dict[str, str]:
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(yaml.safe_dump(sample_inventory("esxi").to_data()), encoding="utf-8")
    site = sample_inventory("esxi").sites[0]
    assert site.esxi is not None
    from cyberrange.providers.esxi import env_var_names

    user_var, pass_var = env_var_names(site.esxi.vcenter.credentials)
    return {
        "CYBERRANGE_LIVE_VCENTER": "1",
        OPT_IN: "1",
        "CYBERRANGE_ESXI_REAL_SITES": site.name,
        "CYBERRANGE_INVENTORY_FILE": str(inventory),
        user_var: "service-account",
        pass_var: "placeholder-not-a-secret",
        LIVE_FLAG: "1",
        ENV_BINARY["opentofu"]: "/opt/engines/tofu",
        "CYBERRANGE_IAC_OPENTOFU_SHA256": "a" * 64,
        ENV_CONNECTIONS: "con_000001",
        ENV_WORKDIR_ROOT: str(tmp_path / "work"),
        ENV_STATE_DIR: str(tmp_path / "state"),
        CONNECTION_VAR: "con_000001",
        HOLDING_VAR: "lab-holding",
        TEMPLATE_VAR: "ubuntu-22.04",
    }


def test_the_default_environment_is_never_opted_in() -> None:
    gate = live_iac_gate({})
    assert gate.ok is False and OPT_IN in gate.reason


def test_a_complete_environment_passes_the_gate_when_pyvmomi_is_present(tmp_path: Path) -> None:
    gate = live_iac_gate(good_environment(tmp_path))
    pytest.importorskip("pyVmomi")
    assert gate.ok, gate.reason


@pytest.mark.parametrize(
    "missing",
    [
        OPT_IN,
        "CYBERRANGE_LIVE_VCENTER",
        "CYBERRANGE_ESXI_REAL_SITES",
        "CYBERRANGE_INVENTORY_FILE",
        LIVE_FLAG,
        "CYBERRANGE_IAC_OPENTOFU_SHA256",
        ENV_CONNECTIONS,
        CONNECTION_VAR,
        HOLDING_VAR,
        TEMPLATE_VAR,
    ],
)
def test_every_missing_piece_closes_the_gate(tmp_path: Path, missing: str) -> None:
    environment = good_environment(tmp_path)
    del environment[missing]
    gate = live_iac_gate(environment)
    assert gate.ok is False and gate.reason


def test_a_connection_the_live_gate_does_not_allow_closes_the_gate(tmp_path: Path) -> None:
    environment = good_environment(tmp_path)
    environment[CONNECTION_VAR] = "con_999999"
    gate = live_iac_gate(environment)
    assert gate.ok is False


def test_live_vcenter_iac_refuses_without_the_live_flag_and_builds_plan_gated_engines(
    tmp_path: Path,
) -> None:
    from cyberrange.adapters import ConnectionRef
    from cyberrange.iac import LiveEngineDisabledError
    from cyberrange.providers.esxi.compose import live_vcenter_iac

    ref = ConnectionRef(connection_id="con_000001", connection_type="vcenter", secret_version=1)
    with pytest.raises(LiveEngineDisabledError):
        live_vcenter_iac({}, connection=ref, holding_network="lab-holding")
    wiring = live_vcenter_iac(
        good_environment(tmp_path), connection=ref, holding_network="lab-holding"
    )
    assert wiring.implementation == "opentofu"
    assert wiring.connection == ref
    assert wiring.holding_network == "lab-holding"
