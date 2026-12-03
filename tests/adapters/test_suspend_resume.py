"""T42: the suspend/resume operation pair of the compute contract and the mock provider.

Suspend and resume keep the resource, its bindings and its addresses; both refuse what they
cannot do (fail closed) and an adapter that does not list them refuses with
``unsupported_operation``."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, get_operation
from cyberrange.adapters.testing import Env


def _running(env: Env, name: str = "web"):
    assert env.site.compute.clone_vm(env.ctx_a, f"k.{name}", name, template="t").ok
    assert env.site.compute.power_on(env.ctx_a, f"on.{name}", name).ok


def _vm(env: Env, name: str = "web"):
    vm = env.provider.by_name(env.ctx_a.reservation_id, name, ("vm",))
    assert vm is not None
    return vm


def test_suspend_and_resume_are_each_others_compensation() -> None:
    assert get_operation("compute.workload.suspend").compensation == "compute.workload.resume"
    assert get_operation("compute.workload.resume").compensation == "compute.workload.suspend"


def test_suspend_keeps_the_resource_and_resume_restores_it(env: Env) -> None:
    _running(env)
    before = _vm(env)
    suspended = env.site.compute.suspend(env.ctx_a, "s1", "web")
    assert suspended.ok and not suspended.resources_released and not suspended.resources_created
    vm = _vm(env)
    assert vm.id == before.id and vm.running is False and vm.attributes["power"] == "suspended"
    resumed = env.site.compute.resume(env.ctx_a, "r1", "web")
    assert resumed.ok and not resumed.resources_released
    vm = _vm(env)
    assert vm.id == before.id and vm.running is True and vm.attributes["power"] == "on"


def test_suspend_and_resume_are_idempotent_on_state(env: Env) -> None:
    _running(env)
    assert env.site.compute.suspend(env.ctx_a, "s1", "web").ok
    again = env.site.compute.suspend(env.ctx_a, "s2", "web")
    assert again.ok and again.outputs["already_suspended"] is True
    assert env.site.compute.resume(env.ctx_a, "r1", "web").ok
    noop = env.site.compute.resume(env.ctx_a, "r2", "web")
    assert noop.ok and noop.outputs["already_running"] is True


def test_a_powered_off_workload_neither_suspends_nor_resumes(env: Env) -> None:
    assert env.site.compute.clone_vm(env.ctx_a, "k.web", "web", template="t").ok
    assert env.site.compute.power_off(env.ctx_a, "off", "web").ok
    assert (
        env.site.compute.suspend(env.ctx_a, "s1", "web").error_code == ErrorCode.RESOURCE_NOT_READY
    )
    assert (
        env.site.compute.resume(env.ctx_a, "r1", "web").error_code == ErrorCode.RESOURCE_NOT_READY
    )
    assert _vm(env).attributes["power"] == "off"


def test_an_adapter_without_the_operations_refuses_them(env: Env) -> None:
    """The vSphere provider lists neither: its manifest lacks them, so the contract refuses
    with ``unsupported_operation`` before anything is attempted."""
    _running(env)
    compute = env.site.compute
    kept = tuple(
        op
        for op in compute.manifest.operations
        if op not in {"compute.workload.suspend", "compute.workload.resume"}
    )
    object.__setattr__(compute, "manifest", compute.manifest.evolve(operations=kept))
    assert compute.suspend(env.ctx_a, "s1", "web").error_code == ErrorCode.UNSUPPORTED_OPERATION
    assert compute.resume(env.ctx_a, "r1", "web").error_code == ErrorCode.UNSUPPORTED_OPERATION
    assert _vm(env).running is True


def test_the_esxi_provider_declares_neither_operation() -> None:
    """ESXi is conformant by omission: it lists neither operation, so the lifecycle layer
    refuses suspend/resume against it (``operation_unsupported``) and never substitutes."""
    from cyberrange.providers.esxi.manifests import COMPUTE_OPERATIONS

    assert "compute.workload.suspend" not in COMPUTE_OPERATIONS
    assert "compute.workload.resume" not in COMPUTE_OPERATIONS
