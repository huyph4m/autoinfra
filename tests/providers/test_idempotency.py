"""AC4: idempotent create by key; an interrupted clone completes, never duplicates."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import make_esxi_env


def _vms(client, reservation_id):
    return [r for r in client.inventory(reservation_id) if r.kind == "vm"]


def test_repeating_a_clone_with_the_same_key_returns_the_same_receipt_and_one_vm() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    first = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k1", target="web", template="ubuntu-22.04"
    )
    env.clock.advance(5)
    again = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k1", target="web", template="ubuntu-22.04"
    )
    assert again == first
    assert len(_vms(client, env.ctx_a.reservation_id)) == 1


def test_repeating_a_segment_create_with_the_same_key_makes_one_port_group() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    r1 = site.network.call(env.ctx_a, "network.segment.create", "s1", target="lan", vlan=2000)
    r2 = site.network.call(env.ctx_a, "network.segment.create", "s1", target="lan", vlan=2000)
    assert r1 == r2
    assert (
        len([r for r in client.inventory(env.ctx_a.reservation_id) if r.kind == "portgroup"]) == 1
    )


def test_a_clone_interrupted_after_the_vm_exists_is_completed_not_duplicated() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    # "do the work, then lose the answer": the VM (and its folder/pool) exist, tagged, but
    # the receipt is timed_out.
    client.faults.inject("timeout", operation="compute.vm.clone")
    lost = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k2", target="web", template="ubuntu-22.04"
    )
    assert lost.status.value == "timed_out"
    created_ids = {r.id for r in lost.resources_created}
    assert created_ids, "the timed-out clone reported nothing created"
    assert len(_vms(client, env.ctx_a.reservation_id)) == 1

    # Retry with the same key: it finds its own VM, no second clone.
    retry = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k2", target="web", template="ubuntu-22.04"
    )
    assert retry.ok
    assert created_ids <= {r.id for r in retry.resources_created}
    assert len(_vms(client, env.ctx_a.reservation_id)) == 1


def test_same_key_different_payload_is_a_conflict() -> None:
    env = make_esxi_env()
    site = env.site
    site.compute.call(
        env.ctx_a, "compute.vm.clone", "k3", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    conflict = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k3", target="web", template="windows-2022"
    )
    assert conflict.status.value == "rejected"
    assert conflict.error_code == ErrorCode.IDEMPOTENCY_CONFLICT
