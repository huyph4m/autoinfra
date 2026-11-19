"""Acceptance 7: a failed readiness check ends in a non-Active state with no access
granted, evidence and audit retained (plan §10.1 step 6; safety invariants 1 and 5)."""

from __future__ import annotations

from cyberrange.adapters import HealthStatus
from cyberrange.domain import RangeState
from cyberrange.workflow import (
    ReadinessCheck,
    ReadinessGate,
    WorkflowStatus,
)

from .conftest import Backend
from .topologies import approved, inline_topology
from .world import World


def test_failed_readiness_leaves_range_inaccessible(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    # Make the site's adapters unhealthy so the readiness gate's health check fails even
    # though provisioning itself succeeds.
    world.provider().set_health("provider_api", HealthStatus.UNHEALTHY)

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID, "readiness is a hard gate (fail closed)"
    assert result.state is not RangeState.ACTIVE
    assert result.workflow.status is WorkflowStatus.SUCCEEDED, "the plan itself provisioned"
    assert result.readiness is not None and not result.readiness.passed
    assert "adapter_health" in {c.name for c in result.readiness.failures}
    # No reset checkpoint is recorded for a range that never became ready.
    assert result.range.checkpoint is None
    # Evidence retained: the provisioned resources are NOT torn down by a readiness failure.
    assert world.provider().inventory(plan.reservation_id) != ()
    # No access was granted (and the range is not Active).
    assert world.lifecycle.range_state(result.range.id) is RangeState.INVALID
    # Audit retained: the readiness failure is recorded.
    assert world.audit.find(action="range.readiness", outcome=None)


def test_failed_readiness_can_still_be_torn_down(world: World) -> None:
    """A range left Invalid by a readiness failure can be cleaned up to Archived."""
    plan = world.compile(approved(inline_topology())).plan
    world.provider().set_health("provider_api", HealthStatus.UNHEALTHY)
    result = world.lifecycle.provision(plan, actor="operator")
    assert result.state is RangeState.INVALID

    torn = world.lifecycle.teardown(result.range.id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert world.provider().inventory(plan.reservation_id) == ()


def test_pluggable_readiness_check_can_fail_the_gate(backend: Backend) -> None:
    def always_fail(_ctx) -> ReadinessCheck:
        return ReadinessCheck(name="custom_probe", passed=False, detail="forced failure")

    world = backend.world(readiness_gate=ReadinessGate(extra_checks=[always_fail]))
    plan = world.compile(approved(inline_topology())).plan

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID
    assert "custom_probe" in {c.name for c in result.readiness.failures}


def test_healthy_range_passes_every_readiness_check(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    result = world.lifecycle.provision(plan, actor="operator")
    assert result.state is RangeState.ACTIVE
    assert result.readiness is not None
    names = {c.name for c in result.readiness.checks}
    assert names == {
        "adapter_health",
        "collector_reachability",
        "service_paths",
        "expected_deny_paths",
        "time_synchronization",
        "access_restriction",
    }
    assert all(c.passed for c in result.readiness.checks)


def test_readiness_fails_closed_with_no_adapters(world: World) -> None:
    """A degenerate evaluation with no bound adapters does not pass vacuously."""
    plan = world.compile(approved(inline_topology())).plan
    gate = ReadinessGate()
    result = gate.evaluate(
        adapters={},
        connectivity=plan.connectivity.evolve(allowed=(), prohibited=()),
        reservation_id=plan.reservation_id,
    )
    assert not result.passed
    assert "adapter_health" in {c.name for c in result.failures}
