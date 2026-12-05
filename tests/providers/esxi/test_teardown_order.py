"""T57 acceptance criterion 3 (first half): teardown order is NICs, then port groups, with the
VLAN released last; asserted through the steps the fake vCenter records. (The workflow-level
order, including the VLAN release, is asserted in tests/e2e on the compiled plan.)"""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.providers.esxi.iac_testing import World
from cyberrange.providers.esxi.testing import RES_A


def build(world: World):
    ctx = world.context()
    world.register(world.vm_binding("web"), RES_A)
    world.register(world.switch_binding("lan"), RES_A)
    world.site.compute.call(
        ctx, "compute.vm.clone", "k.web", target="web", template="ubuntu-22.04"
    ).raise_for_status()
    world.site.network.call(
        ctx, "network.segment.create", "k.lan", target="lan", vlan=2001, plane="lab_data"
    ).raise_for_status()
    world.site.network.call(
        ctx,
        "network.port.bind",
        "k.bind",
        target="web:eth0",
        workload="web",
        port="eth0",
        segment="lan",
    ).raise_for_status()
    return ctx


def test_a_port_group_is_never_removed_from_under_a_nic(world: World) -> None:
    ctx = build(world)
    refused = world.site.network.call(ctx, "network.segment.delete", "k.dl0", target="lan")
    assert refused.status is ReceiptStatus.REJECTED
    assert refused.error is not None and refused.error.code == ErrorCode.RESOURCE_IN_USE
    assert any(r.kind == "portgroup" for r in world.client.inventory(RES_A))
    assert not [c for c in world.client.calls if c[0].endswith("provider_destroy")]


def test_teardown_removes_nics_then_port_groups_then_machines_and_leaves_nothing(
    world: World,
) -> None:
    ctx = build(world)
    start = len(world.client.calls)
    network, compute = world.site.network, world.site.compute
    network.call(ctx, "network.port.unbind", "k.unbind", target="web:eth0").raise_for_status()
    network.call(ctx, "network.segment.delete", "k.dl", target="lan").raise_for_status()
    compute.call(ctx, "compute.workload.power_off", "k.off", target="web").raise_for_status()
    compute.call(ctx, "compute.workload.delete", "k.delvm", target="web").raise_for_status()
    steps = [op for op, _ in world.client.calls[start:]]
    ordered = [
        steps.index("port_binding.destroy"),
        steps.index("portgroup.provider_destroy"),
        steps.index("vm.provider_destroy"),
    ]
    assert ordered == sorted(ordered)
    assert [
        r for r in world.client.inventory(RES_A) if r.kind in ("portgroup", "port_binding", "vm")
    ] == []
    # the engine ran destroy for the switch before the machine, each from its own state
    assert [run[:2] for run in world.engine.runs if run[0] == "destroy"] == [
        ("destroy", "lan"),
        ("destroy", "web"),
    ]
