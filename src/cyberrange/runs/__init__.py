"""Run controller, signed run manifest and emergency stop (task T14; plan §6.2 steps 5-6,
§9, §10.3 steps 6-7).

Public surface (import from ``cyberrange.runs``)
    * **Controller** - :class:`RunController`: ``request_run`` (idempotent, ``Draft``),
      ``refresh_approvals`` (``Approved``), ``start`` (drives the run to ``Closed``),
      ``emergency_stop`` (operator stop at any point; a second stop is a no-op),
      ``finalize``, ``get`` / ``list_runs``, ``approval_decision``.
    * **Request and records** - :class:`RunRequest`, :class:`RunRecord`, :class:`RunResult`,
      :class:`EngineRecord`, :class:`PhaseRecord`, :class:`MonitorEvent`, :class:`StopInfo`,
      :class:`SafetyThresholds`, :class:`EndCondition`, :class:`MonitorKind`,
      :class:`Behaviour`.
    * **Manifest and signing** - :func:`build_manifest`, :func:`required_approver_roles`,
      :class:`Signer` (protocol), :class:`HmacSigner`, :func:`sign_manifest`,
      :func:`verify_manifest`.
    * **Stores** - :class:`RunStore` with :class:`InMemoryRunStore` and
      :class:`SqliteRunStore`.
    * **Seams with simulated backends** - :class:`RangeProbe` / :class:`SimulatedRangeProbe`
      (path, target health, telemetry, clock drift, deployed configuration, DUT
      observations), :class:`RunIdentityService` / :class:`InMemoryRunIdentityService`,
      :class:`SourceIsolator` / :class:`RecordingSourceIsolator`.
    * **Catalog** - :func:`load_run_catalog`: test cases and binding rules aligned with the
      real T11 stimulus manifests (the T12 catalog targets stand-in manifests).
    * **Snapshots** - :func:`verify_snapshot_receipt` (against the T13 reset checkpoint).

What the controller guarantees
    * A run cannot start without the approvals its policy requires, bound to the manifest
      content hash, and a verifying signature; any changed manifest field breaks both.
    * One correlation ID (the manifest's) is on every adapter context and receipt, audit
      event, T07 artifact, the scorecard and the evidence package.
    * Safety monitors run at every tick and between phases; each maps to its plan §9
      behaviour (see :class:`MonitorKind` / :class:`Behaviour`).
    * Evidence is exported before cleanup and never erased; telemetry loss, clock drift or a
      halted run yield ``invalid`` / ``partial`` / ``failed`` -- never a pass or a fail.
    * Cleanup acts only on engines this run attached and whose ground truth was exported.
"""

from cyberrange.runs.catalog import (
    RUN_BINDING_RULES_YAML,
    RUN_TEST_CASES_YAML,
    load_run_catalog,
)
from cyberrange.runs.containment import (
    ENGINE_CONTROL,
    InMemoryRunIdentityService,
    IsolationReceipt,
    RecordingSourceIsolator,
    RunIdentity,
    RunIdentityService,
    SourceIsolator,
)
from cyberrange.runs.controller import RunController, TickHook
from cyberrange.runs.errors import (
    AdapterCallError,
    ManifestIntegrityError,
    RunError,
    RunIdentityRevokedError,
    RunNotApprovedError,
    RunNotFoundError,
    RunPreconditionError,
    RunRequestConflictError,
    RunStateError,
)
from cyberrange.runs.manifest import build_manifest, required_approver_roles
from cyberrange.runs.models import (
    PROFILE_VERSION,
    Behaviour,
    EndCondition,
    EngineRecord,
    MonitorEvent,
    MonitorKind,
    PhaseRecord,
    RunFailure,
    RunRecord,
    RunRequest,
    RunResult,
    SafetyThresholds,
    StopInfo,
)
from cyberrange.runs.probe import (
    DriftReading,
    PathViolation,
    ProbeScope,
    RangeProbe,
    SimulatedRangeProbe,
    SourcedObservation,
    SourceRef,
    TargetReading,
)
from cyberrange.runs.signing import HMAC_SHA256, HmacSigner, Signer, sign_manifest, verify_manifest
from cyberrange.runs.snapshots import verify_snapshot_receipt
from cyberrange.runs.store import InMemoryRunStore, RunStore, SqliteRunStore

__all__ = [
    "ENGINE_CONTROL",
    "HMAC_SHA256",
    "PROFILE_VERSION",
    "RUN_BINDING_RULES_YAML",
    "RUN_TEST_CASES_YAML",
    "AdapterCallError",
    "Behaviour",
    "DriftReading",
    "EndCondition",
    "EngineRecord",
    "HmacSigner",
    "InMemoryRunIdentityService",
    "InMemoryRunStore",
    "IsolationReceipt",
    "ManifestIntegrityError",
    "MonitorEvent",
    "MonitorKind",
    "PathViolation",
    "PhaseRecord",
    "ProbeScope",
    "RangeProbe",
    "RecordingSourceIsolator",
    "RunController",
    "RunError",
    "RunFailure",
    "RunIdentity",
    "RunIdentityRevokedError",
    "RunIdentityService",
    "RunNotApprovedError",
    "RunNotFoundError",
    "RunPreconditionError",
    "RunRecord",
    "RunRequest",
    "RunRequestConflictError",
    "RunResult",
    "RunStateError",
    "RunStore",
    "SafetyThresholds",
    "Signer",
    "SimulatedRangeProbe",
    "SourceIsolator",
    "SourceRef",
    "SourcedObservation",
    "SqliteRunStore",
    "StopInfo",
    "TargetReading",
    "TickHook",
    "build_manifest",
    "load_run_catalog",
    "required_approver_roles",
    "sign_manifest",
    "verify_manifest",
    "verify_snapshot_receipt",
]
