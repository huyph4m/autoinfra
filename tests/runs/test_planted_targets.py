"""Planted target rows belong to the run that planted them and go with it (T26; plan 4.3 step 6,
section 12 orphaned-resource target; invariant 3). Targets must be nodes the lifecycle
provisioned, or the run is refused before any engine starts."""

from __future__ import annotations

from pathlib import Path

import pytest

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


# ---------------------------------------------------------------- T27 hardening (T26 review nits)


def _row(world: World, name: str):
    return next(r for r in world.planted() if r.name == name)


def test_a_partially_provisioned_target_is_not_a_provisioned_target(tmp_path: Path) -> None:
    """T26 nit 1: a row the provider marks partial is refused, nothing is planted."""
    world = build_world(tmp_path, unprovisioned=("sink",))
    world.provider.add(
        kind="vm", name="sink", reservation_id=RESERVATION, tenant=TENANT, state="partial"
    )
    record = world.run(CASE)
    assert [f.code for f in record.failures if f.step == "provision"] == ["target_not_provisioned"]
    assert record.engines == ()
    assert world.planted() == []


def test_a_stopped_target_is_not_a_provisioned_target(tmp_path: Path) -> None:
    """T28 item 3 (T26 nit 1): a VM the provider shows powered off is refused, nothing is
    planted, and no mirror row claims a running state the provider does not have."""
    world = build_world(tmp_path, unprovisioned=("sink",))
    world.provider.add(
        kind="vm", name="sink", reservation_id=RESERVATION, tenant=TENANT, running=False
    )
    record = world.run(CASE)
    assert [f.code for f in record.failures if f.step == "provision"] == ["target_not_provisioned"]
    assert record.engines == ()
    assert world.planted() == []


def test_a_same_named_row_of_another_tenant_listed_first_does_not_mask_the_target(
    tmp_path: Path,
) -> None:
    """T26 nit 3: match by name and tenant across the whole inventory, not the first name."""
    world = build_world(tmp_path, unprovisioned=("sink",))
    world.provider.add(
        kind="vm", name="sink", reservation_id=RESERVATION, tenant="tenant-b", running=True
    )
    world.provider.add(
        kind="vm", name="sink", reservation_id=RESERVATION, tenant=TENANT, running=True
    )
    record = world.run(CASE)
    assert [f for f in record.failures if f.step == "provision"] == []
    assert record.state is RunState.CLOSED and record.engines != ()


@pytest.mark.parametrize("stamp", ["run_000001", 7, ["run_000001", 3], [""], {"run_000001": 1}])
def test_a_malformed_planted_by_stamp_makes_the_row_foreign(tmp_path: Path, stamp: object) -> None:
    """T26 nit 2: never stamped, never removed, and no opaque TypeError mid-run."""
    world = build_world(tmp_path)
    planted = plant_range_node(world.provider, RESERVATION, "sink", tenant=TENANT, os="linux")
    world.provider.replace(planted.evolve(attributes={**planted.attributes, "planted_by": stamp}))
    before = _row(world, "sink").attributes["planted_by"]
    record = world.run(CASE)
    assert record.state is RunState.CLOSED
    assert [f for f in record.failures if f.step == "provision"] == []
    assert _row(world, "sink").attributes["planted_by"] == before  # untouched
    assert {r.name for r in world.planted()} == {"sink"}  # the run's own rows are gone


def test_unplanting_runs_even_when_an_earlier_cleanup_step_raises(world: World) -> None:
    """T26 nit 4: planted rows are not stranded by a failure before the unplant."""
    run = world.approved_run(CASE)
    world.controller._plant_targets(world.controller.get(run.id))
    assert len(world.planted()) == 3

    def boom(*_: object) -> None:
        raise RuntimeError("detach exploded")

    world.controller._detach_engines = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="detach exploded"):
        world.controller._cleanup(run.id, None)  # type: ignore[arg-type]
    assert world.planted() == []
