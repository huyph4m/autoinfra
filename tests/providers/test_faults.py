"""AC5: each fault mode yields a structured error receipt and an accurate partial list."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import make_esxi_env


def test_task_error_is_a_failed_receipt_with_nothing_left_behind() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    client.faults.inject("fail", operation="compute.vm.clone")
    receipt = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k", target="web", template="ubuntu-22.04"
    )
    assert receipt.status.value == "failed"
    assert receipt.error_code == ErrorCode.PROVIDER_ERROR
    assert not receipt.resources_created
    assert client.inventory(env.ctx_a.reservation_id) == ()


def test_timeout_lists_what_it_created_and_inventory_agrees() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    client.faults.inject("timeout", operation="compute.vm.clone")
    receipt = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k", target="web", template="ubuntu-22.04"
    )
    assert receipt.status.value == "timed_out"
    assert receipt.error_code == ErrorCode.PROVIDER_TIMEOUT
    present = {r.id for r in client.inventory(env.ctx_a.reservation_id)}
    assert {r.id for r in receipt.resources_created} <= present


def test_partial_nic_attach_leaves_an_incomplete_object_that_a_retry_completes() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    client.faults.inject("partial_create", operation="compute.vm.clone")
    receipt = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k", target="web", template="ubuntu-22.04"
    )
    assert receipt.status.value == "failed"
    assert receipt.error_code == ErrorCode.PARTIAL_CREATE
    created = {r.id for r in receipt.resources_created}
    present = {r.id: r for r in client.inventory(env.ctx_a.reservation_id)}
    assert created <= set(present), "the partial-create receipt names an object that does not exist"
    assert any(r.state == "partial" for r in present.values()), "nothing is marked incomplete"

    retry = site.compute.call(
        env.ctx_a, "compute.vm.clone", "k", target="web", template="ubuntu-22.04"
    )
    assert retry.ok
    assert all(r.state != "partial" for r in client.inventory(env.ctx_a.reservation_id))
    assert len([r for r in client.inventory(env.ctx_a.reservation_id) if r.kind == "vm"]) == 1


def test_failure_during_cleanup_reports_an_accurate_remaining_list() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    site.compute.call(
        env.ctx_a, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    client.faults.inject("fail_on_cleanup", operation="lifecycle.cleanup")

    receipt = site.compute.cleanup(env.ctx_a, "cleanup")
    assert receipt.status.value == "failed"
    assert receipt.error_code == ErrorCode.CLEANUP_FAILED
    released = {r.id for r in receipt.resources_released}
    remaining = set(receipt.error.details["remaining"])
    present = {r.id for r in client.inventory(env.ctx_a.reservation_id)}
    assert released and released.isdisjoint(present), "a released object is still present"
    assert remaining == present, "the remaining list does not match what the provider still holds"

    # A fresh key completes the teardown.
    site.compute.cleanup(env.ctx_a, "cleanup.retry").raise_for_status()
    assert client.inventory(env.ctx_a.reservation_id) == ()
