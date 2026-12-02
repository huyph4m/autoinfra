"""AC2: provision then clean up a multi-VM, multi-segment range; leave the rest untouched."""

from __future__ import annotations

from cyberrange.providers.esxi.testing import make_esxi_env


def _provision(site, client, ctx, vlan: int) -> None:
    site.compute.call(
        ctx, "compute.vm.clone", "web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    site.compute.call(
        ctx, "compute.vm.clone", "db", target="db", template="windows-2022"
    ).raise_for_status()
    site.compute.call(
        ctx, "compute.workload.snapshot", "snap", target="web", snapshot="base"
    ).raise_for_status()
    site.network.call(
        ctx, "network.segment.create", "lan", target="lan", vlan=vlan, cidr="10.0.1.0/24"
    ).raise_for_status()
    site.network.call(
        ctx, "network.segment.create", "mon", target="mon", vlan=vlan + 1
    ).raise_for_status()
    site.network.call(
        ctx,
        "network.port.bind",
        "bind",
        target="web:eth0",
        workload="web",
        port="eth0",
        segment="lan",
    ).raise_for_status()
    site.network.call(
        ctx,
        "network.mirror.create",
        "tap",
        target="tap",
        source_segment="lan",
        destination_workload="db",
        destination_port="eth1",
    ).raise_for_status()


def _cleanup(site, ctx) -> None:
    # Network first (mirrors, bindings, port groups), then compute (VMs, pool, folder).
    site.network.call(ctx, "network.segment.delete", "del.mon", target="mon").raise_for_status()
    site.network.cleanup(ctx, "net.cleanup").raise_for_status()
    site.compute.cleanup(ctx, "compute.cleanup").raise_for_status()


def test_provision_then_cleanup_leaves_no_range_objects_and_nothing_else_changes() -> None:
    env = make_esxi_env()
    site, client = env.site, env.client

    # An unrelated range (reservation B) and the shared VDS/uplinks/templates must survive
    # reservation A's whole lifecycle byte-for-byte.
    _provision(site, client, env.ctx_b, vlan=2050)
    unrelated_before = {
        r.id: r for r in client.inventory() if r.reservation_id != env.ctx_a.reservation_id
    }
    assert any(
        r.reservation_id == env.ctx_b.reservation_id and r.kind == "vm"
        for r in unrelated_before.values()
    )
    assert any(r.kind == "vds" for r in unrelated_before.values())
    assert any(
        r.kind == "portgroup" and r.reservation_id == env.ctx_b.reservation_id
        for r in unrelated_before.values()
    )

    _provision(site, client, env.ctx_a, vlan=2000)
    assert client.inventory(env.ctx_a.reservation_id), "reservation A provisioned nothing"

    _cleanup(site, env.ctx_a)

    assert client.inventory(env.ctx_a.reservation_id) == (), "range objects remain after cleanup"
    unrelated_after = {
        r.id: r for r in client.inventory() if r.reservation_id != env.ctx_a.reservation_id
    }
    assert unrelated_after == unrelated_before, "a pre-existing object changed"
    assert client.vds_mutations() == ()


def test_cleanup_is_idempotent_with_fresh_keys() -> None:
    env = make_esxi_env()
    _provision(env.site, env.client, env.ctx_a, vlan=2000)
    _cleanup(env.site, env.ctx_a)
    again = env.site.compute.cleanup(env.ctx_a, "compute.cleanup.again")
    assert again.ok and not again.resources_released
