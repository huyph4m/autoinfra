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
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import Field, StringConstraints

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

_Version = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")]
_Mode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
_Role = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
_Ref = Annotated[str, StringConstraints(max_length=64)]


class ResolvedConfig(DomainModel):
    """The validated profile and budgets bound to an engine by ``profile.configure``.

    Identifiers and declarative specs only; it is stored on the engine and re-used to
    regenerate ground truth, so it must be fully JSON-serialisable and secret-free.
    """

    profile: Name
    profile_version: _Version = "0"
    mode: _Mode
    seed: SafeInt = 0
    rate_pps: SafeInt | None = None
    duration_seconds: SafeInt = 1
    volume_bytes: SafeInt | None = None
    source_role: _Role | None = None
    destination_role: _Role | None = None
    targets: Annotated[tuple[_Ref, ...], Field(max_length=64)] = ()
    technique_ids: Annotated[tuple[_Ref, ...], Field(max_length=64)] = ()
    adversary_profile: _Ref | None = None
    planner: _Ref | None = None
    streams: Annotated[tuple[FrozenMap[str, JsonData], ...], Field(max_length=32)] = ()
    snapshot_receipt_id: _Ref | None = None
    extra: FrozenMap[str, JsonData] = Field(default_factory=dict)


@runtime_checkable
class StimulusDriver(Protocol):
    """One simulated tool behind the traffic/attack adapter contract."""

    name: str
    input_kinds: tuple[InputKind, ...]
    default_mode: str

    def manifest(self) -> CapabilityManifest:  # pragma: no cover - Protocol
        """The sealed, tool-specific capability manifest."""
        ...

    def validate_config(
        self, config: ResolvedConfig, targets: list[ProviderResource]
    ) -> None:  # pragma: no cover - Protocol
        """Tool-specific acceptance (allowlists, OS prerequisites, snapshot rule). Raises
        :class:`AdapterRejectedError` with a declared code; substitutes nothing."""
        ...

    def implied_volume_bytes(self, config: ResolvedConfig) -> int:  # pragma: no cover - Protocol
        """The most bytes the configured run could generate over its full duration
        (rate x duration x frame size, or the tool's equivalent); 0 when not applicable."""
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

    @property
    def default_mode(self) -> str:
        """The mode used when a request names none: the manifest's first declared mode."""
        return self._manifest.tool.modes[0]

    def implied_volume_bytes(self, config: ResolvedConfig) -> int:
        return 0

    def volume_budget(self, config: ResolvedConfig) -> int | None:
        """The byte budget a run's counters must never exceed: the tighter of the request's
        ``volume_bytes`` and the manifest ceiling (``None`` when neither is set)."""
        bounds = [
            b
            for b in (config.volume_bytes, self._manifest.policy.safety_limits.max_volume_bytes)
            if b is not None
        ]
        return min(bounds) if bounds else None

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
