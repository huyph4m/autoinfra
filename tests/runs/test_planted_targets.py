"""Planted target rows belong to the run that planted them and go with it (T26; plan 4.3 step 6,
section 12 orphaned-resource target; invariant 3). Targets must be nodes the lifecycle
provisioned, or the run is refused before any engine starts."""

from __future__ import annotations

from pathlib import Path

from cyberrange.domain import RunState
from cyberrange.stimulus import plant_range_node

from .conftest import OPERATOR, RESERVATION, TENANT, World, build_world

CASE = "tcs_ipsBaselineHttp"


def test_planted_rows_are_removed_when_the_run_closes(world: World) -> None:
    """Acceptance 1."""
    seen: list[int] = []
    world.on_tick(lambda *_: seen.append(len(world.planted())))
    record = world.run(CASE)
    assert record.state is RunState.CLOSED and max(seen) == 3
    assert world.planted() == []
    # the lifecycle's own resources are untouched
    assert {r.kind for r in world.provider.inventory(RESERVATION)} == {"vm"}


def test_planted_rows_are_removed_when_the_run_is_emergency_stopped(world: World) -> None:
    def stop(run_id: str, phase: object, elapsed: int) -> None:
        world.controller.emergency_stop(run_id, principal=OPERATOR, reason="drill")

    world.on_tick(stop)
    record = world.run(CASE)
    assert record.state is RunState.CLOSED
    assert world.planted() == []


def test_rows_not_planted_by_a_run_are_never_removed(world: World) -> None:
    plant_range_node(world.provider, RESERVATION, "sink", tenant=TENANT, os="linux")
    record = world.run(CASE)
    assert record.state is RunState.CLOSED
    assert [r.name for r in world.planted()] == ["sink"]  # the foreign row survives


def test_a_row_shared_by_two_live_runs_survives_until_the_last_closes(world: World) -> None:
    first = world.approved_run(CASE, "key-1")
    second = world.approved_run(CASE, "key-2")
    world.controller._plant_targets(world.controller.get(first.id))
    world.controller._plant_targets(world.controller.get(second.id))
    assert len(world.planted()) == 3
    world.controller._unplant_targets(world.controller.get(first.id))
    assert len(world.planted()) == 3, "the second run still needs its targets"
    world.controller._unplant_targets(world.controller.get(second.id))
    assert world.planted() == []


def test_a_target_the_lifecycle_did_not_provision_is_refused_before_any_engine(
    tmp_path: Path,
) -> None:
    """Acceptance 2: the sink was never provisioned (topology intent only)."""
    world = build_world(tmp_path, unprovisioned=("sink",))
    record = world.run(CASE)
    assert record.state is RunState.CLOSED
    assert record.end_condition is not None and record.end_condition.value == "invalid"
    assert [f.code for f in record.failures if f.step == "provision"] == ["target_not_provisioned"]
    assert record.engines == ()
    assert world.receipts(record, "stimulus.engine.attach") == []
    assert world.planted() == []


def test_a_node_of_another_tenant_or_reservation_is_not_a_provisioned_target(
    tmp_path: Path,
) -> None:
    world = build_world(tmp_path, unprovisioned=("sink",))
    world.provider.add(kind="vm", name="sink", reservation_id="res_000099", tenant=TENANT)
    world.provider.add(kind="vm", name="sink", reservation_id=RESERVATION, tenant="tenant-b")
    record = world.run(CASE)
    assert [f.code for f in record.failures if f.step == "provision"] == ["target_not_provisioned"]
    assert record.engines == ()
