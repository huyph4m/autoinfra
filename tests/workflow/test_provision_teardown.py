"""Acceptance 1: a standard template provisions to Active and tears down to Archived,
leaving provider inventory and T05 allocations empty."""

from __future__ import annotations

import pytest

from cyberrange.domain import RangeState
from cyberrange.workflow import WorkflowStatus

from .conftest import Backend
from .topologies import approved, inline_topology, pair_topology
from .world import World


def _owned(world: World, reservation_id: str) -> tuple:
    return world.provider().inventory(reservation_id)


def _live_allocations(world: World, reservation_id: str) -> tuple:
    return world.allocations.list(reservation_id=reservation_id)


@pytest.mark.parametrize("make_topology", [pair_topology, inline_topology])
def test_provisions_to_active_then_tears_down_to_archived(world: World, make_topology) -> None:
    result = world.compile(approved(make_topology()))
    plan = result.plan

    provisioned = world.lifecycle.provision(plan, actor="operator")

    assert provisioned.state is RangeState.ACTIVE
    assert provisioned.workflow.status is WorkflowStatus.SUCCEEDED
    assert provisioned.readiness is not None and provisioned.readiness.passed
    assert _owned(world, plan.reservation_id), "provisioning created provider resources"
    assert provisioned.range.checkpoint is not None

    torn = world.lifecycle.teardown(provisioned.range.id, actor="operator")

    assert torn.state is RangeState.ARCHIVED
    assert torn.workflow.status is WorkflowStatus.SUCCEEDED
    assert torn.reservation_released is True
    assert _owned(world, plan.reservation_id) == (), "no provider resources remain"
    assert _live_allocations(world, plan.reservation_id) == (), "no live allocations remain"
    assert torn.reconciliation.clean


def test_full_inventory_is_empty_after_teardown(world: World) -> None:
    """Every family's provider inventory for the reservation is empty after teardown."""
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    world.lifecycle.teardown(provisioned.range.id, actor="operator")
    for provider in world.providers.values():
        assert provider.inventory(plan.reservation_id) == ()


def test_range_state_history_is_durable(backend: Backend) -> None:
    """The range's lifecycle history survives a fresh lifecycle object over the store."""
    world = backend.world()
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE

    # A fresh lifecycle service over the same store sees the same state.
    world.rebuild_engine(backend.reopen_workflow_store())
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE
