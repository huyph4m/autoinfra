"""AC6: snapshot then revert restores the recorded VM state in the fake."""

from __future__ import annotations

from cyberrange.providers.esxi.testing import make_esxi_env


def _vm(client, reservation_id, name="web"):
    return next(r for r in client.inventory(reservation_id) if r.kind == "vm" and r.name == name)


def test_snapshot_then_revert_restores_cpu_and_power_state() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    res = env.ctx_a.reservation_id

    site.compute.call(
        env.ctx_a, "compute.vm.clone", "web", target="web", template="ubuntu-22.04", cpu=2
    ).raise_for_status()
    site.compute.call(
        env.ctx_a, "compute.workload.snapshot", "snap", target="web", snapshot="base"
    ).raise_for_status()

    # Drift away from the checkpoint: more CPU, powered on.
    site.compute.call(
        env.ctx_a, "compute.workload.configure", "cfg", target="web", cpu=8
    ).raise_for_status()
    site.compute.call(env.ctx_a, "compute.workload.power_on", "on", target="web").raise_for_status()
    drifted = _vm(client, res)
    assert drifted.attributes["cpu"] == 8
    assert drifted.running is True

    revert = site.compute.call(
        env.ctx_a, "compute.workload.revert", "rev", target="web", snapshot="base"
    )
    revert.raise_for_status()
    restored = _vm(client, res)
    assert restored.attributes["cpu"] == 2
    assert restored.running is False
    assert restored.attributes["power"] == "off"
    assert revert.outputs["reverted_to"]
    assert restored.id in {r.id for r in revert.resources_affected}


def test_revert_to_an_unknown_snapshot_is_refused() -> None:
    env = make_esxi_env()
    site = env.site
    site.compute.call(
        env.ctx_a, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    receipt = site.compute.call(
        env.ctx_a, "compute.workload.revert", "rev", target="web", snapshot="nope"
    )
    assert receipt.status.value == "rejected"
