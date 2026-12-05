"""T57 acceptance criterion 1: operations act only on machines that carry the reservation tag
and appear in receipts, each verified on the fake vCenter."""

from __future__ import annotations

import pytest

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.domain import InvariantViolationError
from cyberrange.iac.simulated import SimFaultMode
from cyberrange.providers.esxi.iac_testing import World
from cyberrange.providers.esxi.testing import RES_A, RES_B, plant_unowned_vm


def launch(world: World, node: str = "web", reservation: str = RES_A, *, key: str = "k.web"):
    ctx = world.context(reservation, "cor_000001" if reservation == RES_A else "cor_000002")
    world.register(world.vm_binding(node), reservation)
    receipt = world.site.compute.call(
        ctx, "compute.vm.clone", key, target=node, template="ubuntu-22.04"
    )
    receipt.raise_for_status()
    return ctx, receipt


def vm_row(world: World, node: str, reservation: str = RES_A):
    rows = [r for r in world.client.inventory(reservation) if r.kind == "vm" and r.name == node]
    assert len(rows) == 1
    return rows[0]


def test_launch_creates_a_tagged_machine_through_the_engine_and_records_it(world: World) -> None:
    _, receipt = launch(world)
    vm = vm_row(world, "web")
    assert vm.reservation_id == RES_A
    assert vm.attributes["annotation"] == RES_A
    assert vm.attributes["template"] == "ubuntu-22.04"
    # the adapter issued no clone of its own: the engine ran and the receipt records the machine
    assert [run[:2] for run in world.engine.runs] == [("apply", "web")]
    assert not any(op == "vm.clone" for op, _ in world.client.calls)
    assert vm.id in {ref.id for ref in receipt.resources_created if ref.kind == "vm"}
    assert receipt.outputs["console_reference"].endswith(vm.id)
    assert receipt.outputs["output_credential_reference"].startswith("secret://")


def test_each_power_and_snapshot_operation_is_verified_on_the_fake_vcenter(world: World) -> None:
    ctx, _ = launch(world)
    compute = world.site.compute

    def power() -> str:
        return str(vm_row(world, "web").attributes["power"])

    steps = (
        ("compute.workload.power_on", "on"),
        ("compute.workload.suspend", "suspended"),
        ("compute.workload.resume", "on"),
        ("compute.workload.power_off", "off"),
    )
    for operation, expected in steps:
        compute.call(ctx, operation, f"k.{operation}", target="web").raise_for_status()
        assert power() == expected, operation
    assert vm_row(world, "web").running is False

    compute.call(
        ctx, "compute.workload.snapshot", "k.snap", target="web", snapshot="base"
    ).raise_for_status()
    snapshots = [r for r in world.client.inventory(RES_A) if r.kind == "snapshot"]
    assert [s.name for s in snapshots] == ["web@base"]
    compute.call(ctx, "compute.workload.power_on", "k.on2", target="web").raise_for_status()
    compute.call(
        ctx, "compute.workload.revert", "k.revert", target="web", snapshot="base"
    ).raise_for_status()
    assert power() == "off"


def test_suspend_and_resume_refuse_a_machine_in_the_wrong_power_state(world: World) -> None:
    ctx, _ = launch(world)
    compute = world.site.compute
    for operation in ("compute.workload.suspend", "compute.workload.resume"):
        refused = compute.call(ctx, operation, f"k.{operation}.off", target="web")
        assert refused.status is ReceiptStatus.REJECTED, operation
    assert vm_row(world, "web").attributes["power"] == "off"
    compute.call(ctx, "compute.workload.power_on", "k.on", target="web").raise_for_status()
    again = compute.call(ctx, "compute.workload.resume", "k.r0", target="web")
    assert again.status is ReceiptStatus.SUCCEEDED and again.outputs["already_running"] is True
    assert vm_row(world, "web").attributes["power"] == "on"


def test_operations_refuse_an_untagged_machine_and_leave_it_alone(world: World) -> None:
    ctx, _ = launch(world)
    plant_unowned_vm(world.client, "loose")
    before = world.client.get("vm-unowned-loose")
    for operation in ("compute.workload.power_on", "compute.workload.suspend"):
        receipt = world.site.compute.call(ctx, operation, f"k.loose.{operation}", target="loose")
        assert receipt.status is ReceiptStatus.REJECTED, operation
        assert receipt.error is not None and receipt.error.code == ErrorCode.RESOURCE_NOT_FOUND
    # power-off and delete are absent-tolerant: the machine is not in this reservation, so
    # they report it absent and touch nothing
    for operation in ("compute.workload.power_off", "compute.workload.delete"):
        receipt = world.site.compute.call(ctx, operation, f"k.loose.{operation}", target="loose")
        assert receipt.outputs["already_absent"] is True, operation
        assert not receipt.resources_released and not receipt.resources_affected
    assert world.client.get("vm-unowned-loose") == before


def test_operations_refuse_another_reservations_machine(world: World) -> None:
    launch(world, "web", RES_A, key="k.a")
    ctx_b, _ = launch(world, "db", RES_B, key="k.b")
    other = vm_row(world, "web", RES_A)
    receipt = world.site.compute.call(ctx_b, "compute.workload.power_on", "k.x", target="web")
    assert receipt.status is ReceiptStatus.REJECTED
    assert world.client.get(other.id) == other


def test_a_tagged_machine_with_a_foreign_annotation_is_refused(world: World) -> None:
    ctx, _ = launch(world)
    world.client.plant_owned(
        kind="vm", name="odd", reservation_id=RES_A, annotation="res_999999", attributes={}
    )
    receipt = world.site.compute.call(ctx, "compute.workload.power_on", "k.odd", target="odd")
    assert receipt.status is not ReceiptStatus.SUCCEEDED
    assert vm_row(world, "odd").running is False


def test_console_reference_is_read_from_the_tagged_machine_only(world: World) -> None:
    _, receipt = launch(world)
    vm = vm_row(world, "web")
    assert world.client.console_reference(vm) == receipt.outputs["console_reference"]
    assert world.client.console_reference(vm).startswith("vsphere-console://")


def test_tagging_refuses_shared_infrastructure_and_other_reservations(world: World) -> None:
    launch(world, "web", RES_A, key="k.a")
    vm = vm_row(world, "web")
    vds = next(r for r in world.client.inventory() if r.kind == "vds")
    with pytest.raises(InvariantViolationError) as shared:
        world.client.tag_object(vds, reservation_id=RES_A, tenant="tenant-a", key="k")
    assert shared.value.code == "tag_shared_object"
    with pytest.raises(InvariantViolationError) as foreign:
        world.client.tag_object(vm, reservation_id=RES_B, tenant="tenant-a", key="k")
    assert foreign.value.code == "tag_foreign_object"
    tagged = world.client.tag_object(vm, reservation_id=RES_A, tenant="tenant-a", key="k")
    assert tagged.reservation_id == RES_A


def test_untagged_objects_in_the_configured_area_are_reported_never_removed(world: World) -> None:
    ctx, _ = launch(world)
    stray = world.client.plant_foreign(kind="vm", name="someone-elses")
    assert world.client.foreign_objects() == (stray,)
    # no inventory read, operation or provider call can reach it
    assert stray.id not in {r.id for r in world.client.inventory()}
    assert world.client.provider_destroy(stray.id, reservation_id=RES_A) is False
    world.site.compute.call(ctx, "compute.workload.power_off", "k.off", target="web")
    world.site.compute.call(
        ctx, "compute.workload.delete", "k.del", target="web"
    ).raise_for_status()
    assert world.client.foreign_objects() == (stray,)


def test_image_references_resolve_only_to_approved_templates(world: World) -> None:
    ctx = world.context()
    world.register(world.vm_binding("ghost", template="no-such-image"), RES_A)
    receipt = world.site.compute.call(
        ctx, "compute.vm.clone", "k.ghost", target="ghost", template="no-such-image"
    )
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error is not None and receipt.error.code == "template_not_found"
    assert world.engine.runs == []
    assert [r for r in world.client.inventory(RES_A) if r.kind == "vm"] == []


def test_compensation_deletes_by_receipt_only(world: World) -> None:
    """Criterion 3 (second half): when the engine's destroy fails, the machine the receipts
    record is deleted and nothing else is, tagged for the same reservation or not."""
    ctx, _ = launch(world, "web", RES_A, key="k.a")
    launch(world, "db", RES_B, key="k.b")
    # a same-reservation, tagged machine that no receipt records; and a foreign one
    bystander = world.client.plant_owned(
        kind="vm", name="bystander", reservation_id=RES_A, annotation=RES_A
    )
    stray = world.client.plant_foreign(kind="vm", name="stray")
    other = vm_row(world, "db", RES_B)
    world.site.compute.call(ctx, "compute.workload.power_off", "k.off", target="web")

    world.engine.inject(SimFaultMode.FAIL, operation="destroy", node="web")
    receipt = world.site.compute.call(ctx, "compute.workload.delete", "k.del", target="web")
    receipt.raise_for_status()

    names = {r.name for r in world.client.inventory(RES_A) if r.kind == "vm"}
    assert "web" not in names
    assert world.client.get(bystander.id) == bystander
    assert world.client.get(other.id) == other
    assert world.client.foreign_objects() == (stray,)
    assert receipt.outputs["compensated"]
    # the engine was asked twice: the failed destroy, then the retry under a derived key
    destroys = [run for run in world.engine.runs if run[:2] == ("destroy", "web")]
    assert len(destroys) == 2 and destroys[0][2] != destroys[1][2]


def test_a_failed_engine_destroy_that_stays_failed_reports_instead_of_widening(
    world: World,
) -> None:
    ctx, _ = launch(world)
    world.site.compute.call(ctx, "compute.workload.power_off", "k.off", target="web")
    world.engine.inject(SimFaultMode.FAIL, operation="destroy", node="web", times=2)
    receipt = world.site.compute.call(ctx, "compute.workload.delete", "k.del", target="web")
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error is not None and receipt.error.code == "destroy_failed"
    # the machine in the receipts is gone; the engine state still lists the node for a retry
    assert [r for r in world.client.inventory(RES_A) if r.kind == "vm"] == []
    retry = world.site.compute.call(ctx, "compute.workload.delete", "k.del2", target="web")
    retry.raise_for_status()
