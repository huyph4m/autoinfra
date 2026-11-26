"""Acceptance 1: a happy-path run goes Draft -> ... -> Closed with a verified evidence
package and a valid scorecard, and one correlation ID on every adapter call and artifact."""

from __future__ import annotations

from pathlib import Path

from cyberrange.domain import EvidenceValidity, RunPhase, RunState
from cyberrange.evidence import verify_package_dir

from .conftest import TENANT, World

EXPECTED_PATH = [
    "approved",
    "planned",
    "provisioning",
    "ready",
    "executing",
    "collecting",
    "scoring",
    "cleaning",
    "closed",
]


def test_happy_path_goes_draft_to_closed_with_verified_package(world: World) -> None:
    record = world.run("tcs_ipsBaselineHttp")
    assert record.state is RunState.CLOSED
    assert [t.to_state for t in record.history] == EXPECTED_PATH
    assert record.end_condition is None
    result = record.result
    assert result is not None
    assert result.validity is EvidenceValidity.VALID
    assert result.package_verified
    assert verify_package_dir(result.package_dir).ok


def test_every_adapter_call_and_artifact_carries_the_one_correlation_id(world: World) -> None:
    record = world.run("tcs_ipsBaselineHttp")
    correlation = record.correlation_id
    receipts = [
        r
        for adapter in world.site.adapters
        for r in adapter.receipt_store.receipts(reservation_id=record.reservation_id)
    ]
    assert receipts
    assert {r.correlation_id for r in receipts} == {correlation}
    artifacts = world.artifacts.list(TENANT, run_id=record.id)
    assert artifacts
    assert {a.correlation_id for a in artifacts} == {correlation}
    run_events = world.audit.query(subject_type="run", subject_id=record.id)
    assert {r.event.correlation_id for r in run_events} == {correlation}
    adapter_events = [r for r in world.audit.query(action="adapter.call", tenant=TENANT)]
    assert adapter_events
    assert {r.event.correlation_id for r in adapter_events} == {correlation}
    assert record.result is not None
    package_text = (Path(record.result.package_dir) / "package.json").read_text("utf-8")
    assert correlation in package_text


def test_timeline_phases_run_in_order_and_are_all_executed(world: World) -> None:
    record = world.run("tcs_ipsBaselineHttp")
    phases = [p.phase for p in sorted(record.phases, key=lambda p: p.phase.order)]
    assert phases == [
        RunPhase.HEALTH_CHECK,
        RunPhase.BASELINE,
        RunPhase.STIMULUS,
        RunPhase.RECOVERY,
        RunPhase.COOLDOWN,
    ]
    assert all(p.executed and p.ended_at and p.started_at < p.ended_at for p in record.phases)
