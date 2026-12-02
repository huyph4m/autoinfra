"""The range probe: what the safety monitors and evidence collection observe (plan §9, §10.3).

The run controller never trusts adapter output alone to know whether the range is safe and
the evidence qualifies. It asks a :class:`RangeProbe` -- the telemetry plane's view of the
range -- at every monitor tick for:

* traffic-path violations (flows outside the declared source/destination planes),
* target health (per range-owned target),
* which required evidence sources are delivering,
* per-source clock drift,
* the topology hash actually deployed (to detect configuration drift against the manifest),
* the DUT observations correlated to the ground truth (collected after the stimulus).

:class:`SimulatedRangeProbe` is the deterministic simulated backend: it reads target health
from the mock provider's inventory and exposes clock-driven fault windows (outages, drift,
path violations, configuration drift) so tests and demos can trigger every §9 behaviour
without a real range.
"""

from __future__ import annotations

import random
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from pydantic import Field

from cyberrange.adapters.backend import ProviderInventory
from cyberrange.domain import (
    Clock,
    ContentHash,
    CorrelationId,
    DomainModel,
    FloatOnly,
    Name,
    ReservationId,
    RunId,
    Text,
    derive_key,
    ensure_utc,
)
from cyberrange.evidence import ArtifactKind, DutDecision, DutObservation, GroundTruthRecord
from cyberrange.stimulus import RANGE_NODE_KIND


class SourceRef(DomainModel):
    """One evidence source the run requires: its name and artifact kind."""

    source: Name
    kind: ArtifactKind

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.kind.value)


class ProbeScope(DomainModel):
    """What a probe call is about: one run on one reservation."""

    run_id: RunId
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    targets: tuple[Name, ...]
    sources: tuple[SourceRef, ...]
    topology_hash: ContentHash
    """The manifest-pinned topology content hash the deployed range must match."""


class PathViolation(DomainModel):
    source: Name
    destination: Name
    reason: Text = "flow outside the declared lab-data path"


class TargetReading(DomainModel):
    target: Name
    healthy: bool


class DriftReading(DomainModel):
    source: Name
    drift_seconds: FloatOnly = Field(ge=0)


class SourcedObservation(DomainModel):
    """A DUT observation and the evidence source (collector/DUT feed) that reported it."""

    source: Name
    observation: DutObservation


@runtime_checkable
class RangeProbe(Protocol):
    def path_violations(self, scope: ProbeScope) -> tuple[PathViolation, ...]: ...

    def target_health(self, scope: ProbeScope) -> tuple[TargetReading, ...]: ...

    def telemetry_sources(self, scope: ProbeScope) -> frozenset[tuple[str, str]]:
        """The ``(source, kind)`` pairs that delivered data at this instant."""
        ...

    def clock_drift(self, scope: ProbeScope) -> tuple[DriftReading, ...]: ...

    def deployed_topology_hash(self, scope: ProbeScope) -> str: ...

    def dut_observations(
        self, scope: ProbeScope, ground_truth: Sequence[GroundTruthRecord]
    ) -> tuple[SourcedObservation, ...]:
        """DUT decisions correlated (by ``stimulus_id``) to the ground truth."""
        ...


@dataclass(frozen=True)
class _Window:
    start: datetime
    end: datetime | None

    def active(self, now: datetime) -> bool:
        return self.start <= now and (self.end is None or now < self.end)


class SimulatedRangeProbe:
    """Deterministic simulated probe. Everything is derived from the clock and the seed."""

    def __init__(
        self, *, clock: Clock, provider: ProviderInventory | None = None, seed: int = 0
    ) -> None:
        self._clock = clock
        self._provider = provider
        self._seed = seed
        self._lock = threading.Lock()
        self._outages: list[tuple[str, _Window]] = []
        self._drifts: list[tuple[str, float, _Window]] = []
        self._violations: list[tuple[PathViolation, _Window]] = []
        self._config: list[tuple[str, _Window]] = []
        self._unhealthy: list[tuple[str, _Window]] = []
        self._missed: set[str] = set()
        self._early: dict[str, float] = {}

    # -- fault windows (simulated backend controls) -----------------------------------

    @staticmethod
    def _window(start: datetime, end: datetime | None) -> _Window:
        return _Window(ensure_utc(start), None if end is None else ensure_utc(end))

    def outage(self, source: str, start: datetime, end: datetime | None = None) -> None:
        """``source`` stops delivering during ``[start, end)`` (open-ended without ``end``)."""
        with self._lock:
            self._outages.append((source, self._window(start, end)))

    def drift(
        self, source: str, seconds: float, start: datetime, end: datetime | None = None
    ) -> None:
        with self._lock:
            self._drifts.append((source, float(seconds), self._window(start, end)))

    def path_violation(
        self, source: str, destination: str, start: datetime, end: datetime | None = None
    ) -> None:
        with self._lock:
            self._violations.append(
                (PathViolation(source=source, destination=destination), self._window(start, end))
            )

    def config_drift(
        self, observed_hash: str, start: datetime, end: datetime | None = None
    ) -> None:
        """The deployed topology reports ``observed_hash`` during the window."""
        with self._lock:
            self._config.append((observed_hash, self._window(start, end)))

    def target_outage(self, target: str, start: datetime, end: datetime | None = None) -> None:
        with self._lock:
            self._unhealthy.append((target, self._window(start, end)))

    def miss(self, stimulus_id: str) -> None:
        """The DUT does not detect this stimulus."""
        with self._lock:
            self._missed.add(stimulus_id)

    def early_observation(self, stimulus_id: str, seconds_before: float) -> None:
        """The DUT reports this stimulus ``seconds_before`` *before* it was sent (skewed clock)."""
        with self._lock:
            self._early[stimulus_id] = seconds_before

    # -- RangeProbe ---------------------------------------------------------------------

    def path_violations(self, scope: ProbeScope) -> tuple[PathViolation, ...]:
        now = self._clock.now()
        with self._lock:
            return tuple(v for v, w in self._violations if w.active(now))

    def target_health(self, scope: ProbeScope) -> tuple[TargetReading, ...]:
        now = self._clock.now()
        readings = []
        for target in scope.targets:
            healthy = True
            if self._provider is not None:
                node = self._provider.by_name(scope.reservation_id, target, (RANGE_NODE_KIND,))
                healthy = node is not None and node.running
            with self._lock:
                if any(name == target and w.active(now) for name, w in self._unhealthy):
                    healthy = False
            readings.append(TargetReading(target=target, healthy=healthy))
        return tuple(readings)

    def telemetry_sources(self, scope: ProbeScope) -> frozenset[tuple[str, str]]:
        now = self._clock.now()
        with self._lock:
            down = {name for name, w in self._outages if w.active(now)}
        return frozenset(s.key for s in scope.sources if s.source not in down)

    def clock_drift(self, scope: ProbeScope) -> tuple[DriftReading, ...]:
        now = self._clock.now()
        readings = []
        for ref in scope.sources:
            with self._lock:
                seconds = max(
                    (s for name, s, w in self._drifts if name == ref.source and w.active(now)),
                    default=0.0,
                )
            readings.append(DriftReading(source=ref.source, drift_seconds=seconds))
        return tuple(readings)

    def deployed_topology_hash(self, scope: ProbeScope) -> str:
        now = self._clock.now()
        with self._lock:
            for observed, window in self._config:
                if window.active(now):
                    return observed
        return scope.topology_hash

    def dut_observations(
        self, scope: ProbeScope, ground_truth: Sequence[GroundTruthRecord]
    ) -> tuple[SourcedObservation, ...]:
        duts = sorted(s.source for s in scope.sources if s.kind is ArtifactKind.DUT_EVIDENCE)
        if not duts:
            return ()
        out: list[SourcedObservation] = []
        for gt in sorted(ground_truth, key=lambda g: g.stimulus_id):
            if not gt.expect_detect:
                continue
            with self._lock:
                skip = gt.stimulus_id in self._missed
                early = self._early.get(gt.stimulus_id)
            if skip:
                continue
            endpoint = gt.category in {"atomic-red-team", "caldera"}
            preferred = [d for d in duts if d.startswith("edr") == endpoint]
            source = (preferred or duts)[0]
            rng = random.Random(
                int(derive_key("probe", str(self._seed), scope.run_id, gt.stimulus_id)[-16:], 16)
            )
            latency = timedelta(milliseconds=rng.randint(5, 250))
            observed_at = gt.sent_at - timedelta(seconds=early) if early else gt.sent_at + latency
            out.append(
                SourcedObservation(
                    source=source,
                    observation=DutObservation(
                        observation_id=f"obs-{gt.stimulus_id}",
                        phase=gt.phase,
                        decision=DutDecision.ALERTED,
                        observed_at=observed_at,
                        stimulus_id=gt.stimulus_id,
                    ),
                )
            )
        return tuple(out)
