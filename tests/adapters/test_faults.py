"""AC4: every fault-injection mode yields a structured error receipt, and the provider
inventory truthfully shows any partial resources."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.adapters.mock import FaultMode
from cyberrange.adapters.testing import Env, req


def _clone(env: Env, key: str = "clone.web", target: str = "web"):  # type: ignore[no-untyped-def]
    return env.site.compute.execute(
        env.ctx_a, req("compute.vm.clone", key, target, template="ubuntu")
    )


def test_fail_nth_call(env: Env) -> None:
    env.provider.faults.inject(FaultMode.FAIL, operation="compute.vm.*", nth=2)
    assert _clone(env, "k1", "a").ok
    failed = _clone(env, "k2", "b")
    assert failed.status is ReceiptStatus.FAILED
    assert failed.error is not None
    assert failed.error.code == ErrorCode.PROVIDER_ERROR
    assert failed.error.retryable
    assert failed.resources_created == ()
    assert env.provider.by_name(env.ctx_a.reservation_id, "b", ("vm",)) is None
    # The failure is not remembered: a retry with the same key runs and succeeds.
    retried = _clone(env, "k2", "b")
    assert retried.ok
    assert len(env.provider.inventory(env.ctx_a.reservation_id)) == 2


def test_timeout_reports_what_exists(env: Env) -> None:
    env.provider.faults.inject(FaultMode.TIMEOUT, operation="compute.vm.clone")
    timed_out = _clone(env)
    assert timed_out.status is ReceiptStatus.TIMED_OUT
    assert timed_out.error_code == ErrorCode.PROVIDER_TIMEOUT
    assert timed_out.error is not None and timed_out.error.operator_action
    held = env.provider.inventory(env.ctx_a.reservation_id)
    assert [r.id for r in held] == [r.id for r in timed_out.resources_created]
    retried = _clone(env)
    assert retried.ok
    assert [r.id for r in retried.resources_created] == [r.id for r in held]
    assert len(env.provider.inventory(env.ctx_a.reservation_id)) == 1


def test_partial_create_is_truthful_and_completed_on_retry(env: Env) -> None:
    env.provider.faults.inject(FaultMode.PARTIAL_CREATE, operation="compute.vm.clone")
    partial = _clone(env)
    assert partial.status is ReceiptStatus.FAILED
    assert partial.error_code == ErrorCode.PARTIAL_CREATE
    assert partial.is_partial
    (vm,) = env.provider.inventory(env.ctx_a.reservation_id)
    assert vm.state == "partial"
    assert [r.id for r in partial.resources_created] == [vm.id]
    # Not usable while partial.
    on = env.site.compute.power_on(env.ctx_a, "on", "web")
    assert on.error_code == ErrorCode.RESOURCE_NOT_READY
    retried = _clone(env)
    assert retried.ok
    (done,) = env.provider.inventory(env.ctx_a.reservation_id)
    assert done.id == vm.id and done.state == "present"


def test_partial_create_rule_skips_non_creating_calls(env: Env) -> None:
    assert _clone(env).ok
    env.provider.faults.inject(FaultMode.PARTIAL_CREATE)
    assert env.site.compute.power_on(env.ctx_a, "on", "web").ok
    partial = env.site.network.call(env.ctx_a, "network.segment.create", "s", target="lan")
    assert partial.error_code == ErrorCode.PARTIAL_CREATE
    assert env.provider.by_name(env.ctx_a.reservation_id, "lan", ("segment",)).state == "partial"


def test_fail_on_cleanup_leaves_the_rest_visible(env: Env) -> None:
    for name in ("a", "b", "c"):
        assert _clone(env, f"k.{name}", name).ok
    env.provider.faults.inject(FaultMode.FAIL_ON_CLEANUP, operation="lifecycle.cleanup")
    failed = env.site.compute.cleanup(env.ctx_a, "cleanup")
    assert failed.status is ReceiptStatus.FAILED
    assert failed.error is not None
    assert failed.error.code == ErrorCode.CLEANUP_FAILED
    assert failed.error.operator_action
    remaining = {r.id for r in env.provider.inventory(env.ctx_a.reservation_id)}
    assert len(failed.resources_released) == 1
    assert len(remaining) == 2
    assert not remaining & {r.id for r in failed.resources_released}
    assert set(failed.error.details["remaining"]) == remaining
    retried = env.site.compute.cleanup(env.ctx_a, "cleanup")
    assert retried.ok
    assert {r.id for r in retried.resources_released} == remaining
    assert env.provider.inventory(env.ctx_a.reservation_id) == ()


def test_fail_on_cleanup_of_a_single_resource_removes_nothing(env: Env) -> None:
    assert _clone(env).ok
    env.provider.faults.inject(FaultMode.FAIL_ON_CLEANUP, operation="compute.workload.delete")
    failed = env.site.compute.delete(env.ctx_a, "del", "web")
    assert failed.error_code == ErrorCode.CLEANUP_FAILED
    assert failed.resources_released == ()
    assert len(env.provider.inventory(env.ctx_a.reservation_id)) == 1


def test_faults_are_recorded_and_scoped(env: Env) -> None:
    rule = env.provider.faults.inject(
        FaultMode.FAIL, operation="compute.*", reservation_id=env.ctx_b.reservation_id
    )
    assert _clone(env).ok
    other = env.site.compute.execute(env.ctx_b, req("compute.vm.clone", "x", "web", template="t"))
    assert other.error_code == ErrorCode.PROVIDER_ERROR
    assert rule.exhausted
    assert [c.fault for c in env.provider.calls] == [None, FaultMode.FAIL]


def test_unexpected_exception_becomes_internal_error_receipt(env: Env) -> None:
    class Boom(Exception):
        pass

    def explode(call):  # type: ignore[no-untyped-def]
        raise Boom

    env.site.compute.do_compute_workload_power_on = explode  # type: ignore[method-assign]
    assert _clone(env).ok
    receipt = env.site.compute.power_on(env.ctx_a, "on", "web")
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error_code == ErrorCode.ADAPTER_INTERNAL_ERROR
    assert env.audit.find(subject_id=receipt.id)


def test_start_and_power_cycle_retried_after_timeout_apply_once(env: Env) -> None:
    c, t = env.site.compute, env.site.telemetry
    assert _clone(env).ok
    env.provider.faults.inject(FaultMode.TIMEOUT, operation="compute.workload.power_cycle")
    cycle = req("compute.workload.power_cycle", "cycle", "web")
    assert c.execute(env.ctx_a, cycle).status is ReceiptStatus.TIMED_OUT
    assert c.execute(env.ctx_a, cycle).ok
    vm = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    assert vm is not None and vm.attributes["power_cycles"] == 1

    t.call(env.ctx_a, "telemetry.collector.attach", "a", target="col").raise_for_status()
    env.provider.faults.inject(FaultMode.TIMEOUT, operation="telemetry.collection.start")
    start = req("telemetry.collection.start", "start", "col")
    assert t.execute(env.ctx_a, start).status is ReceiptStatus.TIMED_OUT
    assert t.execute(env.ctx_a, start).ok
    col = env.provider.by_name(env.ctx_a.reservation_id, "col", ("collector",))
    assert col is not None and col.attributes["sessions"] == 1
    # A new start (new key) is a new session.
    assert t.execute(env.ctx_a, req("telemetry.collection.start", "start2", "col")).ok
    col = env.provider.by_name(env.ctx_a.reservation_id, "col", ("collector",))
    assert col is not None and col.attributes["sessions"] == 2
