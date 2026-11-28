"""T34 item 3 (plan 10.4): an evidence (artifact) store failure stops the run, the run is
``invalid`` (never pass or fail), and evidence already collected is never lost.

``FlakyArtifactStore`` is a TEST-ONLY seam: it wraps the real in-memory store and starts
raising ``OSError`` at an injected moment. It lives in tests and is installed on a built
controller; nothing in ``src`` can be told to fail."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import DEFAULT_EPOCH, EvidenceValidity, RunPhase, RunState
from cyberrange.runs import Behaviour, EndCondition, MonitorKind

from .conftest import TENANT, World

CASE = "tcs_ipsBaselineHttp"


class FlakyArtifactStore:
    """Delegates to ``inner`` until ``broken()`` is true, then fails every write and every
    verification with ``OSError`` (a disk or service that has gone away). Reads of what is
    already stored keep working through ``inner`` so the test can check nothing was lost."""

    def __init__(self, inner: Any, broken: Callable[[], bool]) -> None:
        self.inner = inner
        self.broken = broken
        self.refused: list[str] = []

    def put(self, spec: Any, content: bytes) -> Any:
        if self.broken():
            self.refused.append(spec.name)
            raise OSError("evidence store unavailable")
        return self.inner.put(spec, content)

    def verify(self, tenant: str, artifact_id: str) -> None:
        if self.broken():
            raise OSError("evidence store unavailable")
        self.inner.verify(tenant, artifact_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def install(world: World, broken: Callable[[], bool]) -> FlakyArtifactStore:
    flaky = FlakyArtifactStore(world.artifacts, broken)
    world.controller._artifacts = flaky  # test-only seam: the controller has no other hook
    return flaky


def after(world: World, seconds: int) -> Callable[[], bool]:
    moment: datetime = world.clock.now() + timedelta(seconds=seconds)
    return lambda: world.clock.now() >= moment


def package_names(world: World, record: Any) -> set[str]:
    return {p.name for p in (Path(record.result.package_dir) / "artifacts").iterdir()}


def test_a_store_that_fails_mid_stimulus_stops_the_run_and_keeps_the_evidence(
    world: World,
) -> None:
    flaky = install(world, after(world, 120))  # stimulus runs 90-210
    stored_before = {a.name for a in world.artifacts.list(TENANT)}
    record = world.run(CASE)

    # stopped at the next monitor sample: the stimulus phase did not run to the end
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.EVIDENCE_STORE
    assert event.behaviour is Behaviour.STOP_INVALIDATE
    assert event.phase is RunPhase.STIMULUS
    assert (
        DEFAULT_EPOCH + timedelta(seconds=120) <= event.at < DEFAULT_EPOCH + timedelta(seconds=150)
    )
    assert record.end_condition is EndCondition.INVALID
    assert record.state is RunState.CLOSED
    assert "invalid" in [t.to_state for t in record.history]
    assert record.result is not None
    assert record.result.validity is EvidenceValidity.INVALID  # never valid, never failed
    assert "evidence_store_failed" in record.result.flags
    # the failure is recorded, audited, and the engines were halted with results retained
    assert any(f.step.startswith("evidence_store.") for f in record.failures)
    actions = [
        (r.event.action, r.event.outcome.value) for r in world.audit.query(subject_id=record.id)
    ]
    assert ("run.step.failed", "failure") in actions
    assert ("run.monitor.trigger", "failure") in actions
    assert [
        r for a in world.site.adapters for r in a.provider_inventory(record.reservation_id)
    ] == []
    assert world.identities.is_revoked(record.identity)
    assert flaky.refused  # the store really was refused writes

    # nothing collected before the failure is lost: it is still in the store ...
    names_now = {a.name for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert {"health_check.json"} <= names_now
    assert stored_before <= {a.name for a in world.artifacts.list(TENANT)}
    for artifact in world.artifacts.list(TENANT, run_id=record.id):
        world.artifacts.verify(TENANT, artifact.id)
    # ... and what the store refused is still in the exported, verified package
    in_package = package_names(world, record)
    assert set(flaky.refused) <= in_package | {"run_manifest.json"}, flaky.refused
    assert "health_check.json" in in_package and "scorecard.json" in in_package
    assert any(n.startswith("ground_truth.") for n in in_package)
    assert record.result.package_verified
    card = world.package_json(record, "scorecard.json")
    stimulus = next(p for p in card["phases"] if p["phase"] == "stimulus")
    assert stimulus["validity"] == "invalid" and stimulus["scored"] is False


@pytest.mark.parametrize("writes_allowed", [0, 1, 2, 3, 5, 8])
def test_a_store_that_dies_at_any_write_still_closes_invalid_with_the_package(
    world: World, writes_allowed: int
) -> None:
    """Whatever artifact write is the first to fail (the health check, the export, scoring,
    packaging), the run closes, is invalid, and carries every artifact in its package."""
    count = {"puts": 0}
    flaky = install(world, lambda: count["puts"] >= writes_allowed)
    real_put = world.artifacts.put

    def counting_put(spec: Any, content: bytes) -> Any:
        count["puts"] += 1
        return real_put(spec, content)

    world.artifacts.put = counting_put  # type: ignore[method-assign]
    record = world.run(CASE)

    assert flaky.refused
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.INVALID
    assert record.result is not None and record.result.validity is EvidenceValidity.INVALID
    assert record.result.validity not in (EvidenceValidity.VALID, EvidenceValidity.FAILED)
    assert record.result.package_verified
    in_package = package_names(world, record)
    assert "run_manifest.json" in in_package and "scorecard.json" in in_package
    assert set(flaky.refused) - {"run_manifest.json"} <= in_package
    assert world.identities.is_revoked(record.identity)
    assert len(world.artifacts.list(TENANT, run_id=record.id)) == writes_allowed


def test_a_store_that_no_longer_reads_back_stops_the_run(world: World) -> None:
    """The check is a re-verification of an artifact stored earlier, so a store that is
    failing is caught even when the run itself writes nothing at that moment."""
    broken = {"now": False}
    world.on_tick(
        lambda run_id, phase, elapsed: broken.update(
            now=phase is RunPhase.STIMULUS and elapsed >= 20
        )
    )
    flaky = install(world, lambda: broken["now"])
    record = world.run(CASE)
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.EVIDENCE_STORE and event.phase is RunPhase.STIMULUS
    assert "store_check" in event.subjects or flaky.refused
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.INVALID


def test_a_healthy_store_changes_nothing(world: World) -> None:
    install(world, lambda: False)
    record = world.run(CASE)
    assert record.monitor_events == ()
    assert record.result.validity is EvidenceValidity.VALID
    assert "evidence_store_failed" not in record.result.flags


def test_a_path_violation_in_the_same_sample_as_a_store_failure_is_not_lost(world: World) -> None:
    """The boundary crossing outranks the store failure: it is the decisive event, the source
    is isolated once, the runner identity is revoked, and the store failure is recorded as a
    coincident trigger."""
    install(world, after(world, 120))
    world.probe.path_violation("gen", "203.0.113.9", world.clock.now() + timedelta(seconds=120))
    record = world.run(CASE)

    first, *rest = record.monitor_events
    assert first.kind is MonitorKind.TRAFFIC_PATH
    assert first.behaviour is Behaviour.STOP_REVOKE_ISOLATE
    assert [e.kind for e in rest] == [MonitorKind.EVIDENCE_STORE]
    assert "same sample" in rest[0].detail
    assert record.stop is not None and record.stop.source == "monitor"
    assert len(world.isolator.receipts) == 1 and record.isolated_nodes == ("gen",)
    assert record.identity_revoked and world.identities.is_revoked(record.identity)
    assert record.state is RunState.CLOSED
    assert record.result.validity is EvidenceValidity.INVALID
    assert "evidence_store_failed" in record.result.flags
