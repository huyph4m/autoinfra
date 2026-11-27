"""T28 items 2 and 5: ``TeardownResult.reservation_released`` means "the reservation is not
held after teardown" on every path, and a teardown surfaces steps that found nothing to act
on, in particular an evidence export of a collector that never collected."""

from __future__ import annotations

from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import RangeState
from cyberrange.inventory import ReservationState
from cyberrange.workflow import WorkflowStatus

from .topologies import approved, inline_topology, pair_topology
from .world import World


def test_clean_teardown_reports_no_absent_steps_and_replays_identically(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    first = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert first.reservation_released is True
    assert first.already_absent == () and first.empty_evidence_exports == ()
    again = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert again.reservation_released is True
    assert (again.already_absent, again.empty_evidence_exports) == ((), ())


def _failed_then_torn_down(world: World):
    plan = world.compile(approved(inline_topology())).plan
    faults = world.provider().faults
    faults.inject(
        FaultMode.FAIL,
        operation="compute.vm.clone",
        times=99,
        reservation_id=plan.reservation_id,
    )
    provisioned = world.lifecycle.provision(plan, actor="operator")
    assert provisioned.workflow.status is not WorkflowStatus.SUCCEEDED
    faults.clear()
    return plan, provisioned, world.lifecycle.teardown(provisioned.range.id, actor="operator")


def test_reservation_released_when_provisioning_rollback_already_released_it(
    world: World,
) -> None:
    plan, provisioned, torn = _failed_then_torn_down(world)
    assert world.reservations.get(plan.reservation_id).state is ReservationState.RELEASED
    assert torn.state is RangeState.ARCHIVED
    assert torn.reservation_released is True
    replay = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert replay.reservation_released is True


def test_an_empty_evidence_export_is_surfaced_in_the_result_and_the_audit_trail(
    world: World,
) -> None:
    _, provisioned, torn = _failed_then_torn_down(world)
    assert torn.empty_evidence_exports, "nothing was collected, and the teardown must say so"
    assert all(
        f"telemetry.artifacts.export:{collector}" in torn.already_absent
        for collector in torn.empty_evidence_exports
    )
    events = [e for e in world.audit.events if e.action == "range.teardown.evidence_export_empty"]
    assert len(events) == 1
    assert tuple(events[0].details["collectors"]) == torn.empty_evidence_exports
    replay = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert replay.empty_evidence_exports == torn.empty_evidence_exports
    assert replay.already_absent == torn.already_absent


def test_a_pair_range_without_collectors_reports_no_empty_export(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    torn = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert torn.empty_evidence_exports == ()
