"""Always-on rehearsal of the live smoke scenario against the in-repo fake vCenter, and tests
of its opt-in gate. Nothing here can reach a real vCenter."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.api import Services, Settings, build_services
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SecretRef, SequentialIdFactory
from cyberrange.inventory import sample_inventory_text
from cyberrange.providers.esxi import COLLECTOR_TEMPLATE, FakeVSphereClient, env_var_names

from .harness import BIG_QUOTA, TENANT, esxi_inventory_file
from .live_smoke import (
    INVENTORY_VAR,
    OPT_IN,
    SITES_VAR,
    SmokeSkipped,
    live_vcenter_gate,
    run_smoke,
)

SITE = "lab-east"
CRED_REF = "secret://sites/lab-east/vcenter-service-account"


def fake_services(tmp_path: Path) -> Services:
    settings = Settings(
        identity="test_headers",
        job_executor="inline",
        inventory_file=esxi_inventory_file(tmp_path),
        tenant_quotas={TENANT: BIG_QUOTA},
    )
    return build_services(settings, clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory())


def plant_collector(services: Services, reservation_id: str) -> None:
    """STAND-IN until T31: the compiler does not yet plan the collector VM clone, so the fake
    vCenter is seeded with it, tagged to the reservation as a clone would be."""
    client = services.sites[SITE].client
    assert isinstance(client, FakeVSphereClient)
    client.plant_owned(
        kind="vm",
        name="collector",
        reservation_id=reservation_id,
        tenant=TENANT,
        annotation=reservation_id,
        attributes={"template": COLLECTOR_TEMPLATE},
    )


def test_the_smoke_scenario_provisions_and_removes_everything_on_the_fake(tmp_path: Path) -> None:
    services = fake_services(tmp_path)
    try:
        client = services.sites[SITE].client
        assert isinstance(client, FakeVSphereClient)
        shared = client.inventory(None)
        report = run_smoke(services, require_collector_plan=False, before_provision=plant_collector)
        assert report.steps == ["compiled", "provisioned", "verified", "torn_down"]
        assert report.provisioned_state == "active" and report.torn_down_state == "archived"
        assert {"vm", "portgroup"} <= set(report.owned_kinds)
        assert report.leftovers == ()
        assert client.inventory(None) == shared, "only the smoke test's own objects came and went"
        assert client.vds_mutations() == ()
        assert services.audit.verify_chain().ok
    finally:
        services.close()


def test_a_failure_part_way_still_cleans_up_and_is_reported(tmp_path: Path) -> None:
    from cyberrange.adapters.mock import FaultMode

    services = fake_services(tmp_path)
    try:
        client = services.sites[SITE].client
        assert isinstance(client, FakeVSphereClient)

        def faulty(s: Services, reservation_id: str) -> None:
            plant_collector(s, reservation_id)
            client.faults.inject(
                FaultMode.FAIL, operation="compute.vm.clone", nth=2, times=50,
                reservation_id=reservation_id,
            )  # fmt: skip

        with pytest.raises(AssertionError, match="range ended"):
            run_smoke(services, require_collector_plan=False, before_provision=faulty)
        client.faults.clear()
        assert services.provider.inventory(owned_only=True) == ()
        assert services.allocations.list() == ()
    finally:
        services.close()


def test_without_a_collector_plan_the_scenario_skips_before_provisioning(tmp_path: Path) -> None:
    """Until T31 the real compiler does not plan the collector clone: the scenario declines
    to provision (and releases its reservation) instead of failing at telemetry attach."""
    services = fake_services(tmp_path)
    try:
        with pytest.raises(SmokeSkipped):
            run_smoke(services)
        assert services.provider.inventory(owned_only=True) == ()
        assert services.allocations.list() == ()
        assert not services.workflow_store.list_ranges()
    finally:
        services.close()


# ---------------------------------------------------------------------------------- the gate


def full_env(tmp_path: Path, **overrides: str) -> dict[str, str]:
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(sample_inventory_text("esxi"), encoding="utf-8")
    user_var, pass_var = env_var_names(SecretRef(ref=CRED_REF))
    env = {
        OPT_IN: "1",
        SITES_VAR: SITE,
        INVENTORY_VAR: str(inventory),
        user_var: "svc-cyberrange",
        pass_var: "placeholder-not-a-real-secret",
    }
    env.update(overrides)
    return env


def test_the_gate_requires_every_condition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    real_find = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: object() if name == "pyVmomi" else real_find(name, *a, **k),
    )
    env = full_env(tmp_path)
    assert live_vcenter_gate(env).ok

    def without(key: str) -> dict[str, str]:
        return {k: v for k, v in env.items() if k != key}

    user_var, pass_var = env_var_names(
        __import__("cyberrange.domain", fromlist=["x"]).SecretRef(ref=CRED_REF)
    )
    for key, fragment in (
        (OPT_IN, "not opted in"),
        (SITES_VAR, "exactly one"),
        (INVENTORY_VAR, "inventory YAML"),
        (user_var, "credential variables"),
        (pass_var, "credential variables"),
    ):
        gate = live_vcenter_gate(without(key))
        assert not gate.ok and fragment in gate.reason, (key, gate)
    for value in ("0", "true", "yes", ""):
        assert not live_vcenter_gate({**env, OPT_IN: value}).ok
    assert not live_vcenter_gate({**env, SITES_VAR: "lab-east,lab-west"}).ok
    assert not live_vcenter_gate({**env, SITES_VAR: "nowhere"}).ok
    assert not live_vcenter_gate({**env, INVENTORY_VAR: str(tmp_path / "absent.yaml")}).ok
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: None)
    assert "pyVmomi" in live_vcenter_gate(env).reason


def test_the_gate_is_closed_in_the_ambient_environment_unless_explicitly_opted_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    monkeypatch.delenv(OPT_IN, raising=False)
    assert not live_vcenter_gate(os.environ).ok
    assert not live_vcenter_gate({}).ok


def test_the_gate_never_echoes_a_credential_value(tmp_path: Path) -> None:
    env = full_env(tmp_path)
    for key in list(env):
        if key.endswith("_PASSWORD"):
            env.pop(key)
    reason = live_vcenter_gate(env).reason
    assert "placeholder-not-a-real-secret" not in reason and "svc-cyberrange" not in reason
