"""The stimulus driver seam (plan §5.1).

Each stimulus adapter is split into *adapter logic* (the contract handlers and the shared
safety layer) and a :class:`StimulusDriver` that models one tool. The platform ships a
**simulated driver only**: it opens no socket, starts no subprocess and loads no real tool
library. It produces deterministic, seeded ground-truth records (counts, timing, outcomes)
from the run's inputs, so the same seed and inputs give a byte-identical record (plan §9).
A real driver for a real tool would implement the same protocol, behind an approved,
conformance-tested manifest -- never substituted silently (invariant 2).

Emulation content is identifiers and metadata only: ATT&CK technique IDs, profile and
planner names, declarative stream field specs and counters -- never payloads, packet
bytes, exploit code or commands.
"""

from __future__ import annotations

import random
from typing import Any, Protocol, runtime_checkable

from pydantic import Field

from cyberrange.adapters import AdapterRejectedError
from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.domain import (
    DomainModel,
    FrozenMap,
    JsonData,
    Name,
    SafeInt,
    derive_key,
)
from cyberrange.stimulus.records import GroundTruthRecord, StopReason
from cyberrange.stimulus.safety import PROFILE_NOT_APPROVED


class ResolvedConfig(DomainModel):
    """The validated profile and budgets bound to an engine by ``profile.configure``.

    Identifiers and declarative specs only; it is stored on the engine and re-used to
    regenerate ground truth, so it must be fully JSON-serialisable and secret-free.
    """

    profile: Name
    profile_version: str = "0"
    mode: str = "observation"
    seed: SafeInt = 0
    rate_pps: SafeInt | None = None
    duration_seconds: SafeInt = 1
    volume_bytes: SafeInt | None = None
    source_role: str | None = None
    destination_role: str | None = None
    targets: tuple[str, ...] = ()
    technique_ids: tuple[str, ...] = ()
    adversary_profile: str | None = None
    planner: str | None = None
    streams: tuple[FrozenMap[str, JsonData], ...] = ()
    snapshot_receipt_id: str | None = None
    extra: FrozenMap[str, JsonData] = Field(default_factory=dict)


@runtime_checkable
class StimulusDriver(Protocol):
    """One simulated tool behind the traffic/attack adapter contract."""

    name: str
    input_kinds: tuple[InputKind, ...]

    def manifest(self) -> CapabilityManifest:  # pragma: no cover - Protocol
        """The sealed, tool-specific capability manifest."""
        ...

    def validate_config(
        self, config: ResolvedConfig, targets: list[ProviderResource]
    ) -> None:  # pragma: no cover - Protocol
        """Tool-specific acceptance (allowlists, OS prerequisites, snapshot rule). Raises
        :class:`AdapterRejectedError` with a declared code; substitutes nothing."""
        ...

    def plan(
        self,
        config: ResolvedConfig,
        reservation_id: str,
        engine: str,
        *,
        elapsed_seconds: int,
        planned_seconds: int,
        stop_reason: StopReason,
    ) -> GroundTruthRecord:  # pragma: no cover - Protocol
        """The deterministic ground truth for ``elapsed_seconds`` of a planned
        ``planned_seconds`` run (``elapsed < planned`` is a partial record)."""
        ...


class SimulatedDriver:
    """Base for the four simulated drivers: seeded RNG and manifest plumbing."""

    name: str = "simulated"
    input_kinds: tuple[InputKind, ...] = ()

    def __init__(self, manifest: CapabilityManifest) -> None:
        self._manifest = manifest

    def manifest(self) -> CapabilityManifest:
        return self._manifest

    # -- determinism ----------------------------------------------------------------

    def rng(self, config: ResolvedConfig, *salt: Any) -> random.Random:
        """A seeded RNG keyed by the tool, profile and run inputs (never the wall clock)."""
        key = derive_key(
            "stimulus",
            self.name,
            config.profile,
            config.profile_version,
            str(config.seed),
            config.mode,
            str(config.rate_pps),
            str(config.volume_bytes),
            *config.targets,
            *config.technique_ids,
            str(config.adversary_profile),
            str(config.planner),
            *(str(s) for s in salt),
        )
        return random.Random(int(key.split(":", 1)[1], 16))

    def approve_profile(self, config: ResolvedConfig, approved: frozenset[str]) -> None:
        if config.profile not in approved:
            raise AdapterRejectedError(
                "profile is not in the approved allowlist for this engine",
                code=PROFILE_NOT_APPROVED,
                details={"profile": config.profile},
            )

    # -- subclasses implement -------------------------------------------------------

    def validate_config(
        self, config: ResolvedConfig, targets: list[ProviderResource]
    ) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def plan(
        self,
        config: ResolvedConfig,
        reservation_id: str,
        engine: str,
        *,
        elapsed_seconds: int,
        planned_seconds: int,
        stop_reason: StopReason,
    ) -> GroundTruthRecord:  # pragma: no cover - overridden
        raise NotImplementedError
