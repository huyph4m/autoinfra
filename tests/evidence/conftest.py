from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    RecordingAuditSink,
    RunManifest,
    RunPhase,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.evidence import (
    ArtifactStore,
    FilesystemArtifactStore,
    InMemoryArtifactStore,
    NewArtifact,
    PhaseExecution,
)

BASE = DEFAULT_EPOCH + timedelta(days=1)


def at(seconds: float) -> Any:
    return BASE + timedelta(seconds=seconds)


def window(start: float, end: float) -> TimeWindow:
    return TimeWindow(start=at(start), end=at(end))


@dataclass
class Env:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    store: ArtifactStore
    backend: str


@pytest.fixture(params=["memory", "filesystem"])
def env(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Env]:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    if request.param == "memory":
        store: ArtifactStore = InMemoryArtifactStore(clock=clock, ids=ids, audit=audit)
    else:
        store = FilesystemArtifactStore(tmp_path / "store", clock=clock, ids=ids, audit=audit)
    yield Env(clock=clock, ids=ids, audit=audit, store=store, backend=request.param)


def new_artifact(**overrides: Any) -> NewArtifact:
    data: dict[str, Any] = {
        "tenant": "tenant-a",
        "reservation_id": "res_000001",
        "correlation_id": "cor_000001",
        "name": "trex_counters.json",
        "kind": "ground_truth",
    }
    data.update(overrides)
    return NewArtifact.parse(data)


def make_run_manifest(**overrides: Any) -> RunManifest:
    data: dict[str, Any] = {
        "run_id": "run_000001",
        "tenant": "tenant-a",
        "reservation_id": "res_000001",
        "correlation_id": "cor_000001",
        "safety_class": "standard_training",
        "topology": {"id": "rev_000001", "number": 1, "content_hash": "sha256:" + "a" * 64},
        "test_case": {"id": "tcr_000001", "number": 1, "content_hash": "sha256:" + "b" * 64},
        "stimulus_plan_hash": "sha256:" + "c" * 64,
        "adapters": [
            {
                "name": "mock-trex",
                "version": "1.0",
                "family": "traffic_attack",
                "manifest_hash": "sha256:" + "d" * 64,
            }
        ],
        "seed": 7,
        "limits": {"max_duration_seconds": 600},
        "policy": {"version": "1", "content_hash": "sha256:" + "e" * 64},
        "schedule": {
            "window": {"start": BASE.isoformat(), "end": (BASE + timedelta(hours=1)).isoformat()},
            "phases": [{"phase": "baseline", "duration_seconds": 60}],
        },
        "created_at": BASE.isoformat(),
    }
    data.update(overrides)
    return RunManifest.parse(data)


def two_phases() -> tuple[PhaseExecution, ...]:
    return (
        PhaseExecution(phase=RunPhase.BASELINE, window=window(0, 100)),
        PhaseExecution(phase=RunPhase.STIMULUS, window=window(100, 200)),
    )
