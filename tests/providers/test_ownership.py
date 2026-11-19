"""AC3: destructive calls outside the reservation are refused and change nothing; and no
code path can ever mutate the distributed switch."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import make_esxi_env


def _vm_of(client, reservation_id: str):
    return next(r for r in client.inventory(reservation_id) if r.kind == "vm")


def test_delete_a_foreign_vm_by_resource_id_is_refused() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    site.compute.call(
        env.ctx_b, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    foreign = _vm_of(client, env.ctx_b.reservation_id)
    before = client.inventory()

    receipt = site.compute.call(env.ctx_a, "compute.workload.delete", "del", resource_id=foreign.id)
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert client.inventory() == before


def test_delete_a_foreign_port_group_by_resource_id_is_refused() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    site.network.call(
        env.ctx_b, "network.segment.create", "lan", target="lan", vlan=2050
    ).raise_for_status()
    foreign_pg = next(
        r for r in client.inventory(env.ctx_b.reservation_id) if r.kind == "portgroup"
    )
    before = client.inventory()

    receipt = site.network.call(
        env.ctx_a, "network.segment.delete", "del", resource_id=foreign_pg.id
    )
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert client.inventory() == before


def test_cleanup_naming_another_reservations_object_is_refused() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    site.compute.call(
        env.ctx_b, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    foreign = _vm_of(client, env.ctx_b.reservation_id)
    before = client.inventory()

    receipt = site.compute.cleanup(env.ctx_a, "clean", resource_ids=[foreign.id])
    assert receipt.status.value == "rejected"
    assert receipt.error_code in {ErrorCode.OUTSIDE_CONTEXT, ErrorCode.RESOURCE_NOT_FOUND}
    assert client.inventory() == before


def test_ownership_guard_rejects_an_owned_object_without_the_reservation_prefix() -> None:
    # Defence in depth: even an object tagged for this reservation is refused if it lacks
    # the reservation's name prefix / annotation (a malformed or spoofed object).
    env = make_esxi_env()
    site, client = env.site, env.client
    rogue = client.plant_owned(
        kind="portgroup",
        name="rogue-portgroup",
        reservation_id=env.ctx_a.reservation_id,
        annotation=env.ctx_a.reservation_id,
    )
    before = client.inventory()

    receipt = site.network.cleanup(env.ctx_a, "clean", resource_ids=[rogue.id])
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.OUTSIDE_CONTEXT
    assert client.inventory() == before


def test_no_vds_mutation_after_a_full_lifecycle() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client
    site.compute.call(
        env.ctx_a, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    site.network.call(
        env.ctx_a, "network.segment.create", "lan", target="lan", vlan=2000
    ).raise_for_status()
    site.network.call(
        env.ctx_a,
        "network.port.bind",
        "b",
        target="web:eth0",
        workload="web",
        port="eth0",
        segment="lan",
    ).raise_for_status()
    site.network.cleanup(env.ctx_a, "nc").raise_for_status()
    site.compute.cleanup(env.ctx_a, "cc").raise_for_status()
    assert client.vds_mutations() == ()
    # The client exposes no operation that could create/reconfigure/remove a VDS.
    assert not any(
        hasattr(client, name)
        for name in ("create_dvs", "reconfigure_dvs", "remove_dvs", "delete_dvs")
    )
