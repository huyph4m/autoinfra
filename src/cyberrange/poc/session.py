"""POC sessions: provisioning guard, baseline, observe-only -> enforcement gate, run gate.

A :class:`PocSession` is the POC-level state of one reservation under one approved charter.
:class:`PocSessionService` enforces, in front of the merged services:

* **Provisioning needs an approved charter.** :meth:`PocSessionService.authorize_provisioning`
  (and :class:`PocProvisioner`, which wraps the T13 lifecycle) refuse unless the charter is
  approved for its current content hash, passes the plan §11 safety rule of its class, the
  topology is the charter's, and the control-class special gate passes at the design stage.
* **Test cases outside the charter are refused.** :meth:`PocSessionService.request_run`
  checks the permitted test cases, the control class, the safety class, targets, topology,
  limits, window and stop authority against the approved charter before the T14 controller
  sees the request.
* **No negative stimulus before a healthy baseline.** A negative run (anything but a benign
  traffic profile) needs every baseline check passed and the class's runtime checks
  (``GateStage.NEGATIVE_STIMULUS``); it is checked again when the run starts.
* **Enforcement only through the explicit gate.** An enforcement-mode run needs enforcement
  enabled, which needs a healthy baseline, a valid observe-only run (unless the charter
  waives it with a reason), the class's enforcement-stage checks, and an approval bound to
  the session state (so a changed baseline or observation voids it).

The merged :class:`~cyberrange.runs.RunController` and
:class:`~cyberrange.workflow.RangeLifecycleService` have no notion of a charter. Task T29 adds
a guard to both: given a :class:`PocReservationGuard` they refuse (``poc_session_required``)
every request, start and provision for a charter-bound reservation unless the call is made
inside the guard's *passage*, which only this service and :class:`PocProvisioner` open. The
composition root builds one guard and hands it to the controller, the lifecycle and these
services.

Attestations (baseline, observations, enforcement, attaching the range) are authorized by
the T03 action ``poc.session_attest`` (range operators and evaluators) or by being a party the
charter itself names; the vendor operator is always refused. The authenticated charter
evaluator is mapped to the ``EVALUATOR`` role by the API layer.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import timedelta
from typing import Any, Protocol

from cyberrange.domain import (
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    CorrelationId,
    IdFactory,
    Principal,
    RevisionRef,
    Role,
    SafetyClass,
    canonical_hash,
)
from cyberrange.poc._audit import Auditor
from cyberrange.poc.blueprints import (
    BusinessBaselineResult,
    BypassTestResult,
    GateContext,
    GateFinding,
    GateObservations,
    GateResult,
    GateStage,
    blueprint_for,
)
from cyberrange.poc.charter import CharterService, service_principal
from cyberrange.poc.errors import (
    AttestationDeniedError,
    CharterNotApprovedError,
    CharterNotFoundError,
    OutsideCharterError,
    PocGateError,
    PocGuardUnavailableError,
)
from cyberrange.poc.models import PocCharter
from cyberrange.poc.records import (
    REQUIRED_BASELINE_CHECKS,
    BaselineReading,
    BaselineRecord,
    CharterRecord,
    EnforcementRecord,
    PocSession,
    SessionRun,
)
from cyberrange.poc.store import PocStore
from cyberrange.policy import (
    Action,
    ApprovalRequest,
    ApprovalService,
    PolicyDecision,
    PolicyEngine,
    ResourceContext,
)
from cyberrange.runs import RunRecord, RunRequest
from cyberrange.testcases import EnforcementMode
from cyberrange.topology import RevisionStatus, TopologyRevision
from cyberrange.workflow import ProvisionResult

K_SESSION = "session"
SUBJECT_ENFORCEMENT = "poc_enforcement"
_TRAFFIC_PROFILE = "traffic_profile"


class RunDriver(Protocol):
    """The part of :class:`~cyberrange.runs.RunController` the session service drives."""

    def request_run(self, request: RunRequest) -> RunRecord: ...

    def start(self, run_id: str, *, actor: str) -> RunRecord: ...

    def get(self, run_id: str) -> RunRecord: ...


class RangeProvisioner(Protocol):
    """The part of :class:`~cyberrange.workflow.RangeLifecycleService` the provisioner drives."""

    def provision(
        self, plan: Any, *, actor: str, idempotency_key: str | None = None
    ) -> ProvisionResult: ...


class PocReservationGuard:
    """Tells the run controller and range lifecycle which reservations are POC-bound.

    :meth:`refuses` is true for a reservation that is bound to a charter or has a POC session
    unless the current thread is inside :meth:`passage` for that reservation. The POC
    services open a passage around exactly the controller/lifecycle call they have just
    checked; every other caller (the API's plain run and range routes, a script holding the
    controller) is refused, so the T15 gates cannot be walked around."""

    def __init__(self, *, charters: CharterService, store: PocStore) -> None:
        self._charters = charters
        self._store = store
        self._local = threading.local()

    def _open(self) -> dict[str, int]:
        held: dict[str, int] = getattr(self._local, "held", None) or {}
        self._local.held = held
        return held

    def refuses(self, reservation_id: str) -> bool:
        if self._open().get(reservation_id, 0) > 0:
            return False
        try:
            return (
                self._charters.binding_for(reservation_id) is not None
                or self._store.fetch(K_SESSION, reservation_id, PocSession) is not None
            )
        except Exception as exc:
            # Fail closed with a typed error for every caller (routes, controller, lifecycle).
            raise PocGuardUnavailableError(
                "the POC guard could not be consulted; the request is refused",
                details={"reservation_id": reservation_id},
            ) from exc

    @contextmanager
    def passage(self, reservation_id: str) -> Iterator[None]:
        """Let this thread's controller/lifecycle calls for ``reservation_id`` through."""
        held = self._open()
        held[reservation_id] = held.get(reservation_id, 0) + 1
        try:
            yield
        finally:
            held[reservation_id] -= 1
            if held[reservation_id] == 0:
                del held[reservation_id]


def is_negative(request: RunRequest) -> bool:
    """Whether the run sends negative stimulus (fail closed).

    Only a benign traffic profile is not negative, and only while no ``expect_detect``
    override says a correct DUT must detect it; crafted streams, pcap replay, endpoint
    actions, attack techniques and adversary profiles are all negative."""
    if request.plan.safety_class > SafetyClass.STANDARD_TRAINING:
        return True
    for binding in request.plan.bindings:
        if binding.input_kind.value != _TRAFFIC_PROFILE:
            return True
        if request.expect_detect.get(binding.requirement_id, False):
            return True
    return False


def _revision_ref(revision: TopologyRevision) -> RevisionRef:
    if revision.number is None:
        raise OutsideCharterError(
            "the topology revision has no number: it was never approved",
            code="topology_not_approved",
            details={"revision_id": revision.id},
        )
    return RevisionRef(id=revision.id, number=revision.number, content_hash=revision.content_hash)


class PocSessionService:
    """Guards and tracks one POC range per reservation. See the module docstring."""

    def __init__(
        self,
        *,
        store: PocStore,
        charters: CharterService,
        approvals: ApprovalService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        policy: PolicyEngine,
        runs: RunDriver | None = None,
        guard: PocReservationGuard | None = None,
        baseline_max_age: timedelta = timedelta(hours=24),
    ) -> None:
        self._policy = policy
        self._guard = guard
        self._store = store
        self._charters = charters
        self._approvals = approvals
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._runs = runs
        self._baseline_max_age = baseline_max_age
        self._lock = threading.RLock()

    # -- lookup --------------------------------------------------------------------

    def get(self, reservation_id: str, *, tenant: str) -> PocSession:
        """The session of a reservation (other tenants' sessions do not exist)."""
        session = self._store.fetch(K_SESSION, reservation_id, PocSession)
        if session is None or session.tenant != tenant:
            raise CharterNotFoundError(
                f"reservation {reservation_id} has no POC session",
                code="no_poc_session",
                details={"reservation_id": reservation_id},
            )
        return session

    def _put(self, session: PocSession) -> PocSession:
        session = session.evolve(updated_at=self._clock.now())
        self._store.replace(K_SESSION, session.reservation_id, session)
        return session

    def _approved_charter(self, session: PocSession) -> CharterRecord:
        record = self._charters.require_approved(session.charter_id)
        if record.charter_hash != session.charter_hash:
            raise CharterNotApprovedError(
                "the charter changed since the session was opened",
                code="charter_changed",
                details={"reservation_id": session.reservation_id},
            )
        return record

    # -- provisioning guard --------------------------------------------------------

    def authorize_provisioning(
        self,
        charter_id: str,
        *,
        reservation_id: str,
        revision: TopologyRevision,
        actor: Principal,
        correlation_id: CorrelationId,
    ) -> PocSession:
        """Clear a reservation for provisioning under ``charter_id``, or raise.

        Requires: the charter is approved for its current hash and belongs to the actor's
        tenant; it passes its class's plan §11 safety rule; the topology revision is
        approved, the tenant's, and the charter's pinned one; the control-class special
        gate passes at the design stage. Binds the reservation and opens the session
        (idempotent for the same charter and topology)."""
        with self._lock:
            record = self._charters.require_approved(charter_id)
            charter = record.charter
            if record.tenant != actor.tenant or revision.tenant != record.tenant:
                raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
            self._charters.require_safe(record)
            if revision.status is not RevisionStatus.APPROVED:
                raise OutsideCharterError(
                    "only an approved topology revision can be provisioned for a POC",
                    code="topology_not_approved",
                    details={"revision_id": revision.id},
                )
            ref = _revision_ref(revision)
            if charter.topology is not None and charter.topology != ref:
                raise OutsideCharterError(
                    "the topology revision is not the one the charter pins",
                    code="topology_outside_charter",
                    details={"revision_id": revision.id},
                )
            gate = blueprint_for(charter.control_class).evaluate(
                GateContext(topology=revision.topology, charter=charter), GateStage.DESIGN
            )
            if not gate.passed:
                self._audit_gate(record, actor.id, "poc.provision", gate, correlation_id)
                raise _gate_error(gate, "the control-class special gate failed at design time")
            self._charters.bind_reservation(charter_id, reservation_id, actor=actor)
            existing = self._store.fetch(K_SESSION, reservation_id, PocSession)
            if existing is not None:
                if existing.charter_hash != record.charter_hash or existing.topology != ref:
                    raise ConflictError(
                        "the reservation already has a POC session for other content",
                        code="poc_session_conflict",
                        details={"reservation_id": reservation_id},
                    )
                return existing
            now = self._clock.now()
            session = PocSession(
                reservation_id=reservation_id,
                charter_id=charter_id,
                charter_hash=record.charter_hash,
                tenant=record.tenant,
                control_class=charter.control_class,
                correlation_id=correlation_id,
                topology=ref,
                opened_by=actor.id,
                opened_at=now,
                updated_at=now,
            )
            self._store.insert(K_SESSION, reservation_id, session)
            self._emit(session, actor.id, "poc.session.open", {"charter_hash": record.charter_hash})
            return session

    def _require_attester(
        self, session: PocSession, actor: Principal, action: str, *, opener: bool = False
    ) -> None:
        """Authorize changing what the gates rely on, through the T03 action
        ``poc.session_attest`` (range operators, evaluators). Parties the charter itself
        names (stop authority, active operator and, for attaching the range, whoever opened
        the session) are also accepted: that is charter data the policy cannot see. A vendor
        operator is always refused, even if also named or holding another role."""
        charter = self._charters.stored(session.charter_id).charter
        named = {*charter.stop_authority.names}
        if charter.active_operator is not None:
            named.add(charter.active_operator)
        if opener:
            named.add(session.opened_by)
        vendor = actor.has_role(Role.VENDOR_OPERATOR)
        decision = self._policy.authorize(
            actor,
            Action.POC_SESSION_ATTEST,
            ResourceContext(
                tenant=session.tenant,
                resource_type="poc_session",
                resource_id=session.reservation_id,
            ),
            at=self._clock.now(),
        )
        if not vendor and (decision.allowed or actor.id in named):
            return
        self._emit(
            session,
            actor.id,
            action,
            {
                "reason_code": AttestationDeniedError.default_code,
                "rules": list(decision.rule_ids),
            },
            outcome=AuditOutcome.DENIED,
        )
        raise AttestationDeniedError(
            f"{actor.id} may not change the POC session state ({action})",
            details={"reservation_id": session.reservation_id},
        )

    def attach_range(self, reservation_id: str, range_id: str, *, actor: Principal) -> PocSession:
        """Record the range provisioned for the session (idempotent; never replaced)."""
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.session.range", opener=True)
            if session.range_id == range_id:
                return session
            if session.range_id is not None:
                raise ConflictError(
                    "the session already has a different range",
                    code="poc_range_conflict",
                    details={"reservation_id": reservation_id},
                )
            session = self._put(session.evolve(range_id=range_id, range_attached_by=actor.id))
            self._emit(session, actor.id, "poc.session.range", {"range_id": range_id})
            return session

    # -- baseline ------------------------------------------------------------------

    def record_baseline(
        self, reservation_id: str, readings: Sequence[BaselineReading], *, actor: Principal
    ) -> PocSession:
        """Record the baseline phase readings. Healthy only if every required check has at
        least one reading and every reading of it passed; a missing check is unhealthy."""
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.baseline.record")
            failed = tuple(
                check
                for check in REQUIRED_BASELINE_CHECKS
                if not (
                    [r for r in readings if r.check is check]
                    and all(r.passed for r in readings if r.check is check)
                )
            )
            baseline = BaselineRecord(
                readings=tuple(readings),
                healthy=not failed,
                failed=failed,
                recorded_by=actor.id,
                recorded_at=self._clock.now(),
            )
            # A new baseline voids any earlier enablement of enforcement (fail safe): the
            # range is re-baselined, so enforcement is re-requested and re-approved.
            session = self._put(
                session.evolve(baseline=baseline, enforcement=None, enforcement_request_id=None)
            )
            self._emit(
                session,
                actor.id,
                "poc.baseline.record",
                {"healthy": baseline.healthy, "failed": [c.value for c in failed]},
                outcome=AuditOutcome.SUCCESS if baseline.healthy else AuditOutcome.FAILURE,
            )
            return session

    def revoke_baseline(self, reservation_id: str, *, actor: Principal, reason: str) -> PocSession:
        """The range is no longer known healthy (e.g. configuration drift): clear the
        baseline and disable enforcement. Negative stimulus is blocked again."""
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.baseline.revoke")
            session = self._put(
                session.evolve(baseline=None, enforcement=None, enforcement_request_id=None)
            )
            self._emit(session, actor.id, "poc.baseline.revoke", {"reason": reason[:200]})
            return session

    def record_observations(
        self,
        reservation_id: str,
        *,
        actor: Principal,
        bypass_test: BypassTestResult | None = None,
        business_baseline: BusinessBaselineResult | None = None,
    ) -> PocSession:
        """Record what was observed on the range for the runtime checks (bypass test,
        business baseline). Newer observations replace older ones of the same kind."""
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.observations.record")
            current = session.observations
            updated = GateObservations(
                bypass_test=bypass_test if bypass_test is not None else current.bypass_test,
                business_baseline=business_baseline
                if business_baseline is not None
                else current.business_baseline,
            )
            session = self._put(session.evolve(observations=updated, observations_by=actor.id))
            self._emit(
                session,
                actor.id,
                "poc.observations.record",
                {
                    "bypass_test": bypass_test is not None,
                    "business_baseline": business_baseline is not None,
                },
            )
            return session

    # -- the gates -----------------------------------------------------------------

    def check_revision(self, session: PocSession, revision: TopologyRevision) -> None:
        if _revision_ref(revision) != session.topology:
            raise OutsideCharterError(
                "the topology is not the session's pinned revision",
                code="topology_outside_charter",
                details={"reservation_id": session.reservation_id},
            )

    def gate(
        self, reservation_id: str, revision: TopologyRevision, stage: GateStage, *, tenant: str
    ) -> GateResult:
        """The session's gate at ``stage``: the baseline plus the class's special checks.

        The baseline is reported as a finding (``poc.baseline_healthy``) alongside the
        blueprint's findings so one result explains every reason."""
        session = self.get(reservation_id, tenant=tenant)
        record = self._approved_charter(session)
        self.check_revision(session, revision)
        return self._gate(session, record.charter, revision, stage)

    def _gate(
        self, session: PocSession, charter: PocCharter, revision: TopologyRevision, stage: GateStage
    ) -> GateResult:
        result = blueprint_for(charter.control_class).evaluate(
            GateContext(
                topology=revision.topology, charter=charter, observations=session.observations
            ),
            stage,
        )
        baseline = session.baseline
        expired = (
            baseline is not None
            and self._clock.now() - baseline.recorded_at > self._baseline_max_age
        )
        if baseline is not None and baseline.healthy and expired:
            finding = GateFinding(
                code="poc.baseline_healthy",
                stage=GateStage.NEGATIVE_STIMULUS,
                passed=False,
                detail="the baseline is older than its maximum age; record a new one",
            )
        elif baseline is not None and baseline.healthy:
            finding = GateFinding(
                code="poc.baseline_healthy",
                stage=GateStage.NEGATIVE_STIMULUS,
                passed=True,
                detail="every baseline check passed",
            )
        else:
            missing = (
                "no baseline has been recorded"
                if baseline is None
                else "unhealthy: " + ", ".join(c.value for c in baseline.failed)
            )
            finding = GateFinding(
                code="poc.baseline_healthy",
                stage=GateStage.NEGATIVE_STIMULUS,
                passed=False,
                detail=missing,
            )
        if stage >= GateStage.NEGATIVE_STIMULUS:
            return result.evolve(findings=(*result.findings, finding))
        return result

    def enforcement_gate(
        self, reservation_id: str, revision: TopologyRevision, *, tenant: str
    ) -> GateResult:
        """Everything that must hold before enforcement is enabled, as one result: the
        baseline, the observe-only run (unless waived by the charter), and the class's
        enforcement-stage checks."""
        session = self.get(reservation_id, tenant=tenant)
        record = self._approved_charter(session)
        self.check_revision(session, revision)
        return self._enforcement_gate(session, record.charter, revision)

    def _enforcement_gate(
        self, session: PocSession, charter: PocCharter, revision: TopologyRevision
    ) -> GateResult:
        result = self._gate(session, charter, revision, GateStage.ENFORCEMENT)
        observed = session.observe_run_ids()
        if observed:
            observe = GateFinding(
                code="poc.observe_only_completed",
                stage=GateStage.ENFORCEMENT,
                passed=True,
                detail=f"valid observe-only run(s): {', '.join(observed)}",
            )
        elif not charter.observe_first:
            observe = GateFinding(
                code="poc.observe_only_completed",
                stage=GateStage.ENFORCEMENT,
                passed=True,
                detail="observe-only waived by the charter",
            )
        else:
            observe = GateFinding(
                code="poc.observe_only_completed",
                stage=GateStage.ENFORCEMENT,
                passed=False,
                detail="no valid observe-only run with a verified evidence package yet",
            )
        return result.evolve(findings=(*result.findings, observe))

    def enforcement_subject_hash(self, session: PocSession, revision: TopologyRevision) -> str:
        """What enforcement approvals bind to: the charter, the topology, the baseline and
        the observe-only runs, so any change voids the approval."""
        return canonical_hash(
            {
                "charter_hash": session.charter_hash,
                "reservation_id": session.reservation_id,
                "topology": revision.content_hash,
                "baseline_at": session.baseline.recorded_at if session.baseline else None,
                "observe_runs": session.observe_run_ids(),
                "observations": session.observations,
            }
        )

    def request_enforcement(
        self, reservation_id: str, revision: TopologyRevision, *, requester: Principal
    ) -> ApprovalRequest:
        """Raise the approval request for enabling enforcement. The gate must already pass:
        no approval is solicited for a range that is not ready."""
        with self._lock:
            session = self.get(reservation_id, tenant=requester.tenant)
            self._require_attester(session, requester, "poc.enforcement.request")
            record = self._approved_charter(session)
            self.check_revision(session, revision)
            gate = self._enforcement_gate(session, record.charter, revision)
            if not gate.passed:
                self._audit_gate(
                    record, requester.id, "poc.enforcement.request", gate, session.correlation_id
                )
                raise _gate_error(gate, "the enforcement gate is not satisfied")
            request = self._approvals.request(
                requester=requester,
                subject_type=SUBJECT_ENFORCEMENT,
                subject_id=reservation_id,
                subject_hash=self.enforcement_subject_hash(session, revision),
                correlation_id=session.correlation_id,
                safety_class=record.charter.safety_mode,
                reason="enable inline enforcement",
            )
            session = self._put(session.evolve(enforcement_request_id=request.id))
            self._emit(
                session, requester.id, "poc.enforcement.request", {"approval_request": request.id}
            )
            return request

    def enable_enforcement(
        self, reservation_id: str, revision: TopologyRevision, *, actor: Principal
    ) -> PocSession:
        """Enable enforcement: the gate passes and the approval request for the *current*
        session state is approved. Otherwise raises and enforcement stays off."""
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.enforcement.enable")
            record = self._approved_charter(session)
            self.check_revision(session, revision)
            gate = self._enforcement_gate(session, record.charter, revision)
            if not gate.passed:
                self._audit_gate(
                    record, actor.id, "poc.enforcement.enable", gate, session.correlation_id
                )
                raise _gate_error(gate, "the enforcement gate is not satisfied")
            if session.enforcement_request_id is None:
                raise PocGateError(
                    "enforcement has not been requested for approval",
                    code="enforcement_not_requested",
                    details={"reservation_id": reservation_id},
                )
            decision = self._approvals.evaluate(
                session.enforcement_request_id,
                principal=actor,
                subject_hash=self.enforcement_subject_hash(session, revision),
            )
            if not decision.allowed:
                self._audit_decision(session, actor.id, "poc.enforcement.enable", decision)
                raise PocGateError(
                    f"enforcement is not approved: {decision.reasons[0]}",
                    code="enforcement_not_approved",
                    details={
                        "reasons": list(decision.reasons),
                        "required_approver_roles": [
                            r.value for r in decision.required_approver_roles
                        ],
                    },
                )
            session = self._put(
                session.evolve(
                    enforcement=EnforcementRecord(
                        enabled_by=actor.id,
                        enabled_at=self._clock.now(),
                        approval_request_id=session.enforcement_request_id,
                        subject_hash=self.enforcement_subject_hash(session, revision),
                        observe_run_ids=session.observe_run_ids(),
                        observe_waived=not session.observe_run_ids()
                        and not record.charter.observe_first,
                    )
                )
            )
            self._emit(session, actor.id, "poc.enforcement.enable", {})
            return session

    def disable_enforcement(
        self, reservation_id: str, *, actor: Principal, reason: str
    ) -> PocSession:
        with self._lock:
            session = self.get(reservation_id, tenant=actor.tenant)
            self._require_attester(session, actor, "poc.enforcement.disable")
            session = self._put(session.evolve(enforcement=None, enforcement_request_id=None))
            self._emit(session, actor.id, "poc.enforcement.disable", {"reason": reason[:200]})
            return session

    # -- runs ----------------------------------------------------------------------

    def request_run(self, request: RunRequest) -> RunRecord:
        """Create a run for a POC reservation, after every charter and gate check.

        The T14 controller's idempotency is preserved: a repeated request returns the same
        run. Nothing about the request is changed."""
        driver = self._driver()
        with self._lock:
            session = self.get(request.reservation_id, tenant=request.tenant)
            record = self._approved_charter(session)
            charter = record.charter
            self._charters.require_safe(record)
            self._check_run_within_charter(session, charter, request)
            negative = is_negative(request)
            mode = request.plan.enforcement_mode
            self._check_run_gates(session, record, request, negative=negative, mode=mode)
            with self.passage(request.reservation_id):
                run = driver.request_run(request)
            if all(r.run_id != run.id for r in session.runs):
                session = self._put(
                    session.evolve(
                        runs=(
                            *session.runs,
                            SessionRun(
                                run_id=run.id,
                                enforcement_mode=mode.value,
                                negative=negative,
                                requested_at=self._clock.now(),
                            ),
                        )
                    )
                )
                self._emit(
                    session,
                    request.requested_by.id,
                    "poc.run.request",
                    {"run_id": run.id, "negative": negative, "enforcement_mode": mode.value},
                )
            return run

    def start_run(self, run_id: str, *, actor: Principal) -> RunRecord:
        """Start a run, re-checking the charter and gates (a baseline or enforcement that
        was revoked since the request blocks the start), then record how it ended."""
        driver = self._driver()
        with self._lock:
            run = driver.get(run_id)
            session = self.get(run.reservation_id, tenant=actor.tenant)
            entry = next((r for r in session.runs if r.run_id == run_id), None)
            if entry is None:
                raise OutsideCharterError(
                    f"run {run_id} was not requested through the POC session",
                    code="run_not_in_session",
                    details={"run_id": run_id},
                )
            record = self._approved_charter(session)
            self._charters.require_safe(record)
            self._check_run_within_charter(session, record.charter, run.request)
            self._check_run_gates(
                session,
                record,
                run.request,
                negative=entry.negative,
                mode=run.request.plan.enforcement_mode,
            )
        with self.passage(run.reservation_id):
            result = driver.start(run_id, actor=actor.id)
        return self.sync_run(result.id, tenant=actor.tenant)

    def sync_run(self, run_id: str, *, tenant: str) -> RunRecord:
        """Copy a closed run's evidence validity and package verification into the session
        (this is what makes an observe-only run count towards the enforcement gate)."""
        driver = self._driver()
        with self._lock:
            run = driver.get(run_id)
            session = self.get(run.reservation_id, tenant=tenant)
            if run.result is None or not run.is_closed:
                return run
            runs = tuple(
                r.evolve(validity=run.result.validity, package_verified=run.result.package_verified)
                if r.run_id == run_id
                else r
                for r in session.runs
            )
            if runs != session.runs:
                session = self._put(session.evolve(runs=runs))
                self._emit(
                    session,
                    "poc-service",
                    "poc.run.result",
                    {"run_id": run_id, "validity": run.result.validity.value},
                )
            return run

    def passage(self, reservation_id: str) -> AbstractContextManager[None]:
        """Let this thread's controller/lifecycle calls for the reservation through (a no-op
        without a guard). The POC provisioner uses it around the T13 lifecycle call."""
        return self._guard.passage(reservation_id) if self._guard is not None else nullcontext()

    def _enforcement_active(self, session: PocSession) -> bool:
        """Enforcement is on only while its approval is still valid; an expired, revoked or
        otherwise lapsed approval switches it off (and persists that)."""
        enforcement = session.enforcement
        if enforcement is None:
            return False
        decision = self._approvals.evaluate(
            enforcement.approval_request_id,
            principal=service_principal(session.tenant),
            subject_hash=enforcement.subject_hash,
        )
        if decision.allowed:
            return True
        lapsed = self._put(session.evolve(enforcement=None, enforcement_request_id=None))
        self._emit(
            lapsed, "poc-service", "poc.enforcement.lapse", {"rules": list(decision.rule_ids)}
        )
        return False

    def _driver(self) -> RunDriver:
        if self._runs is None:
            raise PocGateError(
                "no run controller is configured for this POC service", code="no_run_driver"
            )
        return self._runs

    def _check_run_within_charter(
        self, session: PocSession, charter: PocCharter, request: RunRequest
    ) -> None:
        plan = request.plan

        def refuse(code: str, message: str, **details: Any) -> OutsideCharterError:
            self._emit(
                session,
                request.requested_by.id,
                "poc.run.refused",
                {"reason_code": code, **{k: str(v) for k, v in details.items()}},
                outcome=AuditOutcome.DENIED,
            )
            return OutsideCharterError(message, code=code, details=details)

        if plan.test_case.test_case_id not in charter.permitted_test_cases:
            raise refuse(
                "test_case_outside_charter",
                f"test case {plan.test_case.test_case_id} is not permitted by the charter",
                test_case=plan.test_case.test_case_id,
            )
        if plan.control_class is not charter.control_class:
            raise refuse(
                "control_class_outside_charter",
                "the plan's control class is not the charter's",
                control_class=plan.control_class.value,
            )
        if plan.safety_class > charter.safety_mode:
            raise refuse(
                "safety_class_outside_charter",
                "the plan's safety class exceeds the charter's safety mode",
                safety_class=plan.safety_class.value,
            )
        if request.topology_revision.content_hash != session.topology.content_hash or (
            plan.topology_revision != session.topology
        ):
            raise refuse(
                "topology_outside_charter",
                "the run's topology is not the session's pinned revision",
            )
        bound = {n for b in plan.bindings for n in b.destination_nodes}
        outside = sorted(bound - set(charter.scope.target_nodes))
        if outside or not bound:
            raise refuse(
                "target_outside_charter",
                "the plan targets nodes the charter does not name: "
                + (", ".join(outside) or "no named target"),
                targets=", ".join(outside),
            )
        if plan.limits.max_duration_seconds > charter.max_run_duration_seconds:
            raise refuse(
                "duration_outside_charter", "the plan's duration exceeds the charter's limit"
            )
        if charter.max_rate_pps is not None and (
            plan.limits.max_rate_pps is None or plan.limits.max_rate_pps > charter.max_rate_pps
        ):
            raise refuse("rate_outside_charter", "the plan's rate exceeds the charter's limit")
        window = charter.window
        if not window.contains(request.starts_at) or (
            request.starts_at + timedelta(seconds=plan.limits.max_duration_seconds) > window.end
        ):
            raise refuse(
                "outside_charter_window", "the run does not fit inside the charter's window"
            )
        if request.reservation_id != session.reservation_id:
            raise refuse("reservation_outside_charter", "the run's reservation is not bound")
        if (
            plan.safety_class is SafetyClass.LIVE_FIRE_POC
            and request.requested_by.id not in charter.stop_authority.names
        ):
            raise refuse(
                "stop_authority_mismatch",
                "a live-fire run's stop authority is its requester, who must be named in "
                "the charter",
            )

    def _check_run_gates(
        self,
        session: PocSession,
        record: CharterRecord,
        request: RunRequest,
        *,
        negative: bool,
        mode: EnforcementMode,
    ) -> None:
        charter = record.charter
        stage: GateStage | None = None
        if mode is EnforcementMode.ENFORCEMENT:
            stage = GateStage.ENFORCEMENT
        elif negative:
            stage = GateStage.NEGATIVE_STIMULUS
        if stage is None:
            return
        revision = request.topology_revision
        if mode is EnforcementMode.ENFORCEMENT and not self._enforcement_active(session):
            result = self._enforcement_gate(session, charter, revision)
            self._audit_gate(
                record,
                request.requested_by.id,
                "poc.run.request",
                result,
                session.correlation_id,
            )
            raise PocGateError(
                "enforcement has not been enabled through the enforcement gate",
                code="enforcement_not_enabled",
                details={"failed": list(result.failed_codes)},
            )
        result = self._gate(session, charter, revision, stage)
        if not result.passed:
            self._audit_gate(
                record,
                request.requested_by.id,
                "poc.run.request",
                result,
                session.correlation_id,
            )
            code = (
                "baseline_not_healthy"
                if "poc.baseline_healthy" in result.failed_codes
                else "poc_gate_failed"
            )
            raise PocGateError(
                "negative stimulus needs a healthy baseline and a passing special gate"
                if negative
                else "the special gate is not satisfied",
                code=code,
                details={"failed": list(result.failed_codes)},
            )

    # -- audit ---------------------------------------------------------------------

    def _emit(
        self,
        session: PocSession,
        actor: str,
        action: str,
        details: dict[str, Any],
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="poc_session",
            subject_id=session.reservation_id,
            tenant=session.tenant,
            correlation_id=session.correlation_id,
            outcome=outcome,
            details={"charter_id": session.charter_id, **details},
        )

    def _audit_gate(
        self,
        record: CharterRecord,
        actor: str,
        action: str,
        gate: GateResult,
        correlation_id: str,
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="poc_charter",
            subject_id=record.charter.id,
            tenant=record.tenant,
            correlation_id=correlation_id,
            outcome=AuditOutcome.DENIED,
            details={"stage": gate.stage.name.lower(), "failed": list(gate.failed_codes)},
        )

    def _audit_decision(
        self, session: PocSession, actor: str, action: str, decision: PolicyDecision
    ) -> None:
        self._emit(
            session,
            actor,
            action,
            {"effect": decision.effect.value, "rules": list(decision.rule_ids)},
            outcome=AuditOutcome.DENIED,
        )


def _gate_error(gate: GateResult, message: str) -> PocGateError:
    return PocGateError(
        f"{message}: {', '.join(gate.failed_codes)}",
        code="poc_gate_failed",
        details={
            "control_class": gate.control_class.value,
            "stage": gate.stage.name.lower(),
            "failed": list(gate.failed_codes),
            "findings": [f.to_data() for f in gate.failures],
        },
    )


class PocProvisioner:
    """Provisions a POC range only through an approved charter.

    Wraps the T13 :class:`~cyberrange.workflow.RangeLifecycleService`: the lifecycle is
    never called unless :meth:`PocSessionService.authorize_provisioning` clears the
    reservation, so an unapproved charter provisions nothing."""

    def __init__(self, *, sessions: PocSessionService, lifecycle: RangeProvisioner) -> None:
        self._sessions = sessions
        self._lifecycle = lifecycle

    def provision(
        self,
        plan: Any,
        *,
        revision: TopologyRevision,
        charter_id: str,
        actor: Principal,
        idempotency_key: str | None = None,
    ) -> ProvisionResult:
        if (
            plan.source_revision.id != revision.id
            or plan.source_revision.content_hash != revision.content_hash
        ):
            raise OutsideCharterError(
                "the execution plan was not compiled from the given topology revision",
                code="plan_revision_mismatch",
                details={"plan_revision": plan.source_revision.id, "revision": revision.id},
            )
        if plan.tenant != actor.tenant:
            raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
        self._sessions.authorize_provisioning(
            charter_id,
            reservation_id=plan.reservation_id,
            revision=revision,
            actor=actor,
            correlation_id=plan.correlation_id,
        )
        with self._sessions.passage(plan.reservation_id):
            result = self._lifecycle.provision(
                plan, actor=actor.id, idempotency_key=idempotency_key
            )
        self._sessions.attach_range(plan.reservation_id, result.range.id, actor=actor)
        return result


__all__ = [
    "K_SESSION",
    "SUBJECT_ENFORCEMENT",
    "PocProvisioner",
    "PocReservationGuard",
    "PocSessionService",
    "RangeProvisioner",
    "RunDriver",
    "is_negative",
]
