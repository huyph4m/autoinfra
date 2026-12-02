"""T27 acceptance 2: ``compute.workload.power_off`` is absent-tolerant and idempotent in the
mock compute adapter, like ``delete``; the ownership guard is unchanged."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.adapters.mock import FaultMode
from cyberrange.adapters.testing import Env


def _clone(env: Env, ctx=None, name: str = "web"):
    return env.site.compute.clone_vm(ctx or env.ctx_a, f"k.{name}", name, template="t")


def test_power_off_of_a_workload_that_was_never_created_is_already_absent(env: Env) -> None:
    receipt = env.site.compute.power_off(env.ctx_a, "off", "web")
    assert receipt.ok
    assert receipt.outputs["already_absent"] is True
    assert env.provider.inventory(env.ctx_a.reservation_id) == ()


def test_power_off_is_idempotent_on_a_running_workload(env: Env) -> None:
    assert _clone(env).ok
    assert env.site.compute.power_on(env.ctx_a, "on", "web").ok
    first = env.site.compute.power_off(env.ctx_a, "off1", "web")
    second = env.site.compute.power_off(env.ctx_a, "off2", "web")
    assert first.ok and second.ok
    vm = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    assert vm is not None and vm.running is False and vm.attributes["power"] == "off"
    assert "already_absent" not in second.outputs


def test_power_off_of_a_partial_workload_powers_it_off(env: Env) -> None:
    env.provider.faults.inject(FaultMode.PARTIAL_CREATE, operation="compute.vm.clone")
    assert _clone(env).error_code == ErrorCode.PARTIAL_CREATE
    receipt = env.site.compute.power_off(env.ctx_a, "off", "web")
    assert receipt.ok, receipt.error_code
    vm = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    assert vm is not None and vm.state == "partial" and vm.running is False
    # ... and the partial workload is then deletable, as the teardown plan does next.
    assert env.site.compute.call(env.ctx_a, "compute.workload.delete", "d", target="web").ok
    assert env.provider.inventory(env.ctx_a.reservation_id) == ()


def test_power_off_never_touches_another_reservations_workload(env: Env) -> None:
    assert _clone(env, env.ctx_b).ok
    assert env.site.compute.power_on(env.ctx_b, "on", "web").ok
    foreign = env.provider.by_name(env.ctx_b.reservation_id, "web", ("vm",))
    assert foreign is not None

    # By name: names resolve per reservation, so reservation A has no such workload.
    by_name = env.site.compute.power_off(env.ctx_a, "off.name", "web")
    assert by_name.ok and by_name.outputs["already_absent"] is True
    # By resource id: refused outright, not reported absent.
    by_id = env.site.compute.call(
        env.ctx_a, "compute.workload.power_off", "off.id", resource_id=foreign.id
    )
    assert by_id.status is ReceiptStatus.REJECTED
    assert by_id.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert env.provider.by_name(env.ctx_b.reservation_id, "web", ("vm",)) == foreign
