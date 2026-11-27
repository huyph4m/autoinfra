"""Teardown results are exposed exactly as the lifecycle reports them (T13/T28 notes)."""

from __future__ import annotations

import dataclasses
from typing import Any

from cyberrange.api.views import provision_result, teardown_result
from cyberrange.workflow import ProvisionResult, TeardownResult
from cyberrange.workflow.lifecycle import StepNote

from .conftest import TRAINER, World


def real_teardown(world: World) -> TeardownResult:
    result = world.services.lifecycle.teardown(world.ids["range"], actor="test")
    assert isinstance(result, TeardownResult)
    return result


def test_every_field_is_exposed(world: World) -> None:
    result = real_teardown(world)
    view = teardown_result(result)
    assert view["range_id"] == result.range.id and view["state"] == "archived"
    assert view["reservation_released"] is result.reservation_released is True
    assert view["workflow_status"] == result.workflow.status.value
    assert view["reconciliation"]["clean"] is result.reconciliation.clean
    assert view["reconciliation"]["matched"] == len(result.reconciliation.matched)
    assert view["already_absent"] == [
        {"operation": n.operation, "target": n.target} for n in result.already_absent
    ]
    assert view["empty_evidence_exports"] == list(result.empty_evidence_exports)
    assert view["unverified_steps"] == [
        {"operation": n.operation, "target": n.target} for n in result.unverified_steps
    ]
    assert {"operator_actions", "residual_resource_ids"} <= set(view)


def test_notes_are_reported_not_summarised_away(world: World) -> None:
    base = real_teardown(world)
    tweaked = dataclasses.replace(
        base,
        reservation_released=False,
        already_absent=(StepNote("compute.workload.delete", "dut"), StepNote("x.y", None)),
        empty_evidence_exports=("collector",),
        unverified_steps=(StepNote("telemetry.artifacts.export", "collector"),),
    )
    view = teardown_result(tweaked)
    assert view["reservation_released"] is False
    assert view["already_absent"] == [
        {"operation": "compute.workload.delete", "target": "dut"},
        {"operation": "x.y", "target": None},
    ]
    assert view["empty_evidence_exports"] == ["collector"]
    assert view["unverified_steps"] == [
        {"operation": "telemetry.artifacts.export", "target": "collector"}
    ]


def test_the_job_carries_the_lifecycles_report(world: World, monkeypatch: Any) -> None:
    base = real_teardown(world)
    tweaked = dataclasses.replace(
        base,
        already_absent=(StepNote("network.segment.delete", "oob"),),
        empty_evidence_exports=("collector",),
        unverified_steps=(StepNote("telemetry.artifacts.export", "collector"),),
    )
    monkeypatch.setattr(world.services.lifecycle, "teardown", lambda *a, **k: tweaked)
    job = world.api.job_of(
        world.api.post(f"/ranges/{world.ids['range']}/teardown", TRAINER, {}), TRAINER
    )
    assert job["status"] == "succeeded"
    assert job["result"]["empty_evidence_exports"] == ["collector"]
    assert job["result"]["unverified_steps"] == [
        {"operation": "telemetry.artifacts.export", "target": "collector"}
    ]
    assert job["result"]["already_absent"] == [
        {"operation": "network.segment.delete", "target": "oob"}
    ]


def test_provision_results_carry_readiness_and_operator_actions(world: World) -> None:
    record = world.services.lifecycle.get_range(world.ids["range"])
    workflow = world.services.workflow_store.get_workflow(record.provision_workflow_id)
    assert workflow is not None
    view = provision_result(
        ProvisionResult(
            range=record,
            workflow=workflow,
            readiness=None,
            state=world.services.lifecycle.range_state(record.id),
        )
    )
    assert view["range_id"] == record.id and view["readiness"] is None
    assert view["workflow_status"] == "succeeded" and view["operator_actions"] == []
