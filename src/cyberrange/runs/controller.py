"""The run controller (plan §6.2 steps 5-6, §9, §10.3 steps 6-7).

Lifecycle (``RunState``) and what drives each step::

    Draft          request_run: manifest built from the approved plan, approval requested
    Approved       refresh_approvals: approvals bound to the manifest hash, manifest signed
    Planned        start: signature, approvals, pins and window re-verified
    Provisioning   runner identity issued, range-owned lab_data nodes planted, one engine
                   attached and configured per binding (snapshot receipts verified)
    Ready          dry health check passed (the ``health_check`` phase)
    Executing      baseline -> stimulus -> recovery -> cooldown on one synchronized timeline,
                   safety monitors evaluated at every tick and between phases
    Collecting     engines settled, ground truth exported before anything is cleaned up,
                   DUT / telemetry / target evidence stored in T07
    Scoring        qualification (T07 ``qualify``) and scorecard (``build_scorecard``)
    Cleaning       evidence package built and verified, adapters stopped, engines detached,
                   runner identity revoked
    Closed

Degraded, Invalid and Stopped can be entered from any earlier state; they all continue
through Cleaning to Closed, so evidence is collected, scored (as invalid/partial/failed,
never pass/fail) and packaged, and cleanup still runs (invariant 5).

One correlation ID (the manifest's) is on every ``WorkloadContext``, adapter receipt and
audit event, every T07 artifact, the scorecard and the evidence package.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from cyberrange.adapters import (
    AdapterError,
    AdapterRequest,
    ExecutionReceipt,
    HealthStatus,
    ReceiptStatus,
    WorkloadContext,
)
from cyberrange.adapters.backend import RangeNodeStore
from cyberrange.adapters.contract import Adapter
from cyberrange.adapters.manifest import InputKind
from cyberrange.adapters.model import ProviderResource
from cyberrange.adapters.store import ReceiptStore
from cyberrange.audit import AuditStore
from cyberrange.domain import (
    RANGE_LIFECYCLE,
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    Clock,
    ConflictError,
    CyberRangeError,
    EvidenceValidity,
    IdFactory,
    IdPrefix,
    Plane,
    PocSessionRequiredError,
    PolicyDeniedError,
    Principal,
    PrincipalKind,
    RangeState,
    Reservation,
    RevisionRef,
    Role,
    RunPhase,
    RunState,
    SafetyClass,
    StateMachine,
    TimeWindow,
    canonical_hash,
    canonical_json,
    derive_key,
    hash_bytes,
    run_state_machine,
)
from cyberrange.evidence import (
    ArtifactKind,
    ArtifactStore,
    ClockDriftSample,
    EvidencePackageBuilder,
    NewArtifact,
    ObservedSource,
    PhaseExecution,
    RecoveryResult,
    RequiredSource,
    RetentionClass,
    Scorecard,
    SinkCounters,
    TargetHealthSample,
    build_scorecard,
    qualify,
    recover_refused_artifacts,
    verify_package_dir,
)
from cyberrange.evidence import GroundTruthRecord as ScoredStimulus
from cyberrange.policy import (
    Action,
    ApprovalService,
    PolicyDecision,
    PolicyEngine,
    ResourceContext,
)
from cyberrange.runs import evidence as ev
from cyberrange.runs.containment import (
    RunIdentity,
    RunIdentityService,
    SourceIsolator,
)
from cyberrange.runs.errors import (
    AdapterCallError,
    ManifestIntegrityError,
    RunIdentityRevokedError,
    RunNotApprovedError,
    RunNotFoundError,
    RunPreconditionError,
    RunRequestConflictError,
    RunStateError,
)
from cyberrange.runs.manifest import build_manifest, required_approver_roles, total_phase_seconds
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
from cyberrange.runs.probe import ProbeScope, RangeProbe
from cyberrange.runs.signing import Signer, sign_manifest, verify_manifest
from cyberrange.runs.snapshots import Inventory, verify_snapshot_receipt
from cyberrange.runs.store import RunStore
from cyberrange.stimulus import RANGE_NODE_KIND, engine_status, plant_range_node
from cyberrange.stimulus import GroundTruthRecord as StimulusRecord
from cyberrange.testcases import StimulusPlan, TestCaseCatalog
from cyberrange.testcases.models import StimulusRequirement, TestCase
from cyberrange.topology import RevisionStatus
from cyberrange.workflow import WorkflowStore

TickHook = Callable[[str, RunPhase, int], None]
"""Called after every monitor tick: ``(run_id, phase, seconds_elapsed_in_phase)``."""

POC_SESSION_REQUIRED = PocSessionRequiredError.default_code


class PocGuard(Protocol):
    """Whether a reservation may be used by a direct (non-POC) caller."""

    def refuses(self, reservation_id: str) -> bool:
        """True when ``reservation_id`` is charter-bound (or cannot be shown not to be) and
        the current call is not inside the POC services' passage."""
        ...


_TIMELINE = (RunPhase.BASELINE, RunPhase.STIMULUS, RunPhase.RECOVERY, RunPhase.COOLDOWN)
_ENDPOINT_KINDS = {InputKind.ENDPOINT_ACTION, InputKind.ATTACK_TECHNIQUE}
_TRAFFIC_MODES = {"stl": "stl", "astf": "astf", "pcap": "pcap"}
_SERVICE = "run-controller"
_PLANTED_BY = "planted_by"  # attribute stamped on a range_node row a run planted (its owners)
_WORKLOAD_KINDS = ("vm", "container")  # what the compute adapter provisions per topology node
_CONTAINMENT_OPS = frozenset(
    {
        "lifecycle.stop",
        "stimulus.run.pause",
        "stimulus.results.export",
        "stimulus.engine.detach",
    }
)
"""Operations that make a run safer or preserve its evidence. They stay available after the
runner identity is revoked (revocation blocks new stimulus, not containment or export)."""
_EXCEPTIONAL = (RunState.DEGRADED, RunState.INVALID, RunState.STOPPED)
_HALTED = (RunState.INVALID, RunState.STOPPED)
_PRE_CLEANING = (
    RunState.DRAFT,
    RunState.APPROVED,
    RunState.PLANNED,
    RunState.PROVISIONING,
    RunState.READY,
    RunState.EXECUTING,
    RunState.COLLECTING,
    RunState.SCORING,
)


class _Halted(Exception):
    """Internal: the run was halted (stopped, invalidated, cleaning or closed) while the
    driver was between steps. A normal early exit, never an error."""


@dataclass(frozen=True)
class _Unstored:
    """Stands in for the stored-artifact metadata when the evidence store refused a write."""

    content_hash: str


READBACK_WINDOW = 4
"""Older artifacts re-verified per monitor sample (on top of every artifact stored since the
previous sample), so a sample's cost does not grow with the length of the run."""


def readback_batch(
    artifact_ids: Sequence[str], seen: int, cursor: int, window: int = READBACK_WINDOW
) -> tuple[list[str], int]:
    """The artifact IDs one sample verifies, and the cursor for the next sample.

    Always every ID stored since the last sample (``artifact_ids[seen:]``), plus up to
    ``window`` of the older ones taken round-robin from ``cursor``: every older artifact is
    therefore re-verified within ``ceil(older / window)`` samples."""
    fresh = list(artifact_ids[seen:])
    older = list(artifact_ids[:seen])
    if not older or window <= 0:
        return fresh, 0
    start = cursor % len(older)
    count = min(window, len(older))
    rotating = [older[(start + i) % len(older)] for i in range(count)]
    return fresh + rotating, (start + count) % len(older)


@dataclass
class _RunWork:
    """Per-run working state that lives only while the controller drives the run."""

    scope: ProbeScope
    required: tuple[RequiredSource, ...]
    thresholds: SafetyThresholds
    test_case: TestCase
    presence: dict[RunPhase, dict[tuple[str, str], bool]] = field(default_factory=dict)
    samples: dict[RunPhase, int] = field(default_factory=dict)
    drift: dict[tuple[RunPhase, str], float] = field(default_factory=dict)
    health_samples: list[TargetHealthSample] = field(default_factory=list)
    health_passed: bool = False
    health_hash: str | None = None
    artifacts: dict[str, tuple[ArtifactKind, bytes, str | None]] = field(default_factory=dict)
    artifact_ids: list[str] = field(default_factory=list)
    readback_seen: int = 0
    """How many of ``artifact_ids`` an earlier sample's read-back has already covered."""
    readback_cursor: int = 0
    """Where the rotating window over those older artifacts resumes."""
    invalid_phases: dict[RunPhase, list[str]] = field(default_factory=dict)
    interrupted: dict[RunPhase, str] = field(default_factory=dict)
    engines_started_at: datetime | None = None
    counter: int = 0
    exported: dict[str, StimulusRecord | None] = field(default_factory=dict)
    export_failed: set[str] = field(default_factory=set)
    unverified_exports: set[str] = field(default_factory=set)
    rejected_sources: set[str] = field(default_factory=set)
    flags: set[str] = field(default_factory=set)
    config_drift_notes: dict[RunPhase, list[str]] = field(default_factory=dict)
    store_failures: dict[str, str] = field(default_factory=dict)
    """Artifact name -> failure code, for every artifact the evidence store refused."""
    events: list[dict[str, Any]] = field(default_factory=list)

    def next(self) -> int:
        self.counter += 1
        return self.counter


class RunController:
    """Drives runs of resolved stimulus plans. See the module docstring."""

    def __init__(
        self,
        *,
        store: RunStore,
        adapters: Sequence[Adapter],
        catalog: TestCaseCatalog,
        policy: PolicyEngine,
        approvals: ApprovalService,
        signer: Signer,
        artifacts: ArtifactStore,
        audit: AuditStore,
        probe: RangeProbe,
        identities: RunIdentityService,
        isolator: SourceIsolator,
        provider: RangeNodeStore,
        clock: Clock,
        ids: IdFactory,
        package_root: str | Path,
        poc_guard: PocGuard,
        workflow_store: WorkflowStore | None = None,
        snapshot_stores: Sequence[ReceiptStore] = (),
        snapshot_inventory: Inventory | None = None,
        tick_hook: TickHook | None = None,
    ) -> None:
        self._poc_guard = poc_guard
        self._store = store
        self._adapters: dict[tuple[str, str], Adapter] = {}
        for a in adapters:
            if (a.name, a.site) in self._adapters:
                raise ValueError(f"adapter {a.name} is supplied twice for site {a.site}")
            self._adapters[(a.name, a.site)] = a
        self._catalog = catalog
        self._policy = policy
        self._approvals = approvals
        self._signer = signer
        self._artifacts = artifacts
        self._audit = audit
        self._probe = probe
        self._identities = identities
        self._isolator = isolator
        self._provider = provider
        self._clock = clock
        self._ids = ids
        self._package_root = Path(package_root)
        self._workflow = workflow_store
        self._snapshot_stores = tuple(snapshot_stores)
        self._snapshot_inventory = snapshot_inventory
        self._tick_hook = tick_hook
        self._lock = threading.RLock()
        self._active: set[str] = set()
        self._work: dict[str, _RunWork] = {}

    # ==================================================================================
    # Public API
    # ==================================================================================

    def get(self, run_id: str) -> RunRecord:
        record = self._store.get(run_id)
        if record is None:
            raise RunNotFoundError(f"run {run_id} does not exist", details={"run_id": run_id})
        return record

    def list_runs(self, tenant: str | None = None) -> tuple[RunRecord, ...]:
        return self._store.list(tenant)

    def recover_evidence(self, run_id: str, *, tenant: str, actor: str) -> RecoveryResult:
        """Re-ingest into the artifact store what it refused during this closed run (T35).

        Reads only the run's own verified, exported package; audited under the run's
        correlation ID. Storage is restored; the run's validity, result and package digest
        are not touched (an incomplete evidence chain stays ``INVALID``). A run of another
        tenant is "not found"; a run that is not closed, or has no package, is refused."""
        record = self.get(run_id)
        if record.tenant != tenant:
            raise RunNotFoundError(f"run {run_id} does not exist", details={"run_id": run_id})
        if record.state is not RunState.CLOSED or record.result is None:
            raise RunStateError(
                "evidence can be recovered only from a closed run", details={"run_id": run_id}
            )
        if (
            record.result.package_dir is None
            or record.result.package_id is None
            or record.result.package_digest is None
        ):
            raise RunPreconditionError(
                "the run has no exported evidence package", details={"run_id": run_id}
            )
        return recover_refused_artifacts(
            record.result.package_dir,
            store=self._artifacts,
            audit=self._audit,
            clock=self._clock,
            ids=self._ids,
            tenant=record.tenant,
            run_id=record.id,
            correlation_id=record.correlation_id,
            expected_package_id=record.result.package_id,
            expected_digest=record.result.package_digest,
            actor=actor,
        )

    def request_run(self, request: RunRequest) -> RunRecord:
        """Create a ``Draft`` run for ``request`` -- idempotently.

        A repeated request with the same ``(tenant, idempotency_key)`` returns the existing
        run in whatever state it is in (never a second run, never a second stimulus); the
        same key with a different request is a conflict.
        """
        self._refuse_poc(request.reservation_id, request.tenant, request.requested_by.id, "request")
        request_hash = canonical_hash(request)
        with self._lock:
            existing = self._store.find_by_key(request.tenant, request.idempotency_key)
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise RunRequestConflictError(
                        "the idempotency key was already used for a different run request",
                        details={"run_id": existing.id},
                    )
                return existing
            test_case_ref = self._validate_request(request)
            now = self._clock.now()
            run_id = self._ids.new_id(IdPrefix.RUN)
            correlation = request.correlation_id or self._ids.new_id(IdPrefix.CORRELATION)
            manifest = build_manifest(
                request,
                run_id=run_id,
                correlation_id=correlation,
                policy=self._policy.ref,
                test_case_ref=test_case_ref,
                now=now,
            )
            roles = required_approver_roles(self._policy, request.plan)
            approval_request_id = None
            if roles:
                approval = self._approvals.request(
                    requester=request.requested_by,
                    subject_type="run_manifest",
                    subject_id=run_id,
                    subject_hash=manifest.compute_hash(),
                    correlation_id=correlation,
                    safety_class=request.plan.safety_class,
                    required_roles=roles,
                    reason=f"run of {request.plan.test_case.test_case_id}",
                )
                approval_request_id = approval.id
            record = RunRecord(
                id=run_id,
                request=request,
                tenant=request.tenant,
                reservation_id=request.reservation_id,
                correlation_id=correlation,
                idempotency_key=request.idempotency_key,
                request_hash=request_hash,
                manifest=manifest,
                approval_request_id=approval_request_id,
                created_at=now,
                updated_at=now,
            )
            try:
                self._store.create(record)
            except ConflictError:
                # Another controller (another connection) won the race for this key.
                winner = self._store.find_by_key(request.tenant, request.idempotency_key)
                if winner is None:
                    raise
                if winner.request_hash != request_hash:
                    raise RunRequestConflictError(
                        "the idempotency key was already used for a different run request",
                        details={"run_id": winner.id},
                    ) from None
                return winner
            self._emit(
                record,
                "run.request",
                actor=request.requested_by.id,
                details={
                    "stimulus_plan_hash": manifest.stimulus_plan_hash,
                    "manifest_hash": manifest.compute_hash(),
                    "approval_request": approval_request_id or "",
                },
            )
            return record

    def approval_decision(self, run_id: str) -> PolicyDecision | None:
        """The approval service's decision for the run's *current* manifest hash (``None``
        when policy requires no approval)."""
        record = self.get(run_id)
        if record.approval_request_id is None:
            return None
        return self._approvals.evaluate(
            record.approval_request_id,
            principal=self._service_principal(record.tenant),
            subject_hash=record.manifest.compute_hash(),
        )

    def refresh_approvals(self, run_id: str) -> RunRecord:
        """Attach the approvals given so far to the manifest; when every required role is
        satisfied for exactly this manifest hash, sign it and move ``Draft`` -> ``Approved``.

        Approvals given for other content never attach (the domain model refuses them).
        Returns the record, still ``Draft`` while approvals are missing.
        """
        with self._lock:
            record = self.get(run_id)
            if record.state is not RunState.DRAFT:
                return record
            manifest = record.manifest
            if record.approval_request_id is not None:
                given = self._approvals.approvals(
                    record.approval_request_id,
                    principal=self._service_principal(record.tenant),
                )
                have = {a.approval_id for a in manifest.approvals}
                fresh = [
                    a.to_record()
                    for a in given
                    if a.subject_hash == manifest.compute_hash() and a.id not in have
                ]
                if fresh:
                    manifest = manifest.with_approvals(*fresh)
                    self._emit(
                        record,
                        "run.approval.attach",
                        actor=_SERVICE,
                        details={"approvals": [a.approval_id for a in fresh]},
                    )
            decision = self.approval_decision(run_id)
            if decision is not None and not decision.allowed:
                record = record.evolve(manifest=manifest, updated_at=self._clock.now())
                self._store.update(record)
                return record
            signed = sign_manifest(manifest, self._signer)
            record = record.evolve(
                manifest=signed,
                approved_manifest_hash=signed.compute_hash(),
                updated_at=self._clock.now(),
            )
            self._store.update(record)
            self._emit(
                record,
                "run.approve",
                actor=_SERVICE,
                details={
                    "manifest_hash": signed.compute_hash(),
                    "approvals": [a.approval_id for a in signed.approvals],
                },
            )
            self._transition(run_id, RunState.APPROVED, actor=_SERVICE, reason="approved")
            return self.get(run_id)

    def start(self, run_id: str, *, actor: str = _SERVICE) -> RunRecord:
        """Run an ``Approved`` run to ``Closed`` (synchronously, on this thread).

        Fails closed: a run without the required approvals bound to its manifest hash, or
        whose manifest signature no longer verifies, cannot start. Starting a run that has
        already started returns it unchanged (idempotent; no second stimulus).
        """
        self._refuse_poc(self.get(run_id).reservation_id, None, actor, "start", run_id=run_id)
        with self._lock:
            record = self.get(run_id)
            if record.state is not RunState.APPROVED:
                if record.state is RunState.DRAFT:
                    decision = self.approval_decision(run_id)
                    missing = () if decision is None else decision.required_approver_roles
                    self._emit(
                        record,
                        "run.start",
                        actor=actor,
                        outcome=AuditOutcome.DENIED,
                        details={"reason": "not_approved"},
                    )
                    raise RunNotApprovedError(
                        "the run has not been approved: required approvals bound to the "
                        "manifest hash are missing",
                        details={"run_id": run_id, "missing_roles": [r.value for r in missing]},
                    )
                return record
            try:
                self._verify_startable(record)
            except CyberRangeError as exc:
                self._emit(
                    record,
                    "run.start",
                    actor=actor,
                    outcome=AuditOutcome.DENIED,
                    details={"reason": exc.code},
                )
                raise
            self._transition(run_id, RunState.PLANNED, actor=actor, reason="start")
            self._emit(record, "run.start", actor=actor, details={})
            self._active.add(run_id)
        try:
            self._drive(run_id)
        finally:
            with self._lock:
                self._active.discard(run_id)
                self._work.pop(run_id, None)
        return self.get(run_id)

    def _refuse_poc(
        self,
        reservation_id: str,
        tenant: str | None,
        actor: str,
        operation: str,
        *,
        run_id: str | None = None,
    ) -> None:
        """Refuse (and audit) a direct call for a charter-bound reservation (task T29)."""
        if not self._poc_guard.refuses(reservation_id):
            return
        if tenant is None:
            tenant = self.get(run_id).tenant if run_id is not None else ""
        if tenant:
            self._audit.emit(
                AuditEvent.new(
                    clock=self._clock,
                    ids=self._ids,
                    actor=actor,
                    action=f"run.{operation}",
                    subject_type="reservation",
                    subject_id=reservation_id,
                    tenant=tenant,
                    correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                    outcome=AuditOutcome.DENIED,
                    details={"reason": POC_SESSION_REQUIRED},
                )
            )
        raise PocSessionRequiredError(
            "the reservation is bound to a POC charter: runs are requested and started "
            "through the POC session service only",
            details={"reservation_id": reservation_id},
        )

    def emergency_stop(
        self,
        run_id: str,
        *,
        principal: Principal,
        reason: str,
        reservation: Reservation | None = None,
    ) -> RunRecord:
        """Operator emergency stop, legal at any point (plan §9).

        Authorized as ``run.emergency_stop`` by the policy engine. It halts every running
        adapter of the run (results retained), moves the run to ``Stopped`` and lets cleanup
        finish. A second stop -- or a stop of a closed run -- is a no-op returning the
        record unchanged.
        """
        record = self.get(run_id)
        decision = self._policy.authorize(
            principal,
            Action.RUN_EMERGENCY_STOP,
            ResourceContext(
                tenant=record.tenant,
                resource_type="run",
                resource_id=run_id,
                site=record.request.site,
                reservation=reservation,
            ),
            at=self._clock.now(),
        )
        if not decision.allowed:
            self._emit(
                record,
                "run.emergency_stop",
                actor=principal.id,
                outcome=AuditOutcome.DENIED,
                details={"rules": list(decision.rule_ids)},
            )
            decision.enforce()
        with self._lock:
            record = self.get(run_id)
            if record.stop is not None or record.state is RunState.CLOSED:
                return record
            self._stop_run(run_id, source="operator", actor=principal.id, reason=reason)
            finalize = run_id not in self._active
        if finalize:
            # Nothing is driving this run (never started, or its driver is gone): finish it.
            self.finalize(run_id)
        return self.get(run_id)

    def finalize(self, run_id: str) -> RunRecord:
        """Finish a halted run that has no driver: collect, score, package and clean up."""
        with self._lock:
            record = self.get(run_id)
            if record.state is RunState.CLOSED or run_id in self._active:
                return record
            if record.state not in _EXCEPTIONAL and record.state is not RunState.CLEANING:
                raise RunStateError(
                    "only a halted run can be finalized without a driver",
                    details={"run_id": run_id, "state": record.state.value},
                )
            self._active.add(run_id)
        try:
            work = self._new_work(self.get(run_id))
            self._finalize(run_id, work)
        finally:
            with self._lock:
                self._active.discard(run_id)
        return self.get(run_id)

    # ==================================================================================
    # Request validation, approval, start checks
    # ==================================================================================

    def _validate_request(self, request: RunRequest) -> RevisionRef:
        plan = request.plan
        if plan.safety_class is SafetyClass.PROHIBITED:
            # Invariant 9: prohibited content is rejected with no override path.
            raise PolicyDeniedError(
                "prohibited content can never run", code="prohibited_safety_class"
            )
        if plan.tenant != request.tenant:
            raise RunPreconditionError(
                "the plan belongs to another tenant", code="plan_tenant_mismatch"
            )
        revision = request.topology_revision
        if revision.number is None or revision.status is not RevisionStatus.APPROVED:
            raise RunPreconditionError(
                "only an approved topology revision can run", code="topology_not_approved"
            )
        pinned = RevisionRef(
            id=revision.id, number=revision.number, content_hash=revision.content_hash
        )
        if pinned != plan.topology_revision:
            raise RunPreconditionError(
                "the topology revision is not the one the plan was resolved against",
                code="topology_revision_mismatch",
            )
        case = self._catalog.get(plan.test_case.test_case_id, plan.test_case.number)
        if case.content_hash != plan.test_case.content_hash:
            raise RunPreconditionError(
                "the test-case revision changed since the plan was resolved",
                code="test_case_revision_changed",
            )
        case.test_case.variant(plan.test_case.variant_id)
        known_nodes = {n.id for n in revision.topology.nodes}
        requirements = {r.id for r in case.test_case.requirements}
        for binding in plan.bindings:
            if binding.requirement_id not in requirements:
                raise RunPreconditionError(
                    "the plan binds a requirement the test case does not have",
                    code="unknown_requirement",
                    details={"requirement": binding.requirement_id},
                )
            if set(binding.destination_nodes) - known_nodes:
                raise RunPreconditionError(
                    "a binding targets a node that is not in the topology",
                    code="unknown_target_node",
                    details={"requirement": binding.requirement_id},
                )
        self._check_adapter_pins(plan, request.site)
        self._engine_specs(request, case.test_case)  # fails early on a missing snapshot receipt
        return RevisionRef(id=case.test_case_id, number=case.number, content_hash=case.content_hash)

    def _check_adapter_pins(self, plan: StimulusPlan, site: str) -> None:
        """Every pinned adapter must be present, at this site, with the pinned manifest
        hash. Nothing is substituted (invariant 2)."""
        for pin in plan.adapters:
            adapter = self._adapters.get((pin.name, site))
            if adapter is None and any(name == pin.name for name, _ in self._adapters):
                raise RunPreconditionError(
                    "a pinned adapter is bound to another site",
                    code="adapter_site_mismatch",
                    details={"adapter": pin.name},
                )
            if adapter is None or adapter.manifest.pin() != pin:
                raise RunPreconditionError(
                    "a pinned adapter is not available at the pinned version",
                    code="adapter_pin_mismatch",
                    details={"adapter": pin.name, "version": pin.version},
                )

    def _adapter(self, record: RunRecord, name: str) -> Adapter:
        """The adapter ``name`` bound to the run's site. Never one of another site's."""
        adapter = self._adapters.get((name, record.request.site))
        if adapter is None:
            raise RunPreconditionError(
                "no such adapter is bound to the run's site",
                code="adapter_site_mismatch",
                details={"adapter": name, "site": record.request.site},
            )
        return adapter

    def _verify_startable(self, record: RunRecord) -> None:
        manifest = record.manifest
        verify_manifest(manifest, self._signer)
        if record.approved_manifest_hash != manifest.compute_hash():
            raise ManifestIntegrityError(
                "the manifest changed after it was approved",
                code="manifest_changed_after_approval",
                details={"run_id": record.id},
            )
        self._verify_executed_content(record)
        roles = required_approver_roles(self._policy, record.request.plan)
        covered = {
            a.approver_role for a in manifest.approvals if a.subject_hash == manifest.compute_hash()
        }
        missing = [r for r in roles if r not in covered]
        decision = self.approval_decision(record.id)
        if missing or (decision is not None and not decision.allowed):
            raise RunNotApprovedError(
                "required approvals bound to this manifest hash are missing or no longer valid",
                code="run_approval_invalid",
                details={"missing_roles": [r.value for r in missing]},
            )
        if manifest.policy != self._policy.ref:
            raise RunPreconditionError(
                "the policy bundle changed since the run was approved",
                code="policy_changed",
            )
        self._check_adapter_pins(record.request.plan, record.request.site)
        now = self._clock.now()
        window = manifest.schedule.window
        if (
            not window.contains(now)
            or now + timedelta(seconds=total_phase_seconds(manifest)) > window.end
        ):
            raise RunPreconditionError(
                "the run cannot complete inside its schedule window",
                code="run_window_closed",
                details={
                    "window_start": window.start.isoformat(),
                    "window_end": window.end.isoformat(),
                },
            )

    def _verify_executed_content(self, record: RunRecord) -> None:
        """What the engines will execute is built from the stored request, so it must be
        exactly what the signed manifest pins: the plan hash, and every manifest field derived
        from the request (targets, profiles, adapters, limits, schedule, thresholds,
        ``expect_detect``) as :func:`build_manifest` would produce it again. The rest of the
        request (snapshot receipts, range) is covered by the request hash recorded at request
        time."""
        manifest = record.manifest
        request = record.request
        if (
            request.plan.compute_hash() != manifest.stimulus_plan_hash
            or canonical_hash(request) != record.request_hash
        ):
            raise ManifestIntegrityError(
                "the stored run request no longer matches the approved manifest",
                code="plan_changed_after_approval",
                details={"run_id": record.id},
            )
        pinned = request.topology_revision
        if (
            pinned.number is None
            or RevisionRef(id=pinned.id, number=pinned.number, content_hash=pinned.content_hash)
            != manifest.topology
        ):
            raise ManifestIntegrityError(
                "the stored topology revision is not the one the manifest pins",
                code="plan_changed_after_approval",
                details={"run_id": record.id},
            )
        rebuilt = build_manifest(
            request,
            run_id=manifest.run_id,
            correlation_id=manifest.correlation_id,
            policy=manifest.policy,
            test_case_ref=manifest.test_case,
            now=manifest.created_at,
        )
        if rebuilt.compute_hash() != manifest.compute_hash():
            raise ManifestIntegrityError(
                "the executed content derived from the run request differs from the manifest",
                code="plan_changed_after_approval",
                details={"run_id": record.id},
            )

    # ==================================================================================
    # Driving a run
    # ==================================================================================

    def _drive(self, run_id: str) -> None:
        record = self.get(run_id)
        work = self._new_work(record)
        with self._lock:
            self._work[run_id] = work
        try:
            if not self._halted(run_id) and self._provision(run_id, work):
                self._execute(run_id, work)
        except _Halted:
            pass  # stopped while between steps: finish normally below
        except BaseException as exc:
            # An unexpected error must not skip evidence or cleanup: record it, mark the run
            # invalid, finish, and re-raise.
            self._fail(run_id, "controller", exc)
            self._halt_to(run_id, RunState.INVALID, "unexpected error", EndCondition.INVALID)
            self._finalize(run_id, work)
            raise
        self._finalize(run_id, work)

    def _new_work(self, record: RunRecord) -> _RunWork:
        test_case = self._catalog.get(
            record.request.plan.test_case.test_case_id, record.request.plan.test_case.number
        ).test_case
        engines = record.engines or tuple(self._engine_specs(record.request, test_case))
        required = ev.build_requirements(record.request.plan, engines)
        thresholds = SafetyThresholds.from_parameters(record.manifest.parameters)
        scope = ProbeScope(
            run_id=record.id,
            reservation_id=record.reservation_id,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
            targets=record.manifest.targets,
            sources=tuple(
                s for s in ev.source_refs(required) if s.kind is not ArtifactKind.GROUND_TRUTH
            ),
            topology_hash=record.manifest.topology.content_hash,
        )
        ev.assert_enforceable(required, [p.phase for p in record.manifest.schedule.phases])
        return _RunWork(scope=scope, required=required, thresholds=thresholds, test_case=test_case)

    # -- provisioning -------------------------------------------------------------------

    def _provision(self, run_id: str, work: _RunWork) -> bool:
        self._advance(run_id, RunState.PROVISIONING, reason="provision")
        record = self.get(run_id)
        try:
            identity = self._identities.issue(
                run_id=run_id, tenant=record.tenant, reservation_id=record.reservation_id
            )
            self._mutate(run_id, identity=identity.name)
            specs = self._engine_specs(record.request, work.test_case)
            self._verify_targets_provisioned(record, specs)
            self._plant_targets(record)
            self._verify_snapshots(record, specs)
            for spec in specs:
                with self._lock:
                    attached = self._attach_engine(record, spec)
                    # Recorded atomically with the attach, so cleanup reaches it even if
                    # configure fails or a stop lands next.
                    self._mutate(run_id, engines=(*self.get(run_id).engines, attached))
                self._configure_engine(record, attached, work)
        except (CyberRangeError, AdapterError) as exc:
            self._fail(run_id, "provision", exc)
            self._halt_to(run_id, RunState.INVALID, "provisioning failed", EndCondition.INVALID)
            return False
        return self._dry_health_check(run_id, work)

    def _provisioned_workload(self, record: RunRecord, node_id: str) -> bool:
        """True when the range lifecycle created a VM/container named ``node_id`` for this
        reservation and tenant, is completely provisioned (a partial row is refused) and is
        powered on (a stopped workload is not a usable stimulus target).
        Every row of the reservation is considered, not the first name match, so a
        same-named row of another tenant cannot mask it (the provider's truth, not intent)."""
        return any(
            row.name == node_id
            and row.tenant == record.tenant
            and row.state == "present"
            and row.running
            for row in self._provider.inventory(record.reservation_id, kinds=_WORKLOAD_KINDS)
        )

    def _verify_targets_provisioned(self, record: RunRecord, specs: Sequence[EngineRecord]) -> None:
        """Refuse, before anything is planted or attached, a stimulus target the lifecycle
        did not provision for this reservation (fail closed, invariant 1)."""
        missing = sorted(
            {t for spec in specs for t in spec.targets if not self._provisioned_workload(record, t)}
        )
        if missing:
            raise RunPreconditionError(
                "a stimulus target is not a node the range lifecycle provisioned for this "
                "reservation",
                code="target_not_provisioned",
                details={"targets": missing, "reservation_id": record.reservation_id},
            )

    def _plant_targets(self, record: RunRecord) -> None:
        """Plant the reserved topology's provisioned, range-owned ``lab_data`` nodes.

        Only nodes the topology marks range-owned on the lab-data plane *and* that the
        lifecycle provisioned are planted; any other node stays absent, so a stimulus aimed
        at it is rejected by the adapter. A row this run plants is stamped with the run id
        (``planted_by``); a run that finds a row planted by another live run co-owns it. A
        row planted by anyone else is never stamped, and so never removed
        (:meth:`_unplant_targets`; invariant 3)."""
        with self._lock:
            for node in record.request.topology_revision.topology.nodes:
                if not node.range_owned or node.plane is not Plane.LAB_DATA:
                    continue
                if not self._provisioned_workload(record, node.id):
                    continue
                existing = self._provider.by_name(
                    record.reservation_id, node.id, (RANGE_NODE_KIND,)
                )
                if existing is None:
                    planted = plant_range_node(
                        self._provider,
                        record.reservation_id,
                        node.id,
                        tenant=record.tenant,
                        os=node.os,
                    )
                    self._set_planters(planted, (record.id,))
                else:
                    owners = _planters(existing)
                    if owners and record.id not in owners:
                        self._set_planters(existing, (*owners, record.id))

    def _set_planters(self, resource: ProviderResource, owners: tuple[str, ...]) -> None:
        self._provider.replace(
            resource.evolve(attributes={**resource.attributes, _PLANTED_BY: sorted(owners)})
        )

    def _unplant_targets(self, record: RunRecord) -> list[str]:
        """Remove the range-node rows this run planted, in this run's reservation only.

        A row co-owned by another live run only loses this run's claim; a row carrying no
        ``planted_by`` stamp (not planted by a run) is left alone. Returns removed names."""
        removed: list[str] = []
        with self._lock:
            for row in self._provider.inventory(record.reservation_id, kinds=(RANGE_NODE_KIND,)):
                owners = list(_planters(row))
                if record.id not in owners:
                    continue
                owners.remove(record.id)
                if owners:
                    self._set_planters(row, tuple(owners))
                else:
                    self._provider.remove(row.id)
                    removed.append(row.name)
        return removed

    def _engine_specs(self, request: RunRequest, test_case: TestCase) -> list[EngineRecord]:
        """One engine per binding (one per target for a snapshot-before technique, so each
        has its own verified snapshot receipt). Raises before anything is created if a
        snapshot receipt is missing."""
        specs: list[EngineRecord] = []
        for binding in sorted(request.plan.bindings, key=lambda b: b.requirement_id):
            requirement = _requirement(test_case, binding.requirement_id)
            expect = request.expect_detect.get(
                binding.requirement_id, ev.default_expect_detect(binding.input_kind.value)
            )
            duration = binding.duration_seconds or _stimulus_seconds(request.plan)
            common: dict[str, Any] = {
                "adapter": binding.adapter.name,
                "requirement_id": binding.requirement_id,
                "input_kind": binding.input_kind.value,
                "duration_seconds": duration,
                "expect_detect": expect,
            }
            if not requirement.snapshot_required:
                specs.append(
                    EngineRecord.parse(
                        {
                            **common,
                            "name": binding.requirement_id,
                            "targets": binding.destination_nodes,
                        }
                    )
                )
                continue
            for node in binding.destination_nodes:
                receipt = request.snapshot_receipts.get(node)
                if receipt is None:
                    raise RunPreconditionError(
                        "a snapshot-before technique needs a snapshot receipt for every target",
                        code="snapshot_receipt_required",
                        details={"node": node, "requirement": binding.requirement_id},
                    )
                specs.append(
                    EngineRecord.parse(
                        {
                            **common,
                            "name": f"{binding.requirement_id}-{node}",
                            "targets": (node,),
                            "snapshot_receipt_id": receipt,
                        }
                    )
                )
        return specs

    def _verify_snapshots(self, record: RunRecord, specs: Sequence[EngineRecord]) -> None:
        needing = [s for s in specs if s.snapshot_receipt_id is not None]
        if not needing:
            return
        request = record.request
        if request.range_id is None or self._workflow is None:
            raise RunPreconditionError(
                "a snapshot-before technique needs the Active range and its reset checkpoint",
                code="range_required",
            )
        range_record = self._workflow.get_range(request.range_id)
        if (
            range_record is None
            or range_record.tenant != record.tenant
            or range_record.reservation_id != record.reservation_id
            or range_record.checkpoint is None
        ):
            raise RunPreconditionError(
                "the range is unknown, belongs to another reservation, or has no reset checkpoint",
                code="range_checkpoint_missing",
            )
        machine = StateMachine.restore(
            RANGE_LIFECYCLE,
            self._clock,
            subject_id=range_record.id,
            history=self._workflow.transitions(range_record.id),
        )
        if machine.state is not RangeState.ACTIVE:
            raise RunPreconditionError(
                "the range is not Active",
                code="range_not_active",
                details={"state": machine.state.value},
            )
        for spec in needing:
            assert spec.snapshot_receipt_id is not None
            verify_snapshot_receipt(
                receipt_id=spec.snapshot_receipt_id,
                node=spec.targets[0],
                reservation_id=record.reservation_id,
                tenant=record.tenant,
                checkpoint=range_record.checkpoint,
                stores=self._snapshot_stores,
                now=self._clock.now(),
                inventory=self._snapshot_inventory,
            )

    def _binding(self, record: RunRecord, spec: EngineRecord) -> Any:
        return next(
            b for b in record.request.plan.bindings if b.requirement_id == spec.requirement_id
        )

    def _attach_engine(self, record: RunRecord, spec: EngineRecord) -> EngineRecord:
        binding = self._binding(record, spec)
        attach: dict[str, Any] = {}
        if binding.input_kind is InputKind.ADVERSARY_PROFILE:
            attach["agents"] = list(spec.targets)
        else:
            attach["targets"] = list(spec.targets)
            if binding.input_kind not in _ENDPOINT_KINDS and binding.source_role is not None:
                attach["roles"] = [binding.source_role.value]
        receipt = self._call(
            record,
            self._adapter(record, spec.adapter),
            "stimulus.engine.attach",
            ("attach", spec.name),
            target=spec.name,
            parameters=attach,
        )
        resource_id = receipt.resources_created[0].id if receipt.resources_created else None
        return spec.evolve(resource_id=resource_id)

    def _configure_engine(self, record: RunRecord, spec: EngineRecord, work: _RunWork) -> None:
        binding = self._binding(record, spec)
        requirement = _requirement(work.test_case, spec.requirement_id)
        kind = binding.input_kind
        profile = binding.profile
        assert profile is not None  # build_manifest refuses a binding without a profile
        config: dict[str, Any] = {
            "profile": profile,
            "profile_version": PROFILE_VERSION,
            "seed": record.manifest.seed,
            "duration_seconds": spec.duration_seconds,
            "targets": list(spec.targets),
        }
        if binding.source_role is not None:
            config["source_role"] = binding.source_role.value
        if binding.destination_role is not None:
            config["destination_role"] = binding.destination_role.value
        if binding.rate_ceiling_pps is not None:
            config["rate_pps"] = binding.rate_ceiling_pps
        if binding.volume_bytes is not None:
            config["volume_bytes"] = binding.volume_bytes
        if kind in (InputKind.TRAFFIC_PROFILE, InputKind.PCAP):
            mode = _TRAFFIC_MODES.get(profile.split("-", 1)[0])
            if mode is not None:
                config["mode"] = mode
        elif kind is InputKind.CRAFTED_STREAM:
            config["streams"] = _streams(requirement)
        elif kind in _ENDPOINT_KINDS:
            config["technique_ids"] = list(requirement.technique_ids)
            if spec.snapshot_receipt_id is not None:
                config["snapshot_receipt_id"] = spec.snapshot_receipt_id
        elif kind is InputKind.ADVERSARY_PROFILE:
            config["adversary_profile"] = requirement.adversary_profile
            if requirement.planner is not None:
                config["planner"] = requirement.planner
        self._call(
            record,
            self._adapter(record, spec.adapter),
            "stimulus.profile.configure",
            ("configure", spec.name),
            target=spec.name,
            parameters=config,
        )

    # -- dry health check ---------------------------------------------------------------

    def _dry_health_check(self, run_id: str, work: _RunWork) -> bool:
        record = self.get(run_id)
        seconds = work.thresholds.health_check_seconds
        started = self._begin_phase(run_id, RunPhase.HEALTH_CHECK, seconds)
        self._clock.sleep(seconds)
        failing: list[str] = []
        for name in sorted({e.adapter for e in record.engines}):
            if self._adapter(record, name).health().status is not HealthStatus.HEALTHY:
                failing.append(f"adapter_health:{name}")
        for engine in record.engines:
            state = self._engine_state(record, engine)
            if state != "configured":
                failing.append(f"engine_not_ready:{engine.name}")
        failing += self._probe_problems(work, RunPhase.HEALTH_CHECK, record)
        violations = self._probe.path_violations(work.scope)
        passed = not failing
        report = {
            "phase": "health_check",
            "passed": passed,
            "failing": sorted(failing),
            "adapters": sorted({e.adapter for e in record.engines}),
            "engines": sorted(e.name for e in record.engines),
        }
        stored = self._store_artifact(
            record, work, "health_check.json", ArtifactKind.OTHER, _json(report), source=_SERVICE
        )
        work.health_passed = passed
        work.health_hash = stored.content_hash
        self._end_phase(
            run_id,
            RunPhase.HEALTH_CHECK,
            started,
            note=None if passed else "dry health check failed: " + ", ".join(sorted(failing)),
        )
        if violations:
            # A path violation in the dry run gets the same section 9 behaviour as later:
            # stop, revoke the runner identity, isolate the source, keep the evidence.
            subjects = sorted({f"{v.source}->{v.destination}" for v in violations})
            self._handle_path_violation(run_id, RunPhase.HEALTH_CHECK, work, subjects, violations)
        if not passed:
            self._record_failure(
                run_id, "health_check", "health_check_failed", ", ".join(sorted(failing))
            )
            self._halt_to(run_id, RunState.INVALID, "dry health check failed", EndCondition.INVALID)
            return False
        self._advance(run_id, RunState.READY, reason="dry health check passed")
        return True

    def _probe_problems(self, work: _RunWork, phase: RunPhase, record: RunRecord) -> list[str]:
        """Every unsafe or unqualified condition the probe reports right now."""
        problems: list[str] = []
        if self._probe.path_violations(work.scope):
            problems.append("traffic_path")
        readings = self._probe.target_health(work.scope)
        if readings:
            ratio = sum(1 for r in readings if r.healthy) / len(readings)
            if ratio < work.thresholds.min_target_health_ratio:
                problems.append("target_health")
        present = self._probe.telemetry_sources(work.scope)
        for req in work.required:
            if req.kind in (ArtifactKind.OTHER, ArtifactKind.GROUND_TRUTH):
                continue
            if req.key not in present:
                problems.append(f"telemetry:{req.source}")
        for drift in self._probe.clock_drift(work.scope):
            if drift.drift_seconds > work.thresholds.max_clock_drift_seconds:
                problems.append(f"clock_drift:{drift.source}")
        if self._config_drift(record, work):
            problems.append("config_drift")
        return problems

    # -- executing the timeline ---------------------------------------------------------

    def _execute(self, run_id: str, work: _RunWork) -> bool:
        record = self.get(run_id)
        self._advance(run_id, RunState.EXECUTING, reason="execute")
        plan_phases = {p.phase: p.duration_seconds for p in record.request.plan.phases}
        for phase in _TIMELINE:
            if self._halted(run_id):
                break
            if phase is RunPhase.STIMULUS and not self._start_engines(run_id, work):
                break
            self._run_phase(run_id, phase, plan_phases[phase], work)
        return not self._halted(run_id)

    def _start_engines(self, run_id: str, work: _RunWork) -> bool:
        record = self.get(run_id)
        try:
            for engine in record.engines:
                self._call(
                    record,
                    self._adapter(record, engine.adapter),
                    "stimulus.run.start",
                    ("start", engine.name),
                    target=engine.name,
                )
        except (CyberRangeError, AdapterError) as exc:
            self._fail(run_id, "start", exc)
            self._halt_engines(
                run_id, work, source="provisioning", actor=_SERVICE, reason="start failed"
            )
            self._halt_to(run_id, RunState.INVALID, "stimulus start failed", EndCondition.INVALID)
            return False
        work.engines_started_at = self._clock.now()
        return True

    def _run_phase(self, run_id: str, phase: RunPhase, seconds: int, work: _RunWork) -> None:
        started = self._begin_phase(run_id, phase, seconds)
        interval = work.thresholds.monitor_interval_seconds
        elapsed = 0
        try:
            while elapsed < seconds and not self._halted(run_id):
                step = min(interval, seconds - elapsed)
                self._clock.sleep(step)
                elapsed += step
                self._tick(run_id, phase, elapsed)
                if self._halted(run_id):
                    break
                elapsed += self._sample(run_id, phase, work)
        except _Halted:
            pass  # stopped between steps: the phase ends interrupted, below
        halted = self._halted(run_id)
        if not halted:
            self._settle(run_id, phase, work)
        note = self._interruption_note(run_id) if halted else None
        if note is not None:
            work.interrupted[phase] = note
        self._end_phase(run_id, phase, started, note=note)

    def _interruption_note(self, run_id: str) -> str:
        record = self.get(run_id)
        if record.stop is not None:
            return f"phase interrupted: {record.stop.reason}"
        if record.monitor_events:
            return f"phase interrupted: {record.monitor_events[-1].detail}"
        return "phase interrupted: run halted"

    def _tick(self, run_id: str, phase: RunPhase, elapsed: int) -> None:
        if self._tick_hook is not None:
            self._tick_hook(run_id, phase, elapsed)

    def _settle(self, run_id: str, phase: RunPhase, work: _RunWork) -> None:
        """A settling call per adapter at phase end: T11 records a run's self-stop when the
        next call for the reservation arrives, so the controller always issues one."""
        record = self.get(run_id)
        for name in sorted({e.adapter for e in record.engines}):
            engine = next(e for e in record.engines if e.adapter == name)
            self._call(
                record,
                self._adapter(record, name),
                "stimulus.results.export",
                ("settle", phase.value, name),
                target=engine.name,
            )

    # -- monitors -----------------------------------------------------------------------

    def _sample(self, run_id: str, phase: RunPhase, work: _RunWork) -> int:
        """Evaluate every monitor once; returns seconds spent paused."""
        record = self.get(run_id)
        now = self._clock.now()
        scope = work.scope
        work.samples[phase] = work.samples.get(phase, 0) + 1

        violations = self._probe.path_violations(scope)
        readings = self._probe.target_health(scope)
        present = self._probe.telemetry_sources(scope)
        drifts = self._probe.clock_drift(scope)

        if readings:
            work.health_samples.append(
                TargetHealthSample(phase=phase, at=now, healthy=all(r.healthy for r in readings))
            )
        flags = work.presence.setdefault(phase, {})
        missing: list[str] = []
        for req in work.required:
            if req.kind in (ArtifactKind.OTHER, ArtifactKind.GROUND_TRUTH) or not req.applies_to(
                phase
            ):
                continue
            ok = req.key in present
            flags[req.key] = flags.get(req.key, True) and ok
            if not ok:
                missing.append(req.source)
        over: list[str] = []
        for drift in drifts:
            key = (phase, drift.source)
            work.drift[key] = max(work.drift.get(key, 0.0), drift.drift_seconds)
            if drift.drift_seconds > work.thresholds.max_clock_drift_seconds:
                over.append(drift.source)

        drift_items = self._config_drift(record, work)
        store_failed = self._check_store(run_id, work)

        # 1. traffic path violation: emergency stop, revoke runner identity, isolate source
        unhealthy: list[str] = []
        ratio = 1.0
        if readings:
            ratio = sum(1 for r in readings if r.healthy) / len(readings)
            if ratio < work.thresholds.min_target_health_ratio:
                unhealthy = sorted(r.target for r in readings if not r.healthy)
        if violations:
            subjects = sorted({f"{v.source}->{v.destination}" for v in violations})
            self._handle_path_violation(
                run_id,
                phase,
                work,
                subjects,
                violations,
                then=lambda: self._record_coincident(
                    run_id,
                    phase,
                    work,
                    unhealthy,
                    missing,
                    over,
                    ratio,
                    drift=drift_items,
                    store=store_failed,
                ),
            )
            return 0
        # 2. target health below threshold: stop the stimulus, phase invalid
        if unhealthy:
            self._handle_stop_invalidate(
                run_id,
                phase,
                work,
                MonitorKind.TARGET_HEALTH,
                unhealthy,
                f"target health {ratio:.2f} is below {work.thresholds.min_target_health_ratio}",
                then=lambda: self._record_coincident(
                    run_id,
                    phase,
                    work,
                    [],
                    missing,
                    over,
                    ratio,
                    skip_health=True,
                    drift=drift_items,
                    store=store_failed,
                ),
            )
            return 0
        # 3. product configuration drift versus the manifest (plan 10.4): stop immediately,
        # phase invalid. The manifest stays the record of what was pinned; the drift is noted
        # in the qualification reasons and the evidence is kept.
        if drift_items:
            work.flags.add("config_drift")
            work.config_drift_notes.setdefault(phase, []).extend(drift_items)
            self._handle_stop_invalidate(
                run_id,
                phase,
                work,
                MonitorKind.CONFIG_DRIFT,
                drift_items,
                "configuration drifted from the manifest: " + ", ".join(drift_items),
                then=lambda: self._record_coincident(
                    run_id,
                    phase,
                    work,
                    [],
                    missing,
                    over,
                    ratio,
                    skip_health=True,
                    store=store_failed,
                ),
            )
            return 0
        # 4. evidence store failure (plan 10.4: evidence collection fails): stop, phase invalid
        if store_failed:
            self._handle_stop_invalidate(
                run_id,
                phase,
                work,
                MonitorKind.EVIDENCE_STORE,
                store_failed,
                "evidence store failed: " + ", ".join(store_failed),
                then=lambda: self._record_coincident(
                    run_id, phase, work, [], missing, over, ratio, skip_health=True
                ),
            )
            return 0
        # 5./6. telemetry loss or clock drift: pause, resume only if qualification is restored
        consumed = 0
        if missing or over:
            consumed = self._handle_pause(
                run_id, phase, work, sorted(set(missing)), sorted(set(over))
            )
            if self._halted(run_id):
                return consumed
        return consumed

    def _record_coincident(
        self,
        run_id: str,
        phase: RunPhase,
        work: _RunWork,
        unhealthy: list[str],
        missing: list[str],
        over: list[str],
        ratio: float,
        skip_health: bool = False,
        drift: list[str] | None = None,
        store: list[str] | None = None,
    ) -> None:
        """Every monitor that fired in the same sample is recorded, not just the one whose
        behaviour wins (a stop pre-empts a pause)."""
        note = " (same sample as a higher-priority trigger)"
        if drift:
            self._record_event(
                run_id,
                MonitorKind.CONFIG_DRIFT,
                Behaviour.STOP_INVALIDATE,
                phase,
                drift,
                "configuration drifted from the manifest: " + ", ".join(drift) + note,
            )
            work.flags.add("config_drift")
            work.config_drift_notes.setdefault(phase, []).extend(drift)
        if store:
            self._record_event(
                run_id,
                MonitorKind.EVIDENCE_STORE,
                Behaviour.STOP_INVALIDATE,
                phase,
                store,
                "evidence store failed: " + ", ".join(store) + note,
            )
        if unhealthy and not skip_health:
            self._record_event(
                run_id,
                MonitorKind.TARGET_HEALTH,
                Behaviour.STOP_INVALIDATE,
                phase,
                unhealthy,
                f"target health {ratio:.2f} is below threshold" + note,
            )
        if missing:
            self._record_event(
                run_id,
                MonitorKind.TELEMETRY_LOSS,
                Behaviour.PAUSE_INVALIDATE,
                phase,
                sorted(set(missing)),
                "telemetry lost: " + ", ".join(sorted(set(missing))) + note,
            )
        if over:
            self._record_event(
                run_id,
                MonitorKind.CLOCK_DRIFT,
                Behaviour.PAUSE_INVALIDATE,
                phase,
                sorted(set(over)),
                "clock drift above threshold: " + ", ".join(sorted(set(over))) + note,
            )

    def _handle_path_violation(
        self,
        run_id: str,
        phase: RunPhase,
        work: _RunWork,
        subjects: list[str],
        violations: Any,
        then: Callable[[], None] | None = None,
    ) -> None:
        # Events are recorded in priority order: this one decides the outcome, so it is first.
        self._record_event(
            run_id,
            MonitorKind.TRAFFIC_PATH,
            Behaviour.STOP_REVOKE_ISOLATE,
            phase,
            subjects,
            "traffic-path violation: emergency stop, runner identity revoked, source isolated",
        )
        if then is not None:
            then()
        record = self.get(run_id)
        sources = sorted(
            {v.source for v in violations}
            | {n for b in record.request.plan.bindings for n in b.source_nodes}
        )
        self._stop_run(
            run_id,
            source="monitor",
            actor=_SERVICE,
            reason="traffic-path violation",
            monitor_work=work,
        )
        work.invalid_phases.setdefault(phase, []).append("traffic-path violation")
        self._revoke_identity(run_id, reason="traffic-path violation")
        self._attempt(run_id, "isolate_source", lambda: self._isolate(run_id, sources))

    def _handle_stop_invalidate(
        self,
        run_id: str,
        phase: RunPhase,
        work: _RunWork,
        kind: MonitorKind,
        subjects: list[str],
        reason: str,
        then: Callable[[], None] | None = None,
    ) -> None:
        self._record_event(run_id, kind, Behaviour.STOP_INVALIDATE, phase, subjects, reason)
        if then is not None:
            then()
        work.invalid_phases.setdefault(phase, []).append(reason)
        self._halt_engines(run_id, work, source="monitor", actor=_SERVICE, reason=reason)
        self._halt_to(run_id, RunState.INVALID, reason, EndCondition.INVALID)

    def _handle_pause(
        self, run_id: str, phase: RunPhase, work: _RunWork, missing: list[str], over: list[str]
    ) -> int:
        details: list[str] = []
        events = []
        if missing:
            text = "telemetry lost: " + ", ".join(missing)
            details.append(text)
            events.append(
                self._record_event(
                    run_id,
                    MonitorKind.TELEMETRY_LOSS,
                    Behaviour.PAUSE_INVALIDATE,
                    phase,
                    missing,
                    text,
                )
            )
        if over:
            text = "clock drift above threshold: " + ", ".join(over)
            details.append(text)
            events.append(
                self._record_event(
                    run_id, MonitorKind.CLOCK_DRIFT, Behaviour.PAUSE_INVALIDATE, phase, over, text
                )
            )
        detail = "; ".join(details)
        record = self.get(run_id)
        paused = self._pause_engines(record, work)
        self._advance(run_id, RunState.DEGRADED, reason=detail)
        self._note_condition(run_id, EndCondition.DEGRADED)
        grace = work.thresholds.recovery_grace_seconds
        interval = work.thresholds.monitor_interval_seconds
        waited = 0
        restored = False
        while waited < grace:
            step = min(interval, grace - waited)
            self._clock.sleep(step)
            waited += step
            self._tick(run_id, phase, waited)
            if self.get(run_id).state is not RunState.DEGRADED:
                return waited  # an operator stop (or escalation) took over
            present = self._probe.telemetry_sources(work.scope)
            drifts = self._probe.clock_drift(work.scope)
            for d in drifts:
                key = (phase, d.source)
                work.drift[key] = max(work.drift.get(key, 0.0), d.drift_seconds)
            if all(
                r.key in present
                for r in work.required
                if r.kind not in (ArtifactKind.OTHER, ArtifactKind.GROUND_TRUTH)
                and r.applies_to(phase)
            ) and all(d.drift_seconds <= work.thresholds.max_clock_drift_seconds for d in drifts):
                restored = True
                break
        if restored:
            self._resume_engines(self.get(run_id), work, paused)
            self._advance(run_id, RunState.EXECUTING, reason="evidence restored")
            for event in events:
                self._replace_event(run_id, event.sequence, resolved=True)
            work.flags.add("evidence_gap")
        else:
            work.invalid_phases.setdefault(phase, []).append(detail + " (not restored)")
            self._halt_engines(
                run_id, work, source="monitor", actor=_SERVICE, reason=detail + " (not restored)"
            )
            self._halt_to(run_id, RunState.INVALID, detail, EndCondition.INVALID)
        return waited

    def _config_drift(self, record: RunRecord, work: _RunWork) -> list[str]:
        """Out-of-band changes versus what the signed manifest pinned."""
        items: list[str] = []
        manifest = record.manifest
        if self._probe.deployed_topology_hash(work.scope) != manifest.topology.content_hash:
            items.append("topology")
        for pin in manifest.adapters:
            adapter = self._adapters.get((pin.name, record.request.site))
            if adapter is None or adapter.manifest.pin() != pin:
                items.append(f"adapter:{pin.name}")
        profiles = {(p.adapter, p.name, p.version) for p in manifest.profiles}
        for engine in record.engines:
            for row in self._adapter(record, engine.adapter).provider_inventory(
                record.reservation_id
            ):
                if row.name != engine.name:
                    continue
                config = row.attributes.get("config")
                if config is None:
                    continue
                bound = (engine.adapter, config.get("profile"), config.get("profile_version"))
                if bound not in profiles:
                    items.append(f"profile:{engine.name}")
        return sorted(set(items))

    # -- engine control -----------------------------------------------------------------

    def _engine_state(self, record: RunRecord, engine: EngineRecord) -> str | None:
        for row in self._adapter(record, engine.adapter).provider_inventory(record.reservation_id):
            if row.name == engine.name:
                return engine_status(row.attributes)
        return None

    def _pause_engines(self, record: RunRecord, work: _RunWork) -> list[EngineRecord]:
        paused = []
        n = work.next()
        for engine in record.engines:
            if self._engine_state(record, engine) == "running":
                self._call(
                    record,
                    self._adapter(record, engine.adapter),
                    "stimulus.run.pause",
                    ("pause", engine.name, str(n)),
                    target=engine.name,
                )
                paused.append(engine)
        return paused

    def _resume_engines(
        self, record: RunRecord, work: _RunWork, paused: Sequence[EngineRecord]
    ) -> None:
        n = work.next()
        for engine in paused:
            if self._engine_state(record, engine) == "paused":
                self._call(
                    record,
                    self._adapter(record, engine.adapter),
                    "stimulus.run.resume",
                    ("resume", engine.name, str(n)),
                    target=engine.name,
                )

    def _halt_engines(
        self, run_id: str, work: _RunWork | None, *, source: str, actor: str, reason: str
    ) -> StopInfo:
        """Emergency stop every adapter the run uses (``lifecycle.stop``): each running
        engine is halted with its results retained. Stop receipts are stored as evidence."""
        record = self.get(run_id)
        halted: list[str] = []
        digests: list[str] = []
        # Only adapters this run attached an engine on: a run with no engines has nothing
        # running, and ``lifecycle.stop`` is reservation-wide for the adapter it is sent to.
        for name in sorted({e.adapter for e in record.engines}):
            receipt = self._call(
                record,
                self._adapter(record, name),
                "lifecycle.stop",
                ("estop", name),
                parameters={"reason": source},
                tolerate=True,
            )
            if receipt is None:
                continue
            for item in receipt.outputs.get("stop_receipts", ()):
                data = json.loads(canonical_json(item))
                halted.append(str(data.get("engine")))
                digests.append(canonical_hash(data))
                if work is not None:
                    self._store_artifact(
                        record,
                        work,
                        f"stop_receipt.{data.get('engine')}.json",
                        ArtifactKind.OTHER,
                        canonical_json(data).encode("utf-8"),
                        source=name,
                    )
        return StopInfo(
            source=source,
            requested_by=actor,
            reason=reason,
            at=self._clock.now(),
            halted_engines=tuple(sorted(set(halted))),
            receipt_digests=tuple(digests),
        )

    def _stop_run(
        self,
        run_id: str,
        *,
        source: str,
        actor: str,
        reason: str,
        monitor_work: _RunWork | None = None,
    ) -> None:
        """The single emergency stop of a run: halt adapters, record it, enter Stopped."""
        with self._lock:
            record = self.get(run_id)
            if record.stop is not None or record.state is RunState.CLOSED:
                return
            work = monitor_work or self._work.get(run_id)
            self._note_condition(run_id, EndCondition.STOPPED)
            info = self._halt_engines(run_id, work, source=source, actor=actor, reason=reason)
            self._mutate(run_id, stop=info)
            if work is not None:
                self._store_artifact(
                    self.get(run_id),
                    work,
                    "stop.json",
                    ArtifactKind.OTHER,
                    _json(json.loads(info.to_json())),
                    source=_SERVICE,
                )
            self._emit(
                self.get(run_id),
                "run.emergency_stop",
                actor=actor,
                details={
                    "source": source,
                    "reason": reason[:200],
                    "halted_engines": list(info.halted_engines),
                },
            )
            machine_state = self.get(run_id).state
            if machine_state in _PRE_CLEANING or machine_state in (
                RunState.DEGRADED,
                RunState.INVALID,
            ):
                self._transition(run_id, RunState.STOPPED, actor=actor, reason=reason)

    def _halt_to(self, run_id: str, state: RunState, reason: str, condition: EndCondition) -> None:
        with self._lock:
            self._note_condition(run_id, condition)
            current = self.get(run_id).state
            if current in _HALTED or current in (RunState.CLEANING, RunState.CLOSED):
                return
            self._transition(run_id, state, actor=_SERVICE, reason=reason)

    def _halted(self, run_id: str) -> bool:
        return self.get(run_id).state in (*_HALTED, RunState.CLEANING, RunState.CLOSED)

    def _guard(self, run_id: str) -> None:
        """Raise :class:`_Halted` if the run is halted. Call under ``self._lock`` so the check
        and the step it guards are atomic with respect to an emergency stop."""
        if self._halted(run_id):
            raise _Halted(run_id)

    def _advance(self, run_id: str, state: RunState, *, reason: str) -> None:
        """A driver state transition that never fights a stop: under the lock, refuse if
        the run is halted."""
        with self._lock:
            self._guard(run_id)
            self._transition(run_id, state, actor=_SERVICE, reason=reason)

    # -- identity and isolation ---------------------------------------------------------

    def _revoke_identity(self, run_id: str, *, reason: str) -> None:
        record = self.get(run_id)
        if record.identity is None or record.identity_revoked:
            return
        self._identities.revoke(record.identity, reason=reason)
        self._mutate(run_id, identity_revoked=True)
        self._emit(
            self.get(run_id),
            "run.identity.revoke",
            actor=_SERVICE,
            details={"identity": record.identity, "reason": reason},
        )

    def _isolate(self, run_id: str, nodes: list[str]) -> None:
        record = self.get(run_id)
        receipt = self._isolator.isolate(
            reservation_id=record.reservation_id,
            tenant=record.tenant,
            nodes=nodes,
            correlation_id=record.correlation_id,
            reason="traffic-path violation",
        )
        self._mutate(run_id, isolated_nodes=receipt.nodes)
        self._emit(
            self.get(run_id),
            "run.source.isolate",
            actor=_SERVICE,
            details={"nodes": list(receipt.nodes)},
        )

    # ==================================================================================
    # Collecting, scoring, packaging, cleaning
    # ==================================================================================

    def _finalize(self, run_id: str, work: _RunWork) -> None:
        """Collect -> score -> package -> clean up -> close. Runs for every run, however it
        ended; no step erases evidence."""
        with self._lock:
            if self.get(run_id).state is RunState.CLOSED:
                return
            if self.get(run_id).state is RunState.EXECUTING:
                self._transition(run_id, RunState.COLLECTING, actor=_SERVICE, reason="collect")
        self._attempt(run_id, "collect", lambda: self._collect(run_id, work))
        with self._lock:
            if self.get(run_id).state is RunState.COLLECTING:
                self._transition(run_id, RunState.SCORING, actor=_SERVICE, reason="score")
        scored = self._attempt(run_id, "score", lambda: self._score(run_id, work))
        with self._lock:
            state = self.get(run_id).state
            if state is not RunState.CLEANING:
                if state in _PRE_CLEANING and state is not RunState.SCORING:
                    self._transition(run_id, RunState.INVALID, actor=_SERVICE, reason="halted")
                self._transition(run_id, RunState.CLEANING, actor=_SERVICE, reason="cleanup")
        self._attempt(run_id, "package", lambda: self._package(run_id, work, scored))
        self._attempt(run_id, "cleanup", lambda: self._cleanup(run_id, work))
        with self._lock:
            if self.get(run_id).state is not RunState.CLEANING:
                self._transition(run_id, RunState.CLEANING, actor=_SERVICE, reason="cleanup")
            self._transition(run_id, RunState.CLOSED, actor=_SERVICE, reason="closed")
            self._emit(self.get(run_id), "run.close", actor=_SERVICE, details={})

    def _collect(self, run_id: str, work: _RunWork) -> None:
        """Settle engines, export ground truth *before* cleanup, store all evidence."""
        record = self.get(run_id)
        for engine in record.engines:
            adapter = self._adapter(record, engine.adapter)
            try:
                receipt = self._call(
                    record,
                    adapter,
                    "stimulus.results.export",
                    ("export", engine.name),
                    target=engine.name,
                )
            except (CyberRangeError, AdapterError) as exc:
                self._fail(run_id, f"export:{engine.name}", exc)
                work.export_failed.add(engine.name)
                continue
            raw = receipt.outputs.get("ground_truth")
            if raw is None:
                work.exported[engine.name] = None  # the engine never ran: nothing to export
                continue
            data = json.loads(canonical_json(raw))
            parsed = StimulusRecord.parse(data)
            work.exported[engine.name] = parsed
            referenced = receipt.artifacts[0].content_hash if receipt.artifacts else None
            if referenced != parsed.digest():
                work.unverified_exports.add(engine.name)
            self._store_artifact(
                record,
                work,
                f"ground_truth.{engine.name}.json",
                ArtifactKind.GROUND_TRUTH,
                parsed.to_json().encode("utf-8"),
                source=engine.adapter,
            )
        self._emit(
            self.get(run_id),
            "run.evidence.collect",
            actor=_SERVICE,
            details={
                "exported": sorted(n for n, r in work.exported.items() if r is not None),
                "export_failed": sorted(work.export_failed),
            },
        )

    def _scoring_inputs(
        self, record: RunRecord, work: _RunWork
    ) -> tuple[list[ScoredStimulus], list[SinkCounters]]:
        started = work.engines_started_at or record.manifest.created_at
        stimuli: list[ScoredStimulus] = []
        sinks: list[SinkCounters] = []
        by_name = {e.name: e for e in record.engines}
        for name in sorted(work.exported):
            parsed = work.exported[name]
            if parsed is None:
                continue
            stimuli.extend(ev.scoring_ground_truth(parsed, by_name[name], started))
            sink = ev.sink_counters(parsed)
            if sink is not None:
                sinks.append(sink)
        return stimuli, sinks

    def _score(self, run_id: str, work: _RunWork) -> Scorecard:
        record = self.get(run_id)
        stimuli, sinks = self._scoring_inputs(record, work)

        # DUT observations; early ones (dated before their stimulus) are rejected, not scored.
        sourced = self._probe.dut_observations(work.scope, stimuli)
        accepted, rejected = ev.reject_early_observations(
            [(s.source, s.observation) for s in sourced], stimuli
        )
        work.rejected_sources = {src for src, _ in rejected}
        by_source: dict[str, list[dict[str, Any]]] = {}
        for src, obs in (*accepted, *rejected):
            by_source.setdefault(src, []).append(
                {**json.loads(obs.to_json()), "rejected": (src, obs) in rejected}
            )
        stored_hash: dict[str, str] = {}
        dut_sources = {r.source for r in work.required if r.kind is ArtifactKind.DUT_EVIDENCE}
        for src in sorted(dut_sources | set(by_source)):
            items = by_source.get(src, [])
            stored_hash[src] = self._store_artifact(
                record,
                work,
                f"dut_evidence.{src}.json",
                ArtifactKind.DUT_EVIDENCE,
                _json({"source": src, "observations": items}),
                source=src,
            ).content_hash
        for req in work.required:
            if req.kind in (ArtifactKind.TELEMETRY, ArtifactKind.TARGET_EVIDENCE):
                coverage = {
                    p.value: work.presence.get(p, {}).get(req.key, False)
                    for p in req.phases
                    if p in work.presence
                }
                stored_hash[req.source] = self._store_artifact(
                    record,
                    work,
                    f"telemetry.{req.source}.json",
                    req.kind,
                    _json({"source": req.source, "coverage": coverage}),
                    source=req.source,
                ).content_hash
        self._store_artifact(
            record,
            work,
            "target_health.json",
            ArtifactKind.TARGET_EVIDENCE,
            _json({"samples": [json.loads(s.to_json()) for s in work.health_samples]}),
            source=_SERVICE,
        )
        record = self.get(run_id)
        self._store_artifact(
            record,
            work,
            "monitor_events.json",
            ArtifactKind.OTHER,
            _json(
                {
                    "events": [json.loads(e.to_json()) for e in record.monitor_events],
                    "end_condition": record.end_condition.value if record.end_condition else None,
                    "rejected_observations": sorted(work.rejected_sources),
                }
            ),
            source=_SERVICE,
        )

        executions = self._phase_executions(record, work)
        timeline = [e.phase for e in executions]
        ev.assert_enforceable(work.required, timeline)
        observed = self._observed_sources(record, work, executions, stored_hash)
        drift = tuple(
            ClockDriftSample(source=src, phase=phase, drift_seconds=seconds)
            for (phase, src), seconds in sorted(
                work.drift.items(), key=lambda kv: (kv[0][0].order, kv[0][1])
            )
        )
        qualification = qualify(
            phases=executions,
            required=work.required,
            observed=observed,
            drift=drift,
            max_drift_seconds=work.thresholds.max_clock_drift_seconds,
        )
        qualification = ev.overlay_invalid(qualification, work.invalid_phases)
        if work.store_failures:
            # An incomplete evidence chain is invalid, never a result (invariant 5).
            ran = [e.phase for e in executions if e.executed] or [executions[0].phase]
            reason = "evidence store failed: " + ", ".join(sorted(work.store_failures))
            qualification = ev.overlay_invalid(qualification, {p: [reason] for p in ran})
        qualification = ev.annotate(
            qualification,
            {
                p: ["configuration drift detected: " + ", ".join(sorted(set(items)))]
                for p, items in work.config_drift_notes.items()
            },
        )
        scorecard = build_scorecard(
            run_id=run_id,
            correlation_id=record.correlation_id,
            tenant=record.tenant,
            qualification=qualification,
            phases=executions,
            ground_truth=stimuli,
            observations=[o for _, o in accepted],
            sink_counters=sinks,
            target_health=work.health_samples,
            clock=self._clock,
            ids=self._ids,
        )
        self._store_artifact(
            record,
            work,
            "qualification.json",
            ArtifactKind.OTHER,
            qualification.to_json().encode("utf-8"),
            source=_SERVICE,
        )
        self._store_artifact(
            record,
            work,
            "scorecard.json",
            ArtifactKind.SCORECARD,
            scorecard.to_json().encode("utf-8"),
            source=_SERVICE,
        )
        self._emit(
            self.get(run_id),
            "run.score",
            actor=_SERVICE,
            details={"validity": scorecard.overall_validity.value, "scorecard": scorecard.id},
        )
        return scorecard

    def _phase_executions(self, record: RunRecord, work: _RunWork) -> tuple[PhaseExecution, ...]:
        """The complete planned timeline: phases that never ran are ``executed=False``
        (qualifying ``failed``), never omitted."""
        planned = [(p.phase, p.duration_seconds) for p in record.manifest.schedule.phases]
        by_phase = {p.phase: p for p in record.phases}
        anchor = record.manifest.created_at
        out: list[PhaseExecution] = []
        for phase, seconds in planned:
            item = by_phase.get(phase)
            if item is not None and item.started_at is not None and item.ended_at is not None:
                anchor = item.ended_at
                note = item.note
                if phase is RunPhase.HEALTH_CHECK and not work.health_passed and note is None:
                    note = "dry health check did not pass"
                out.append(
                    PhaseExecution(
                        phase=phase,
                        window=TimeWindow(start=item.started_at, end=item.ended_at),
                        executed=item.executed,
                        collection_error=note,
                    )
                )
            else:
                out.append(
                    PhaseExecution(
                        phase=phase,
                        window=TimeWindow(start=anchor, end=anchor + timedelta(seconds=seconds)),
                        executed=False,
                        collection_error=None,
                    )
                )
                anchor = anchor + timedelta(seconds=seconds)
        return tuple(out)

    def _observed_sources(
        self,
        record: RunRecord,
        work: _RunWork,
        executions: Sequence[PhaseExecution],
        stored_hash: dict[str, str],
    ) -> tuple[ObservedSource, ...]:
        observed: list[ObservedSource] = []
        ran = {e.phase for e in executions if e.executed}
        if RunPhase.HEALTH_CHECK in ran and work.health_passed and work.health_hash:
            observed.append(
                ObservedSource(
                    source=ev.HEALTH_SOURCE,
                    kind=ArtifactKind.OTHER,
                    phase=RunPhase.HEALTH_CHECK,
                    content_hash=work.health_hash,
                )
            )
        for adapter in sorted({e.adapter for e in record.engines}):
            engines = [e for e in record.engines if e.adapter == adapter]
            records = [work.exported.get(e.name) for e in engines]
            if RunPhase.STIMULUS in ran and all(r is not None for r in records):
                digests = [r.digest() for r in records if r is not None]
                observed.append(
                    ObservedSource(
                        source=adapter,
                        kind=ArtifactKind.GROUND_TRUTH,
                        phase=RunPhase.STIMULUS,
                        content_hash=canonical_hash(digests),
                        verified=not any(e.name in work.unverified_exports for e in engines),
                    )
                )
        for req in work.required:
            if req.kind in (ArtifactKind.OTHER, ArtifactKind.GROUND_TRUTH):
                continue
            for phase in req.phases:
                if phase not in ran or work.samples.get(phase, 0) == 0:
                    continue
                if not work.presence.get(phase, {}).get(req.key, False):
                    continue
                observed.append(
                    ObservedSource(
                        source=req.source,
                        kind=req.kind,
                        phase=phase,
                        content_hash=stored_hash.get(req.source),
                        verified=req.source not in work.rejected_sources,
                    )
                )
        return tuple(observed)

    def _package(self, run_id: str, work: _RunWork, scorecard: Scorecard | None) -> None:
        record = self.get(run_id)
        builder = EvidencePackageBuilder(
            run_id=run_id,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
            reservation_id=record.reservation_id,
            clock=self._clock,
            ids=self._ids,
        )
        builder.add_run_manifest(record.manifest)
        for name, (kind, content, source) in sorted(work.artifacts.items()):
            if name in {"scorecard.json", "qualification.json", "run_manifest.json"}:
                continue
            builder.add_artifact(name, kind, content, source=source)
        if scorecard is not None:
            builder.add_qualification(scorecard.qualification)
            builder.add_scorecard(scorecard)
        events = tuple(
            r.event
            for r in self._audit.query(correlation_id=record.correlation_id, tenant=record.tenant)
        )
        builder.add_audit_extract(events=events)
        self._store_artifact(
            record,
            work,
            "run_manifest.json",
            ArtifactKind.RUN_MANIFEST,
            record.manifest.to_json().encode("utf-8"),
            source=_SERVICE,
        )
        # Mark what the store refused, so the package says which of its entries are not in the
        # store (the recovery operation re-ingests exactly these).
        for name in sorted(work.store_failures):
            if name in builder.contents:
                builder.mark_refused(name)
        target = self._package_root / run_id
        package = builder.export_dir(target)
        verification = verify_package_dir(target)
        validity = scorecard.overall_validity if scorecard is not None else EvidenceValidity.FAILED
        if work.store_failures:
            validity = EvidenceValidity.INVALID
        result = RunResult(
            end_condition=record.end_condition,
            validity=validity,
            scorecard_id=scorecard.id if scorecard is not None else None,
            package_id=package.package_id,
            package_digest=package.digest,
            package_dir=str(target),
            package_verified=verification.ok,
            artifact_ids=tuple(work.artifact_ids),
            flags=tuple(sorted(work.flags)),
        )
        self._mutate(run_id, result=result)

    def _detach_engines(self, record: RunRecord, work: _RunWork, retained: list[str]) -> None:
        for engine in record.engines:
            if engine.name not in work.exported:
                # Its ground truth was never exported (or confirmed absent): detaching would
                # erase evidence (invariant 5), so the engine is left for an operator.
                retained.append(engine.name)
                continue
            self._call(
                record,
                self._adapter(record, engine.adapter),
                "stimulus.engine.detach",
                ("detach", engine.name),
                target=engine.name,
                tolerate=True,
            )

    def _cleanup(self, run_id: str, work: _RunWork) -> None:
        """Stop adapters, detach this run's engines (only after their ground truth is
        exported), revoke the runner identity. Never touches resources outside the run."""
        record = self.get(run_id)
        for name in sorted({e.adapter for e in record.engines}):
            self._call(
                record,
                self._adapter(record, name),
                "lifecycle.stop",
                ("cleanup-stop", name),
                parameters={"reason": "cleanup"},
                tolerate=True,
            )
        retained: list[str] = []
        try:
            self._detach_engines(record, work, retained)
        finally:
            unplanted = self._unplant_targets(record)
        self._revoke_identity(run_id, reason="run closed")
        self._emit(
            self.get(run_id),
            "run.cleanup",
            actor=_SERVICE,
            details={
                "retained_engines": retained,
                "engines": [e.name for e in record.engines],
                "removed_target_rows": unplanted,
            },
        )

    # ==================================================================================
    # Plumbing
    # ==================================================================================

    def _context(self, record: RunRecord, *, containment: bool) -> WorkloadContext:
        identity: RunIdentity = self._identities.issue(
            run_id=record.id, tenant=record.tenant, reservation_id=record.reservation_id
        )
        if not containment and self._identities.is_revoked(identity.name):
            raise RunIdentityRevokedError(
                "the runner identity was revoked; no further stimulus may be issued",
                details={"run_id": record.id},
            )
        now = self._clock.now()
        window = record.manifest.schedule.window
        ttl = min(timedelta(hours=24), (window.end - now) + timedelta(hours=1))
        return WorkloadContext(
            reservation_id=record.reservation_id,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
            site=record.request.site,
            actor=identity.name,
            families=(AdapterFamily.TRAFFIC_ATTACK,),
            adapters=tuple(sorted(p.name for p in record.manifest.adapters)),
            issued_at=now,
            expires_at=now + max(ttl, timedelta(minutes=5)),
            credentials=identity.credentials,
            run_id=record.id,
            range_id=record.request.range_id,
        )

    def _call(
        self,
        record: RunRecord,
        adapter: Adapter,
        operation: str,
        key_parts: tuple[str, ...],
        *,
        target: str | None = None,
        parameters: dict[str, Any] | None = None,
        tolerate: bool = False,
    ) -> ExecutionReceipt:
        """One adapter call under the run's context, so under the run's correlation ID.

        A receipt that did not succeed is an :class:`AdapterCallError`. With ``tolerate``
        (containment and cleanup steps) the failure is recorded in the run and audited and
        the failed receipt is returned, so the remaining steps still run."""
        if operation in _CONTAINMENT_OPS:
            return self._execute_call(
                record, adapter, operation, key_parts, target, parameters, tolerate
            )
        # Anything that can start or change stimulus runs under the run lock, checked against
        # the halted state: a concurrent emergency stop either lands first (and this raises
        # _Halted, issuing nothing) or after (and then halts what this started).
        with self._lock:
            self._guard(record.id)
            return self._execute_call(
                record, adapter, operation, key_parts, target, parameters, tolerate
            )

    def _execute_call(
        self,
        record: RunRecord,
        adapter: Adapter,
        operation: str,
        key_parts: tuple[str, ...],
        target: str | None,
        parameters: dict[str, Any] | None,
        tolerate: bool,
    ) -> ExecutionReceipt:
        context = self._context(record, containment=operation in _CONTAINMENT_OPS)
        request = AdapterRequest(
            operation=operation,
            idempotency_key=derive_key("run", record.id, *key_parts),
            target=target,
            parameters=parameters or {},
        )
        retry = adapter.manifest.runtime.retry
        attempt = 1
        while True:
            receipt = adapter.execute(context, request)
            error = receipt.error
            if (
                receipt.status is ReceiptStatus.SUCCEEDED
                or error is None
                or not error.retryable
                or error.code not in retry.retryable_error_codes
                or attempt >= retry.max_attempts
            ):
                break
            # Retry only what the adapter's own manifest allows, within its budget, with the
            # same idempotency key so the adapter completes its partial work, never repeats it.
            self._emit(
                record,
                "run.adapter.retry",
                actor=_SERVICE,
                outcome=AuditOutcome.FAILURE,
                details={"operation": operation, "adapter": adapter.name, "attempt": attempt},
            )
            self._clock.sleep(retry.backoff_seconds)
            attempt += 1
        if receipt.status is ReceiptStatus.SUCCEEDED:
            return receipt
        code = receipt.error.code if receipt.error else "unknown"
        if tolerate:
            self._record_failure(
                record.id, operation, "adapter_call_failed", f"{adapter.name}: {code}"
            )
            return receipt
        raise AdapterCallError(
            f"{operation} did not succeed",
            details={"operation": operation, "adapter": adapter.name, "adapter_code": code},
        )

    def _attempt(self, run_id: str, step: str, fn: Callable[[], Any]) -> Any:
        """Run one containment/cleanup step; a failure is *recorded* (and audited) and the
        remaining steps still run, so one broken step never skips evidence or cleanup."""
        try:
            return fn()
        except (CyberRangeError, AdapterError) as exc:
            self._fail(run_id, step, exc)
            return None

    def _fail(self, run_id: str, step: str, exc: BaseException) -> None:
        code = exc.code if isinstance(exc, CyberRangeError) else "unexpected_error"
        message = exc.message if isinstance(exc, CyberRangeError) else type(exc).__name__
        self._record_failure(run_id, step, code, message)

    def _record_failure(self, run_id: str, step: str, code: str, message: str) -> None:
        with self._lock:
            record = self.get(run_id)
            failure = RunFailure(step=step.replace(":", "."), code=code, message=message[:1000])
            self._mutate(run_id, failures=(*record.failures, failure))
            self._emit(
                self.get(run_id),
                "run.step.failed",
                actor=_SERVICE,
                outcome=AuditOutcome.FAILURE,
                details={"step": failure.step, "code": code},
            )

    def _mutate(self, run_id: str, **changes: Any) -> RunRecord:
        with self._lock:
            record = self.get(run_id).evolve(updated_at=self._clock.now(), **changes)
            self._store.update(record)
            return record

    def _note_condition(self, run_id: str, condition: EndCondition) -> None:
        with self._lock:
            current = self.get(run_id).end_condition
            if current is None or condition.severity > current.severity:
                self._mutate(run_id, end_condition=condition)

    def _transition(self, run_id: str, state: RunState, *, actor: str, reason: str) -> None:
        with self._lock:
            record = self.get(run_id)
            machine = StateMachine.restore(
                run_state_machine(self._clock, subject_id=run_id).spec,
                self._clock,
                subject_id=run_id,
                history=record.history,
            )
            entry = machine.transition(state, actor=actor, reason=reason)
            self._mutate(run_id, state=state, history=(*record.history, entry))
            self._emit(
                self.get(run_id),
                "run.state.change",
                actor=actor,
                details={"from": entry.from_state, "to": entry.to_state, "reason": reason[:200]},
            )

    def _record_event(
        self,
        run_id: str,
        kind: MonitorKind,
        behaviour: Behaviour,
        phase: RunPhase,
        subjects: Sequence[str],
        detail: str,
    ) -> MonitorEvent:
        with self._lock:
            record = self.get(run_id)
            event = MonitorEvent(
                sequence=len(record.monitor_events) + 1,
                kind=kind,
                behaviour=behaviour,
                phase=phase,
                at=self._clock.now(),
                subjects=tuple(subjects),
                detail=detail[:1000],
            )
            self._mutate(run_id, monitor_events=(*record.monitor_events, event))
            self._emit(
                self.get(run_id),
                "run.monitor.trigger",
                actor=_SERVICE,
                outcome=AuditOutcome.FAILURE,
                details={
                    "monitor": kind.value,
                    "behaviour": behaviour.value,
                    "phase": phase.value,
                    "subjects": list(subjects)[:20],
                },
            )
            return event

    def _replace_event(self, run_id: str, sequence: int, **changes: Any) -> None:
        with self._lock:
            record = self.get(run_id)
            events = tuple(
                e.evolve(**changes) if e.sequence == sequence else e for e in record.monitor_events
            )
            self._mutate(run_id, monitor_events=events)

    def _begin_phase(self, run_id: str, phase: RunPhase, seconds: int) -> datetime:
        with self._lock:
            record = self.get(run_id)
            started = self._clock.now()
            item = PhaseRecord(phase=phase, planned_seconds=seconds, started_at=started)
            phases = tuple(p for p in record.phases if p.phase is not phase)
            self._mutate(run_id, phases=(*phases, item))
            return started

    def _end_phase(
        self, run_id: str, phase: RunPhase, started: datetime, *, note: str | None
    ) -> None:
        with self._lock:
            record = self.get(run_id)
            ended = self._clock.now()
            if ended <= started:
                ended = started + timedelta(milliseconds=1)
            phases = tuple(
                p.evolve(ended_at=ended, executed=True, note=note) if p.phase is phase else p
                for p in record.phases
            )
            self._mutate(run_id, phases=phases)

    def _store_artifact(
        self,
        record: RunRecord,
        work: _RunWork,
        name: str,
        kind: ArtifactKind,
        content: bytes,
        *,
        source: str | None,
    ) -> Any:
        """Store one evidence artifact in T07 under the run's tenant, reservation, run ID and
        correlation ID. A run that ended badly keeps its evidence under a retention hold."""
        exceptional = record.end_condition in (EndCondition.STOPPED, EndCondition.INVALID)
        try:
            stored = self._artifacts.put(
                NewArtifact(
                    tenant=record.tenant,
                    reservation_id=record.reservation_id,
                    correlation_id=record.correlation_id,
                    run_id=record.id,
                    name=name,
                    kind=kind,
                    source=source,
                    retention_class=(
                        RetentionClass.EXTENDED if exceptional else RetentionClass.STANDARD
                    ),
                    retention_hold=exceptional,
                    media_type="application/json",
                ),
                content,
            )
        except Exception as exc:
            # The evidence store refused it (plan 10.4: evidence collection fails). The bytes are
            # kept in the run's working set, so the exported package still carries them, and the
            # run is invalid; the next monitor sample stops it. Never lost, never swallowed.
            work.artifacts[name] = (kind, content, source)
            self._note_store_failure(record.id, work, name, exc)
            return _Unstored(content_hash=hash_bytes(content))
        work.artifacts[name] = (kind, content, source)
        if stored.id not in work.artifact_ids:
            work.artifact_ids.append(stored.id)
        return stored

    def _note_store_failure(
        self, run_id: str, work: _RunWork, name: str, exc: BaseException
    ) -> None:
        """Record (audited) that the evidence store failed, and make the run invalid."""
        code = exc.code if isinstance(exc, CyberRangeError) else "evidence_store_unavailable"
        work.store_failures.setdefault(name, code)
        work.flags.add("evidence_store_failed")
        self._record_failure(
            run_id, f"evidence_store:{name}", code, f"{type(exc).__name__} storing {name}"
        )
        self._note_condition(run_id, EndCondition.INVALID)

    def _check_store(self, run_id: str, work: _RunWork) -> list[str]:
        """Mid-run evidence-store check; the names of the artifacts (or ``store_ping`` /
        ``store_check``) the store has failed on so far. Detection only; the caller decides
        what the run does.

        Two probes, every sample, until the store has failed once:

        * ``ping`` proves the store can write and read back right now, so a store that
          silently drops writes is caught at the next sample, not at the next real write;
        * a read-back catches content that no longer hashes true (corruption), which a ping
          cannot see. Its cost per sample is bounded: every artifact stored since the previous
          sample, plus a fixed-size rotating window (:data:`READBACK_WINDOW`) of older ones, so
          each stored artifact is re-verified within a bounded number of samples however long
          the run is.

        Neither writes into run evidence: the ping object lives outside every tenant."""
        if not work.store_failures:
            try:
                self._artifacts.ping()
            except Exception as exc:
                self._note_store_failure(run_id, work, "store_ping", exc)
        if not work.store_failures and work.artifact_ids:
            record = self.get(run_id)
            batch, cursor = readback_batch(
                work.artifact_ids, work.readback_seen, work.readback_cursor
            )
            try:
                for artifact_id in batch:
                    self._artifacts.verify(record.tenant, artifact_id)
            except Exception as exc:
                self._note_store_failure(run_id, work, "store_check", exc)
            else:
                work.readback_seen = len(work.artifact_ids)
                work.readback_cursor = cursor
        return sorted(work.store_failures)

    def _emit(
        self,
        record: RunRecord,
        action: str,
        *,
        actor: str,
        details: dict[str, Any],
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="run",
                subject_id=record.id,
                tenant=record.tenant,
                correlation_id=record.correlation_id,
                outcome=outcome,
                details=details,
            )
        )

    def _service_principal(self, tenant: str) -> Principal:
        return Principal(
            id=_SERVICE, tenant=tenant, kind=PrincipalKind.SERVICE, roles=(Role.RANGE_OPERATOR,)
        )


# -- module helpers ---------------------------------------------------------------------


def _json(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def _planters(row: ProviderResource) -> tuple[str, ...]:
    """The run IDs stamped on a planted row. A missing, empty or malformed stamp (anything
    but a list/tuple of non-empty strings) yields ``()``: the row is foreign, so it is never
    stamped and never removed (invariants 1 and 3)."""
    value = row.attributes.get(_PLANTED_BY)
    if not isinstance(value, (list, tuple)):
        return ()
    if not all(isinstance(owner, str) and owner for owner in value):
        return ()
    return tuple(value)


def _requirement(test_case: TestCase, requirement_id: str) -> StimulusRequirement:
    for req in test_case.requirements:
        if req.id == requirement_id:
            return req
    raise RunPreconditionError(
        "the requirement is not in the pinned test case",
        code="unknown_requirement",
        details={"requirement": requirement_id},
    )


def _stimulus_seconds(plan: StimulusPlan) -> int:
    for phase in plan.phases:
        if phase.phase is RunPhase.STIMULUS:
            return phase.duration_seconds
    raise RunPreconditionError("the plan has no stimulus phase", code="no_stimulus_phase")


def _streams(requirement: StimulusRequirement) -> list[dict[str, Any]]:
    """Declarative stream specs (closed T11 schema: protocol and bounded integers only)."""
    protocol = requirement.protocol.value
    name = "ipv4" if protocol == "any" else protocol
    if not requirement.ports:
        return [{"protocol": name}]
    return [{"protocol": name, "destination_port": port} for port in requirement.ports]


__all__ = ["RunController", "TickHook"]
