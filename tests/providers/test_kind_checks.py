"""T28 item 1: on the ESXi adapter a ``resource_id`` of a kind an operation does not act on
is rejected (``invalid_parameters``), never acted on. ``power_off`` and ``delete`` use the
shared ``find`` helper, which used to skip the kind check; foreign ids on telemetry
``stop`` / ``export`` stay refused as ``outside_context``."""

from __future__ import annotations

import pytest

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import (
    make_esxi_env,
    prep_telemetry,
    telemetry_scenario,
)


def _env_with_vm():
    env = make_esxi_env()
    env.site.compute.call(
        env.ctx_a, "compute.vm.clone", "k.web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    return env


@pytest.mark.parametrize("kind", ["folder", "resource_pool"])
@pytest.mark.parametrize("operation", ["compute.workload.power_off", "compute.workload.delete"])
def test_a_non_workload_resource_id_is_rejected(kind: str, operation: str) -> None:
    env = _env_with_vm()
    rows = env.client.inventory(env.ctx_a.reservation_id)
    victim = next(r for r in rows if r.kind == kind)
    receipt = env.site.compute.call(env.ctx_a, operation, "bad", resource_id=victim.id)
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.INVALID_PARAMETERS
    assert env.client.inventory(env.ctx_a.reservation_id) == rows  # nothing stamped or removed


def test_a_vm_resource_id_still_powers_off() -> None:
    env = _env_with_vm()
    vm = next(r for r in env.client.inventory(env.ctx_a.reservation_id) if r.kind == "vm")
    receipt = env.site.compute.call(
        env.ctx_a, "compute.workload.power_off", "ok", resource_id=vm.id
    )
    assert receipt.ok


@pytest.mark.parametrize("operation", ["telemetry.collection.stop", "telemetry.artifacts.export"])
def test_a_foreign_collector_id_is_refused_on_telemetry_stop_and_export(operation: str) -> None:
    env = make_esxi_env()
    prep_telemetry(env.site)(env.ctx_b)
    for request in telemetry_scenario(env.ctx_b):
        env.site.telemetry.execute(env.ctx_b, request).raise_for_status()
    foreign = next(r for r in env.site.telemetry.provider_inventory() if r.kind == "collector")
    before = env.site.telemetry.provider_inventory()
    vm_before = env.client.inventory()

    receipt = env.site.telemetry.call(env.ctx_a, operation, "x", resource_id=foreign.id)
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert receipt.artifacts == ()
    assert env.site.telemetry.provider_inventory() == before
    assert env.client.inventory() == vm_before
