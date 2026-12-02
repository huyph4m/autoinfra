"""T27 acceptance 2: ``compute.workload.power_off`` on the ESXi adapter is absent-tolerant
and idempotent, like ``delete``; the ownership guard is unchanged."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import make_esxi_env


def _clone(env, ctx, name: str = "web"):
    return env.site.compute.call(
        ctx, "compute.vm.clone", f"k.{name}", target=name, template="ubuntu-22.04"
    )


def _power_off(env, ctx, key: str, **kwargs):
    return env.site.compute.call(ctx, "compute.workload.power_off", key, **kwargs)


def test_power_off_of_a_vm_that_was_never_created_is_already_absent() -> None:
    env = make_esxi_env()
    receipt = _power_off(env, env.ctx_a, "off", target="web")
    assert receipt.ok
    assert receipt.outputs["already_absent"] is True
    assert env.client.inventory(env.ctx_a.reservation_id) == ()


def test_power_off_is_idempotent_on_a_running_vm() -> None:
    env = make_esxi_env()
    _clone(env, env.ctx_a).raise_for_status()
    env.site.compute.call(env.ctx_a, "compute.workload.power_on", "on", target="web")
    assert _power_off(env, env.ctx_a, "off1", target="web").ok
    second = _power_off(env, env.ctx_a, "off2", target="web")
    assert second.ok and "already_absent" not in second.outputs
    vm = next(r for r in env.client.inventory(env.ctx_a.reservation_id) if r.kind == "vm")
    assert vm.running is False and vm.attributes["power"] == "off"


def test_power_off_of_a_partial_vm_powers_it_off() -> None:
    env = make_esxi_env()
    _clone(env, env.ctx_a).raise_for_status()
    env.site.compute.call(env.ctx_a, "compute.workload.power_on", "on", target="web")
    vm = next(r for r in env.client.inventory(env.ctx_a.reservation_id) if r.kind == "vm")
    # The fake's partial_create fault stops before the VM exists, so mark a real VM partial.
    env.client._replace(vm.evolve(state="partial"))
    receipt = _power_off(env, env.ctx_a, "off", target="web")
    assert receipt.ok, receipt.error_code
    vm = next(r for r in env.client.inventory(env.ctx_a.reservation_id) if r.kind == "vm")
    assert vm.state == "partial" and vm.running is False and vm.attributes["power"] == "off"


def test_power_off_never_touches_another_reservations_vm() -> None:
    env = make_esxi_env()
    _clone(env, env.ctx_b).raise_for_status()
    foreign = next(r for r in env.client.inventory(env.ctx_b.reservation_id) if r.kind == "vm")
    before = env.client.inventory()

    by_name = _power_off(env, env.ctx_a, "off.name", target="web")
    assert by_name.ok and by_name.outputs["already_absent"] is True
    by_id = _power_off(env, env.ctx_a, "off.id", resource_id=foreign.id)
    assert by_id.status.value == "rejected"
    assert by_id.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert env.client.inventory() == before
