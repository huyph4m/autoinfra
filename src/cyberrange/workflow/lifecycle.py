"""Range lifecycle service (task T13; plan §4.3 steps 5-6, §10.1 steps 5-7, §9).

``RangeLifecycleService`` drives one range through :class:`~cyberrange.domain.RangeState`
using the durable :class:`~cyberrange.workflow.WorkflowEngine` for the side effects:

* **provision** - Draft -> ... -> Provisioning (run the plan) -> Configuring ->
  ReadinessVerification (the :class:`~cyberrange.workflow.ReadinessGate`) -> Active, and
  records a reset checkpoint. A failed plan leaves the range non-Active (Invalid), rolled
  back or halted with operator actions by the engine. A failed readiness check leaves the
  range Invalid - inaccessible, no access granted, evidence and audit kept (acceptance 7).
* **reset** - Active -> Configuring, revert every workload to its checkpoint snapshot,
  re-verify readiness, -> Active.
* **expiry** - :meth:`expire_due` first sweeps expired grants and tunnels
  (:meth:`sweep_access`), then revokes access for every range whose reservation is due, and
  only then runs ``ReservationService.expire_due`` (T05 only expires on call; expiring
  frees the addresses, so access must already be gone - safety invariant 7). It then tears
  down every range whose reservation just expired: Active -> Expiring -> Teardown ->
  Archived. If revoking access fails for any due range, nothing is expired: the range waits
  in Teardown with its reservation held and the call raises ``access_revocation_failed``;
  the next call retries.
* **teardown** - current -> Teardown, revoke access, run the compiled reverse plan, release
  the reservation (freeing IP/VLAN/VRF/DNS), -> Archived. Access is revoked *before* any
  workload or network is removed (plan §4.3 step 6; safety invariant 7): users and tunnels
  must not stay live into a range whose segments are being deleted. A revocation that
  raises stops the teardown before the plan runs: nothing is removed, the range stays in
  Teardown and the reservation stays held. Teardown acts only on resources owned
  by the reservation - never another reservation's (invariant 3) - and its final cleanup
  sweep also removes any reservation-owned leftover the receipts missed. A teardown that
  cannot finish stays in Teardown with explicit operator actions - never a silent leftover;
  tearing down an already-Archived range is an idempotent no-op. The compiled plan's own
  ``REVOKE_ACCESS`` steps (``access.route.withdraw`` / ``access.tunnel.delete`` for tunnels
  the plan created) run second in the plan, ahead of every removal step.
* **reconcile** - compare provider truth with recorded receipts and report orphans/missing
  without deleting anything (:class:`~cyberrange.workflow.Reconciler`).

Caller-supplied ``actor`` and ``reason`` strings are screened before any committed state
change (:mod:`cyberrange.workflow.screening`), and every state change emits an audit event
on the reservation's correlation ID.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from cyberrange.adapters import Adapter, AdapterRegistry, ConnectionRef, WorkloadContext
from cyberrange.compiler import ExecutionPlan, TeardownStage
from cyberrange.domain import (
    RANGE_LIFECYCLE,
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    IdFactory,
    IdPrefix,
    PocSessionRequiredError,
    RangeState,
    StateMachine,
)
from cyberrange.inventory import AllocationService, ReservationService, ReservationState
from cyberrange.workflow.engine import DEFAULT_CONTEXT_TTL, WorkflowEngine
from cyberrange.workflow.errors import WorkflowNotFoundError, WorkflowStateError
from cyberrange.workflow.model import (
    Checkpoint,
    OperationRecord,
    RangeRecord,
    StepStatus,
    WorkflowRecord,
    WorkflowStatus,
)
from cyberrange.workflow.operations import LifecycleOperations, OperationResult
from cyberrange.workflow.readiness import ReadinessGate, ReadinessResult
from cyberrange.workflow.reconcile import Reconciler, ReconciliationReport
from cyberrange.workflow.screening import screen_actor, screen_reason
from cyberrange.workflow.store import WorkflowStore

POC_SESSION_REQUIRED = PocSessionRequiredError.default_code


@runtime_checkable
class PocGuard(Protocol):
    """Whether a reservation may be provisioned by a direct (non-POC) caller."""

    def refuses(self, reservation_id: str) -> bool:
        """True when ``reservation_id`` is charter-bound (or cannot be shown not to be) and
        the current call is not inside the POC provisioner's passage."""
        ...


RESET_SNAPSHOT = "ready"
"""The snapshot name the compiler's bootstrap step records and reset reverts to."""

_PROVISION_CHAIN = (
    RangeState.DRAFT,
    RangeState.VALIDATING,
    RangeState.WAITING_FOR_APPROVAL,
    RangeState.SCHEDULED,
    RangeState.PROVISIONING,
    RangeState.CONFIGURING,
    RangeState.READINESS_VERIFICATION,
    RangeState.ACTIVE,
)
"""The linear states a healthy provisioning walks, in order (plan §4.3)."""


@runtime_checkable
class AccessRevoker(Protocol):
    """Pluggable access revocation, invoked at teardown before anything is removed.

    Implemented by :class:`cyberrange.access.ReservationAccessRevoker` (user grants and
    site-to-site tunnels held by the access services). It runs before the compiled teardown
    plan removes any workload or network, and so before the reservation frees addresses,
    honouring "revoke access before releasing addresses" (safety invariant 7). It must
    raise if anything is left behind; the lifecycle then removes nothing."""

    def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
        """Revoke every access grant for the reservation; return the revoked grant IDs."""
        ...


@runtime_checkable
class AccessSweeper(Protocol):
    """Anything that expires time-bound access on demand (``AccessService`` for grants,
    ``SiteToSiteService`` for tunnels). The lifecycle's expiry path calls it so access
    never outlives its expiry until someone happens to tear the range down."""

    def sweep_expired(self) -> Sequence[object]:
        """Expire (and revoke the credentials of) everything past its expiry."""
        ...


@dataclass(frozen=True)
class AccessSweepResult:
    """What one :meth:`RangeLifecycleService.sweep_access` pass did."""

    swept: int
    failures: tuple[str, ...] = ()
    """``<sweeper class>: <error code>`` for every sweeper that raised (also audited)."""


@dataclass(frozen=True)
class ProvisionResult:
    """What a provisioning attempt produced."""

    range: RangeRecord
    workflow: WorkflowRecord
    readiness: ReadinessResult | None
    state: RangeState


@dataclass(frozen=True)
class StepNote:
    """An (operation, target) pair naming one teardown step in a report."""

    operation: str
    target: str | None


@dataclass(frozen=True)
class TeardownResult:
    """What a teardown attempt produced.

    ``reservation_released`` means "the reservation is not held after this teardown": it is
    ``True`` whether this teardown released it, provisioning's rollback already had, or a
    repeat request replays the outcome, and ``False`` only while it is still held.

    ``already_absent`` lists the teardown steps whose receipt reported nothing there to act
    on, and ``empty_evidence_exports`` the collectors whose ``telemetry.artifacts.export``
    found nothing collected, so an operator can tell an empty evidence export from a clean
    one. ``unverified_steps`` lists succeeded steps whose receipt could not be retrieved
    (for example a lost receipt store): their outputs are unknown, so an export among them
    must not be read as clean (fail closed).
    """

    range: RangeRecord
    workflow: WorkflowRecord
    state: RangeState
    reservation_released: bool
    reconciliation: ReconciliationReport
    already_absent: tuple[StepNote, ...] = ()
    empty_evidence_exports: tuple[str, ...] = ()
    unverified_steps: tuple[StepNote, ...] = ()


@dataclass(frozen=True)
class _TeardownNotes:
    absent: tuple[StepNote, ...] = ()
    empty_exports: tuple[str, ...] = ()
    unverified: tuple[StepNote, ...] = ()


class RangeLifecycleService:
    """Drives ranges through their lifecycle on top of the workflow engine."""

    def __init__(
        self,
        *,
        store: WorkflowStore,
        engine: WorkflowEngine,
        registry: AdapterRegistry,
        reservations: ReservationService,
        allocations: AllocationService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        poc_guard: PocGuard,
        readiness_gate: ReadinessGate | None = None,
        access_revoker: AccessRevoker | None = None,
        access_sweepers: Sequence[AccessSweeper] = (),
        context_ttl: timedelta = DEFAULT_CONTEXT_TTL,
    ) -> None:
        self._poc_guard = poc_guard
        self._store = store
        self._engine = engine
        self._registry = registry
        self._reservations = reservations
        self._allocations = allocations
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._gate = readiness_gate if readiness_gate is not None else ReadinessGate()
        self._access = access_revoker
        self._sweepers = tuple(access_sweepers)
        self._ttl = context_ttl
        self._operations = LifecycleOperations(self)

    # -- provision ------------------------------------------------------------------

    def provision(
        self, plan: ExecutionPlan, *, actor: str, idempotency_key: str | None = None
    ) -> ProvisionResult:
        """Provision a range from a compiled plan and verify readiness.

        Re-entrant: a second call for the same reservation returns the existing workflow,
        creates no new resources, and advances the range only as far as it has not already
        gone (safety invariant 4; acceptance 4). A range that already failed stays failed."""
        actor = screen_actor(actor)
        self._refuse_poc(plan, actor)
        record = self._range_for(plan)
        machine = self._restore(record.id)
        workflow = self._engine.create_provision(
            plan, actor=actor, range_id=record.id, idempotency_key=idempotency_key
        )
        record = self._bind_workflow(record, provision=workflow.id)
        if machine.state not in _PROVISION_CHAIN:  # already failed (Invalid); stay there
            return ProvisionResult(record, workflow, None, machine.state)

        machine = self._advance(machine, record, RangeState.PROVISIONING, actor=actor)
        workflow = self._engine.run(workflow.id)

        if workflow.status is not WorkflowStatus.SUCCEEDED:
            state = self._to(
                machine,
                record,
                RangeState.INVALID,
                actor=actor,
                reason=f"provisioning {workflow.status.value}",
            ).state
            if workflow.status is WorkflowStatus.COMPENSATED:
                self._release_reservation(record, actor=actor, reason="provisioning rolled back")
            return ProvisionResult(record, workflow, None, state)

        machine = self._advance(machine, record, RangeState.READINESS_VERIFICATION, actor=actor)
        readiness = self._verify_readiness(plan, record)
        if not readiness.passed:
            failed = ", ".join(c.name for c in readiness.failures)
            state = self._to(
                machine,
                record,
                RangeState.INVALID,
                actor=actor,
                reason=f"readiness failed: {failed}",
            ).state
            self._emit(record, "range.readiness", AuditOutcome.FAILURE, {"failed_checks": failed})
            return ProvisionResult(record, workflow, readiness, state)

        if record.checkpoint is None:
            record = self._record_checkpoint(plan, record)
        state = self._advance(machine, record, RangeState.ACTIVE, actor=actor).state
        self._emit(
            record, "range.readiness", AuditOutcome.SUCCESS, {"checks": len(readiness.checks)}
        )
        return ProvisionResult(record, workflow, readiness, state)

    def _refuse_poc(self, plan: ExecutionPlan, actor: str) -> None:
        """Refuse (and audit) a direct provision of a charter-bound reservation (task T29)."""
        if not self._poc_guard.refuses(plan.reservation_id):
            return
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action="range.provision",
                subject_type="reservation",
                subject_id=plan.reservation_id,
                tenant=plan.tenant,
                correlation_id=plan.correlation_id,
                outcome=AuditOutcome.DENIED,
                details={"reason": POC_SESSION_REQUIRED},
            )
        )
        raise PocSessionRequiredError(
            "the reservation is bound to a POC charter: it is provisioned through the POC "
            "provisioner only",
            details={"reservation_id": plan.reservation_id},
        )

    # -- reset ----------------------------------------------------------------------

    def reset(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> RangeRecord:
        """Revert every workload to the reset checkpoint and re-verify readiness.

        Runs as a durable operation (Active -> Resetting -> ReadinessVerification ->
        Active; see :mod:`cyberrange.workflow.operations`). Returns the range record; use
        :meth:`reset_operation` for the operation's own result."""
        return self.reset_operation(range_id, actor=actor, idempotency_key=idempotency_key).range

    # -- day-two operations (task T42; D14) ------------------------------------------

    def reset_operation(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        return self._operations.reset(range_id, actor=actor, idempotency_key=idempotency_key)

    def suspend(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        """Suspend the range's running workloads; reservation and addresses are kept."""
        return self._operations.suspend(range_id, actor=actor, idempotency_key=idempotency_key)

    def resume(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        """Resume a suspended range with the resources and addresses it had."""
        return self._operations.resume(range_id, actor=actor, idempotency_key=idempotency_key)

    def extend(
        self, range_id: str, *, new_end: datetime, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        """Extend the range's reservation; an Expiring range returns to Active."""
        return self._operations.extend(
            range_id, new_end=new_end, actor=actor, idempotency_key=idempotency_key
        )

    def redeploy_node(
        self, range_id: str, node: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        """Remove and re-create exactly one node of the range."""
        return self._operations.redeploy_node(
            range_id, node, actor=actor, idempotency_key=idempotency_key
        )

    def resume_operation(self, operation_id: str) -> OperationResult:
        """Drive an unfinished operation on (crash recovery)."""
        return self._operations.resume_operation(operation_id)

    def recover_operations(self) -> tuple[OperationResult, ...]:
        """Drive every unfinished operation to a terminal state."""
        return self._operations.recover()

    def tick_operation(self, operation_id: str) -> OperationRecord:
        """Advance one operation by one unit (used by recovery and tests)."""
        return self._operations.tick(operation_id)

    def operations(self, range_id: str) -> tuple[OperationRecord, ...]:
        return self._operations.operations(range_id)

    # -- expiry ---------------------------------------------------------------------

    def expire_due(
        self, *, actor: str = "system", reason: str = "reservation expired"
    ) -> tuple[TeardownResult, ...]:
        """Expire due reservations (T05) and tear down every range they belonged to.

        Order matters: expiring a reservation frees its addresses, so access is revoked for
        every due range *first*. If any revocation fails, no reservation is expired (the
        failed range waits in Teardown with its reservation held) and the call raises
        ``access_revocation_failed``; the next call retries."""
        actor = screen_actor(actor)
        reason = screen_reason(reason)
        self.sweep_access(actor=actor)
        self.mark_expiring(actor=actor)
        # One clock read decides who is due, and exactly that set is handed on: access is
        # revoked for the due ranges and only those reservations (plus due ones that have no
        # range, so no access) are expired. A reservation that crosses its expiry after this
        # read is not expired in this pass; the next pass revokes it first.
        due = self._due_reservations(self._clock.now())
        revoked = self._revoke_due_ranges(due, actor=actor, reason=reason)
        with_range = {r.reservation_id for r in self._store.list_ranges()}
        only = {rid for rid in due if rid not in with_range} | {
            r.reservation_id for r in self._store.list_ranges() if r.id in revoked
        }
        expired = {r.id for r in self._reservations.expire_due(actor=actor, only=only)}
        for record in self._store.list_ranges():
            if record.reservation_id in expired and record.id not in revoked:
                self._emit(
                    record,
                    "range.access.revoke_late",
                    AuditOutcome.FAILURE,
                    {"detail": "reservation expired before its access was revoked"},
                )
        results: list[TeardownResult] = []
        for record in self._store.list_ranges():
            if record.reservation_id not in expired:
                continue
            machine = self._restore(record.id)
            if machine.state in RANGE_LIFECYCLE.terminal:
                continue
            machine = self._begin_expiry(machine, record, actor=actor)
            results.append(
                self._teardown(
                    record,
                    machine,
                    actor=actor,
                    reason=reason,
                    access_revoked=record.id in revoked,
                )
            )
        return tuple(results)

    def mark_expiring(self, *, actor: str = "system") -> tuple[str, ...]:
        """Move every Active range whose window has ended but whose grace period has not
        (its reservation is still held) to Expiring, where an extension can still rescue it
        (D14). Returns the range IDs moved. Nothing is removed."""
        actor = screen_actor(actor)
        now = self._clock.now()
        moved: list[str] = []
        for record in self._store.list_ranges():
            machine = self._restore(record.id)
            if machine.state is not RangeState.ACTIVE:
                continue
            reservation = self._reservations.get(record.reservation_id)
            if reservation.state is not ReservationState.HELD:
                continue
            if reservation.reservation.window.end <= now:
                self._to(machine, record, RangeState.EXPIRING, actor=actor, reason="window ended")
                moved.append(record.id)
        return tuple(moved)

    def _begin_expiry(
        self, machine: StateMachine[RangeState], record: RangeRecord, *, actor: str
    ) -> StateMachine[RangeState]:
        """Active (or Suspended, via Active) -> Expiring; any other state is left alone."""
        if machine.state is RangeState.SUSPENDED:
            machine = self._to(
                machine,
                record,
                RangeState.ACTIVE,
                actor=actor,
                reason="window ended while suspended",
            )
        if machine.state is RangeState.ACTIVE:
            machine = self._to(
                machine, record, RangeState.EXPIRING, actor=actor, reason="window ended"
            )
        return machine

    def _enter_teardown(
        self,
        machine: StateMachine[RangeState],
        record: RangeRecord,
        *,
        actor: str,
        reason: str,
    ) -> StateMachine[RangeState]:
        """Move to Teardown by a legal path: a Suspended range leaves suspension first, and
        a range caught mid-operation (Resetting, ReadinessVerification) is marked Invalid,
        the halted state whose recovery is teardown."""
        if machine.state is RangeState.TEARDOWN:
            return machine
        if machine.state is RangeState.SUSPENDED:
            machine = self._to(
                machine, record, RangeState.ACTIVE, actor=actor, reason="leaving suspension"
            )
        if not machine.can_transition(RangeState.TEARDOWN):
            machine = self._to(
                machine, record, RangeState.INVALID, actor=actor, reason="interrupted by teardown"
            )
        return self._to(machine, record, RangeState.TEARDOWN, actor=actor, reason=reason)

    def sweep_access(self, *, actor: str = "system") -> AccessSweepResult:
        """Expire grants and tunnels past their own expiry (T08 ``sweep_expired``).

        Every sweeper runs even if another fails; a failure is audited, never swallowed
        silently, and reported in the result. It does not block expiry: the teardown's
        access revocation still removes whatever a failed sweep left."""
        actor = screen_actor(actor)
        swept = 0
        failures: list[str] = []
        for sweeper in self._sweepers:
            name = type(sweeper).__name__
            try:
                swept += len(sweeper.sweep_expired())
            except Exception as exc:
                code = exc.code if isinstance(exc, CyberRangeError) else type(exc).__name__
                failures.append(f"{name}: {code}")
        self._emit_sweep(actor, swept, failures)
        return AccessSweepResult(swept=swept, failures=tuple(failures))

    def _due_reservations(self, now: datetime) -> frozenset[str]:
        """IDs of held reservations past their expiry or approval deadline at ``now``."""
        return frozenset(
            r.id
            for r in self._reservations.list(state=ReservationState.HELD)
            if r.reservation.is_expired_at(now)
            or (r.approval_deadline is not None and now >= r.approval_deadline)
        )

    def _revoke_due_ranges(self, due: frozenset[str], *, actor: str, reason: str) -> set[str]:
        """Revoke access for every live range whose reservation is held and past expiry,
        moving each to Teardown first. Returns the range IDs whose access is now revoked;
        raises after trying all of them if any revocation failed."""
        revoked: set[str] = set()
        failed: dict[str, str] = {}
        for record in self._store.list_ranges():
            machine = self._restore(record.id)
            if machine.state in RANGE_LIFECYCLE.terminal:
                continue
            if record.reservation_id not in due:
                continue
            machine = self._begin_expiry(machine, record, actor=actor)
            machine = self._enter_teardown(machine, record, actor=actor, reason=reason)
            try:
                self._revoke_access(record, actor=actor)
            except Exception as exc:
                failed[record.id] = (
                    exc.code if isinstance(exc, CyberRangeError) else type(exc).__name__
                )
            else:
                revoked.add(record.id)
        if failed:
            raise WorkflowStateError(
                "access could not be revoked for expiring ranges; no reservation was expired "
                "and nothing was removed",
                code="access_revocation_failed",
                details={"ranges": dict(sorted(failed.items()))},
            )
        return revoked

    # -- teardown -------------------------------------------------------------------

    def teardown(self, range_id: str, *, actor: str, reason: str = "closeout") -> TeardownResult:
        """Tear a range down with the compiled reverse plan and release its reservation."""
        actor = screen_actor(actor)
        reason = screen_reason(reason)
        record = self._require_range(range_id)
        machine = self._restore(range_id)
        return self._teardown(record, machine, actor=actor, reason=reason)

    def _teardown(
        self,
        record: RangeRecord,
        machine: StateMachine[RangeState],
        *,
        actor: str,
        reason: str,
        access_revoked: bool = False,
    ) -> TeardownResult:
        if machine.state in RANGE_LIFECYCLE.terminal:
            # Already torn down: an idempotent no-op returning the existing outcome.
            return self._existing_teardown_result(record)
        machine = self._enter_teardown(machine, record, actor=actor, reason=reason)

        # Revoke access before anything is removed (plan §4.3 step 6; safety invariant 7).
        # If revocation raises, nothing below runs: no workload or network is removed, the
        # range stays in Teardown and the reservation stays held, so a retry can finish.
        if not access_revoked:
            self._revoke_access(record, actor=actor)

        plan = self._plan_of(record)
        workflow = self._engine.create_teardown(plan, actor=actor, range_id=record.id)
        record = self._bind_workflow(record, teardown=workflow.id)
        workflow = self._engine.run(workflow.id)

        notes = _TeardownNotes()
        if workflow.status is WorkflowStatus.SUCCEEDED:
            # Computed before the reservation is released: a failure here leaves the range
            # in Teardown with the reservation held, so a retry can finish.
            notes = self._teardown_notes(record, workflow)
            self._release_reservation(record, actor=actor, reason=reason)
            if notes.empty_exports or notes.unverified:
                self._emit(
                    record,
                    "range.teardown.evidence_export_empty"
                    if notes.empty_exports
                    else "range.teardown.report_incomplete",
                    AuditOutcome.SUCCESS if not notes.unverified else AuditOutcome.FAILURE,
                    {
                        "workflow": workflow.id,
                        "collectors": list(notes.empty_exports),
                        "unverified_steps": [
                            [n.operation, n.target or ""] for n in notes.unverified
                        ],
                    },
                )
            self._to(machine, record, RangeState.ARCHIVED, actor=actor, reason="torn down")
        else:
            self._emit(
                record,
                "range.teardown",
                AuditOutcome.FAILURE,
                {
                    "workflow": workflow.id,
                    "status": workflow.status.value,
                    "residual_resource_ids": list(workflow.residual_resource_ids),
                    "operator_actions": [a.detail for a in workflow.operator_actions],
                },
            )
        reconciliation = self.reconcile(record.id)
        return TeardownResult(
            range=self._require_range(record.id),
            workflow=workflow,
            state=self._restore(record.id).state,
            reservation_released=self._reservation_not_held(record),
            reconciliation=reconciliation,
            already_absent=notes.absent,
            empty_evidence_exports=notes.empty_exports,
            unverified_steps=notes.unverified,
        )

    def _existing_teardown_result(self, record: RangeRecord) -> TeardownResult:
        """Reconstruct the outcome of a teardown that already ran (idempotent re-request)."""
        if record.teardown_workflow_id is None:
            raise WorkflowStateError(
                f"range {record.id} is terminal but has no teardown workflow",
                code="no_teardown_workflow",
                details={"range_id": record.id},
            )
        workflow = self._store.get_workflow(record.teardown_workflow_id)
        assert workflow is not None
        notes = (
            self._teardown_notes(record, workflow)
            if workflow.status is WorkflowStatus.SUCCEEDED
            else _TeardownNotes()
        )
        return TeardownResult(
            range=record,
            workflow=workflow,
            state=self._restore(record.id).state,
            reservation_released=self._reservation_not_held(record),
            reconciliation=self.reconcile(record.id),
            already_absent=notes.absent,
            empty_evidence_exports=notes.empty_exports,
            unverified_steps=notes.unverified,
        )

    def _teardown_notes(self, record: RangeRecord, workflow: WorkflowRecord) -> _TeardownNotes:
        """Steps whose stored receipt says ``already_absent``, which of them were evidence
        exports, and succeeded steps whose receipt cannot be retrieved (``unverified``)."""
        adapters = self._resolve(self._plan_of(record))
        absent: list[StepNote] = []
        unverified: list[StepNote] = []
        exports: list[str] = []
        for step in self._store.steps(workflow.id):
            if step.status is not StepStatus.SUCCEEDED:
                continue
            note = StepNote(step.operation, step.target)
            adapter = adapters.get(step.family)
            receipt = (
                None
                if adapter is None or step.receipt_id is None
                else adapter.receipt_store.get(
                    adapter.name, record.reservation_id, step.idempotency_key
                )
            )
            if receipt is None or receipt.id != step.receipt_id:
                unverified.append(note)
                continue
            if receipt.outputs.get("already_absent") is not True:
                continue
            absent.append(note)
            if step.operation == "telemetry.artifacts.export" and step.target is not None:
                exports.append(step.target)
        return _TeardownNotes(tuple(absent), tuple(exports), tuple(unverified))

    def _reservation_not_held(self, record: RangeRecord) -> bool:
        return self._reservations.get(record.reservation_id).state is not ReservationState.HELD

    # -- reconcile ------------------------------------------------------------------

    def reconcile(self, range_id: str) -> ReconciliationReport:
        """Reconcile provider truth for a range against its recorded receipts (report only)."""
        record = self._require_range(range_id)
        plan = self._plan_of(record)
        reconciler = Reconciler(site=record.site, adapters=self._resolve(plan))
        report = reconciler.reconcile_reservation(record.reservation_id, self._recorded(record))
        self._emit(
            record,
            "range.reconcile",
            AuditOutcome.SUCCESS if report.clean else AuditOutcome.FAILURE,
            {
                "orphans": [f.resource_id for f in report.orphans],
                "missing": [f.resource_id for f in report.missing],
                "matched": len(report.matched),
            },
        )
        return report

    def reconcile_site(self, site: str) -> ReconciliationReport:
        """Reconcile a whole site: orphans are resources owned by reservations the control
        plane no longer tracks, or owned but unrecorded. Never deletes anything."""
        ranges = [r for r in self._store.list_ranges() if r.site == site]
        if not ranges:
            raise WorkflowStateError(
                f"no ranges known at site {site!r}", code="unknown_site", details={"site": site}
            )
        adapters = self._resolve(self._plan_of(ranges[0]))
        active: set[str] = set()
        recorded: dict[str, list[str]] = {}
        for record in ranges:
            held = self._reservations.get(record.reservation_id)
            if held.state is ReservationState.HELD:
                active.add(record.reservation_id)
            recorded[record.reservation_id] = list(self._recorded(record))
        reconciler = Reconciler(site=site, adapters=adapters)
        return reconciler.reconcile_site(
            active_reservation_ids=active, recorded_by_reservation=recorded
        )

    # -- reads ----------------------------------------------------------------------

    def range_state(self, range_id: str) -> RangeState:
        return self._restore(range_id).state

    def get_range(self, range_id: str) -> RangeRecord:
        return self._require_range(range_id)

    # -- internals ------------------------------------------------------------------

    def _range_for(self, plan: ExecutionPlan) -> RangeRecord:
        """The range for a plan's reservation, creating it on first provision."""
        for record in self._store.list_ranges():
            if record.reservation_id == plan.reservation_id:
                return record
        now = self._clock.now()
        record = RangeRecord(
            id=self._ids.new_id(IdPrefix.RANGE),
            tenant=plan.tenant,
            site=plan.site,
            plan_id=plan.id,
            reservation_id=plan.reservation_id,
            correlation_id=plan.correlation_id,
            created_at=now,
            updated_at=now,
        )
        self._store.create_range(record)
        self._emit(record, "range.create", AuditOutcome.SUCCESS, {"plan_id": plan.id})
        return record

    def _verify_readiness(self, plan: ExecutionPlan, record: RangeRecord) -> ReadinessResult:
        return self._gate.evaluate(
            adapters=self._resolve(plan),
            connectivity=plan.connectivity,
            reservation_id=record.reservation_id,
        )

    def _record_checkpoint(self, plan: ExecutionPlan, record: RangeRecord) -> RangeRecord:
        adapters = self._resolve(plan)
        workloads = (
            sorted(
                r.name
                for r in adapters[AdapterFamily.COMPUTE].provider_inventory(record.reservation_id)
                if r.kind in {"vm", "container"}
            )
            if AdapterFamily.COMPUTE in adapters
            else []
        )
        checkpoint = Checkpoint(
            id=self._ids.new_id(IdPrefix.CHECKPOINT),
            snapshot=RESET_SNAPSHOT,
            workloads=tuple(workloads),
            created_at=self._clock.now(),
        )
        record = record.evolve(checkpoint=checkpoint, updated_at=self._clock.now())
        self._store.update_range(record)
        return record

    def _revoke_access(self, record: RangeRecord, *, actor: str) -> None:
        """Revoke ALL access of the range: the services' grants and tunnels (the injected
        revoker) and the access resources the compiled plan created (its ``REVOKE_ACCESS``
        teardown steps). Any failure raises, so the caller removes and expires nothing."""
        try:
            revoked = (
                list(
                    self._access.revoke(
                        reservation_id=record.reservation_id,
                        correlation_id=record.correlation_id,
                        actor=actor,
                    )
                )
                if self._access is not None
                else []
            )
            steps = self._revoke_plan_access(record)
        except Exception as exc:
            code = exc.code if isinstance(exc, CyberRangeError) else type(exc).__name__
            self._emit(record, "range.access.revoke", AuditOutcome.FAILURE, {"error": code})
            raise
        self._emit(
            record,
            "range.access.revoke",
            AuditOutcome.SUCCESS,
            {"revoked": revoked, "plan_steps": steps},
        )

    def _revoke_plan_access(self, record: RangeRecord) -> int:
        """Run the plan's ``REVOKE_ACCESS`` teardown steps (route withdraw, then tunnel
        delete) ahead of the rest of the teardown. Each runs under its own idempotency key,
        so the later full teardown replays the recorded receipt instead of repeating it, and
        a retry after a failure resumes here. Returns how many steps ran."""
        plan = self._plan_of(record)
        steps = plan.teardown.steps_in_stage(TeardownStage.REVOKE_ACCESS)
        if not steps:
            return 0
        adapters = self._resolve(plan)
        for step in steps:
            adapter = adapters[step.adapter.family]
            context = self._context(record, adapter, plan=plan, step_connections=step.connections)
            attempts = 0
            while True:
                attempts += 1
                receipt = adapter.execute(context, step.request)
                if receipt.ok:
                    break
                retryable = receipt.error is not None and receipt.error.retryable
                if retryable and attempts < step.retry_max_attempts:
                    self._clock.sleep(step.retry_backoff_seconds)
                    continue
                raise WorkflowStateError(
                    f"access revocation step {step.id} ({step.operation}) failed; nothing "
                    "was removed",
                    code="access_revocation_failed",
                    details={
                        "step": step.id,
                        "operation": step.operation,
                        "error_code": receipt.error_code or "step_failed",
                    },
                )
        return len(steps)

    def _emit_sweep(self, actor: str, swept: int, failures: Sequence[str]) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action="range.access.sweep",
                subject_type="access_sweep",
                subject_id="range-lifecycle",
                tenant=None,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=AuditOutcome.FAILURE if failures else AuditOutcome.SUCCESS,
                details={"swept": swept, "failures": list(failures)},
            )
        )

    def _release_reservation(self, record: RangeRecord, *, actor: str, reason: str) -> bool:
        reservation = self._reservations.get(record.reservation_id)
        if reservation.state is not ReservationState.HELD:
            return False
        self._reservations.release(record.reservation_id, actor=actor, reason=reason)
        return True

    def _recorded(self, record: RangeRecord) -> tuple[str, ...]:
        """Resource IDs the control plane recorded for this reservation (its manifest):
        everything created across its workflows, minus anything released."""
        created: dict[str, None] = {}
        released: set[str] = set()
        for workflow in self._store.list_workflows():
            if workflow.reservation_id != record.reservation_id:
                continue
            for step in self._store.steps(workflow.id):
                for rid in step.created:
                    created.setdefault(rid, None)
                released.update(step.released)
        # Lifecycle operations (redeploy) create and release resources too (T42).
        for op in self._store.list_operations(range_id=record.id):
            for step in self._store.steps(op.id):
                for rid in step.created:
                    created.setdefault(rid, None)
                released.update(step.released)
        return tuple(rid for rid in created if rid not in released)

    def _plan_of(self, record: RangeRecord) -> ExecutionPlan:
        if record.provision_workflow_id is not None:
            return self._store.load_plan(record.provision_workflow_id)
        if record.teardown_workflow_id is not None:
            return self._store.load_plan(record.teardown_workflow_id)
        raise WorkflowNotFoundError(
            f"range {record.id} has no workflow to recover its plan from",
            code="no_plan",
            details={"range_id": record.id},
        )

    def _resolve(self, plan: ExecutionPlan) -> dict[AdapterFamily, Adapter]:
        return {
            pin.family: self._registry.resolve(pin, site=plan.site).require_adapter()
            for pin in plan.adapters
        }

    def _context(
        self,
        record: RangeRecord,
        adapter: Adapter,
        *,
        plan: ExecutionPlan | None = None,
        step_connections: Mapping[str, ConnectionRef] | None = None,
    ) -> WorkloadContext:
        now = self._clock.now()
        refs = sorted(adapter.manifest.policy.secret_references)
        resolved_plan = plan
        if resolved_plan is None:
            try:
                resolved_plan = self._plan_of(record)
            except WorkflowNotFoundError:
                resolved_plan = None
        connections = dict(resolved_plan.connections) if resolved_plan is not None else {}
        if step_connections is not None:
            connections.update(step_connections)
        return WorkloadContext(
            reservation_id=record.reservation_id,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
            site=record.site,
            actor="range-lifecycle",
            families=(adapter.family,),
            issued_at=now,
            expires_at=now + self._ttl,
            credentials={ref: f"secret://{record.site}/workflow/{ref}" for ref in refs},
            connections=connections,
            range_id=record.id,
        )

    def _bind_workflow(
        self, record: RangeRecord, *, provision: str | None = None, teardown: str | None = None
    ) -> RangeRecord:
        changes: dict[str, Any] = {"updated_at": self._clock.now()}
        if provision is not None:
            changes["provision_workflow_id"] = provision
        if teardown is not None:
            changes["teardown_workflow_id"] = teardown
        record = record.evolve(**changes)
        self._store.update_range(record)
        return record

    def _restore(self, range_id: str) -> StateMachine[RangeState]:
        return StateMachine.restore(
            RANGE_LIFECYCLE,
            self._clock,
            subject_id=range_id,
            history=self._store.transitions(range_id),
        )

    def _advance(
        self,
        machine: StateMachine[RangeState],
        record: RangeRecord,
        target: RangeState,
        *,
        actor: str,
    ) -> StateMachine[RangeState]:
        """Walk the provisioning chain forward to ``target``, skipping states already
        reached (so a re-entrant provision transitions each state at most once)."""
        chain = _PROVISION_CHAIN
        current = chain.index(machine.state)
        for state in chain[current + 1 : chain.index(target) + 1]:
            machine = self._to(machine, record, state, actor=actor, reason=f"-> {state.value}")
        return machine

    def _to(
        self,
        machine: StateMachine[RangeState],
        record: RangeRecord,
        state: RangeState,
        *,
        actor: str,
        reason: str,
    ) -> StateMachine[RangeState]:
        transition = machine.transition(state, actor=actor, reason=reason)
        self._store.append_transition(transition)
        self._emit(
            record,
            f"range.{state.value}",
            AuditOutcome.SUCCESS,
            {"from": transition.from_state, "reason": reason},
        )
        return machine

    def _require_range(self, range_id: str) -> RangeRecord:
        record = self._store.get_range(range_id)
        if record is None:
            raise WorkflowNotFoundError(
                f"no range {range_id!r}", code="range_not_found", details={"range_id": range_id}
            )
        return record

    def _emit(
        self, record: RangeRecord, action: str, outcome: AuditOutcome, details: Mapping[str, Any]
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor="range-lifecycle",
                action=action,
                subject_type="range",
                subject_id=record.id,
                tenant=record.tenant,
                correlation_id=record.correlation_id,
                outcome=outcome,
                details={"reservation_id": record.reservation_id, **dict(details)},
            )
        )


__all__ = [
    "RESET_SNAPSHOT",
    "AccessRevoker",
    "AccessSweepResult",
    "AccessSweeper",
    "ProvisionResult",
    "RangeLifecycleService",
    "StepNote",
    "TeardownResult",
]
