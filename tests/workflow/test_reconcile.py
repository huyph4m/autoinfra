"""Acceptance 6: reconciliation reports a planted orphan and does not delete it; teardown
never touches a resource belonging to another reservation (safety invariants 3, plan §12)."""

from __future__ import annotations

from .topologies import approved, inline_topology
from .world import World

OTHER_RESERVATION = "res_900001"


def _plant_orphan(world: World) -> str:
    """A resource at the provider owned by a reservation the control plane does not track."""
    orphan = world.provider().add(
        kind="vm", name="stray-vm", reservation_id=OTHER_RESERVATION, tenant="tenant-x"
    )
    return orphan.id


def test_reconcile_reports_and_keeps_a_planted_orphan(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    orphan_id = _plant_orphan(world)

    report = world.lifecycle.reconcile_site(plan.site)

    assert orphan_id in {f.resource_id for f in report.orphans}
    assert not report.clean
    # The reservation's own, recorded resources are matched, not orphaned.
    assert all(f.reservation_id != plan.reservation_id for f in report.orphans)
    # Reconciliation never deletes: the orphan is still present.
    assert world.provider().find(orphan_id) is not None
    _ = provisioned


def test_teardown_leaves_another_reservations_resource_untouched(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    orphan_id = _plant_orphan(world)

    torn = world.lifecycle.teardown(provisioned.range.id, actor="operator")

    # Our reservation's resources are gone; the foreign resource remains.
    assert world.provider().inventory(plan.reservation_id) == ()
    assert world.provider().find(orphan_id) is not None
    # The teardown-time reconciliation of our reservation is clean (everything recorded is
    # gone), and it did not sweep the foreign orphan.
    assert torn.reconciliation.clean


def test_reconcile_reservation_reports_present_but_unrecorded(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    # A resource tagged with our reservation that the control plane never recorded.
    unrecorded = world.provider().add(
        kind="vm", name="ghost", reservation_id=plan.reservation_id, tenant=plan.tenant
    )

    report = world.lifecycle.reconcile(provisioned.range.id)

    assert unrecorded.id in {f.resource_id for f in report.orphans}
    assert world.provider().find(unrecorded.id) is not None


def test_reconcile_reports_missing_resource(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    # A recorded resource vanishes from the provider out of band.
    gone = world.provider().inventory(plan.reservation_id, kinds=("vm",))[0]
    world.provider().remove(gone.id)

    report = world.lifecycle.reconcile(provisioned.range.id)

    assert gone.id in {f.resource_id for f in report.missing}
