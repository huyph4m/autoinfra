"""B3 (fake): the compute handler reads and validates the compiler's placement hints;
N1: a mirror session is a scoped VSPAN reconfigure, never a structural switch mutation."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi.testing import make_esxi_env


def _vm(client, reservation_id, name="web"):
    return next(r for r in client.inventory(reservation_id) if r.kind == "vm" and r.name == name)


def test_clone_records_the_chosen_datastore_and_cluster() -> None:
    env = make_esxi_env()
    env.site.compute.call(
        env.ctx_a,
        "compute.vm.clone",
        "web",
        target="web",
        template="ubuntu-22.04",
        hints={"cluster": "range-cluster-a", "datastore": "ds-range-01"},
    ).raise_for_status()
    vm = _vm(env.client, env.ctx_a.reservation_id)
    assert vm.attributes["datastore"] == "ds-range-01"
    assert vm.attributes["cluster"] == "range-cluster-a"


def test_clone_refuses_an_unknown_datastore() -> None:
    env = make_esxi_env()
    receipt = env.site.compute.call(
        env.ctx_a,
        "compute.vm.clone",
        "web",
        target="web",
        template="ubuntu-22.04",
        hints={"datastore": "ds-does-not-exist"},
    )
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.PLACEMENT_REJECTED
    assert env.client.inventory(env.ctx_a.reservation_id) == ()


def test_clone_refuses_an_unknown_cluster() -> None:
    env = make_esxi_env()
    receipt = env.site.compute.call(
        env.ctx_a,
        "compute.vm.clone",
        "web",
        target="web",
        template="ubuntu-22.04",
        hints={"cluster": "cluster-x"},
    )
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.PLACEMENT_REJECTED


def test_clone_refuses_a_datastore_not_mounted_by_the_chosen_cluster() -> None:
    env = make_esxi_env()
    # ds-range-01 is mounted only by range-cluster-a in the sample inventory.
    receipt = env.site.compute.call(
        env.ctx_a,
        "compute.vm.clone",
        "web",
        target="web",
        template="ubuntu-22.04",
        hints={"cluster": "range-cluster-b", "datastore": "ds-range-01"},
    )
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.PLACEMENT_REJECTED


def test_clone_without_hints_still_works() -> None:
    env = make_esxi_env()
    env.site.compute.call(
        env.ctx_a, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    vm = _vm(env.client, env.ctx_a.reservation_id)
    assert "datastore" not in vm.attributes


def test_mirror_is_a_scoped_vspan_op_not_a_switch_mutation() -> None:
    env = make_esxi_env()
    ctx = env.ctx_a
    env.site.compute.call(
        ctx, "compute.vm.clone", "ids", target="ids", template="ubuntu-22.04"
    ).raise_for_status()
    env.site.network.call(
        ctx, "network.segment.create", "lan", target="lan", vlan=2000
    ).raise_for_status()
    env.site.network.call(
        ctx,
        "network.mirror.create",
        "tap",
        target="tap",
        source_segment="lan",
        destination_workload="ids",
        destination_port="eth1",
    ).raise_for_status()
    # Creating the mirror is recorded as a scoped session operation...
    assert env.client.mirror_sessions(), "the mirror session was not recorded"
    # ...but it is never counted as a structural VDS/uplink mutation.
    assert env.client.vds_mutations() == ()

    env.site.network.cleanup(ctx, "nc").raise_for_status()
    # Removal is also a scoped session op; still zero structural mutations.
    assert any(op == "mirror.remove" for op, _ in env.client.mirror_sessions())
    assert env.client.vds_mutations() == ()
