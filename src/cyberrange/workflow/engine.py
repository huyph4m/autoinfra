"""The durable workflow engine (task T13; plan §4.3 step 5, §9 reliability behaviours).

``WorkflowEngine`` executes a compiled :class:`~cyberrange.compiler.ExecutionPlan` as a
durable DAG of adapter calls. It persists every step's state *before* the side effect and
*after* the receipt (:mod:`cyberrange.workflow.store`), so a crashed and rebuilt engine
resumes from sqlite without repeating a completed side effect. It runs steps through the
T06 adapter contract with each step's idempotency key, per-step timeout, bounded retries
with backoff, and - for a provisioning pass - compensation of the committed steps in
reverse order when one fails (plan §4.3 step 5: "idempotency keys, retries, timeouts,
compensating actions").

Execution is driven one unit at a time by :meth:`tick`; :meth:`run` loops it to a terminal
state. One tick runs exactly one step (with its own retry budget) or compensates one step,
which is why discarding the engine between ticks and rebuilding it from the store resumes
cleanly (acceptance 3). The adapter contract makes every call idempotent on its key, so a
step that was ``running`` at the crash - its side effect perhaps already done, its outcome
not yet recorded - is safely re-run: the adapter returns the cached receipt or completes
its own partial work rather than duplicating it.

Outcomes
--------
* **provision** -> ``succeeded`` (every step done) · ``compensated`` (a step failed and the
  committed resources were all removed, zero residuals) · ``stopped`` (a step failed and
  compensation could not remove everything, so the workflow halts in a safe state with an
  explicit list of operator actions naming exactly what remains - plan §9).
* **teardown** -> ``succeeded`` · ``stopped`` (a teardown step failed; teardown steps are
  themselves the compensations, so there is nothing to roll back - it stops with operator
  actions). Teardown only ever acts on resources the plan recorded for this reservation,
  and the adapter refuses anything outside it (safety invariant 3).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from typing import Any, Protocol

from cyberrange.adapters import (
    Adapter,
    AdapterRegistry,
    AdapterRequest,
    ConnectionRef,
    ExecutionReceipt,
    ReceiptStatus,
    WorkloadContext,
    get_operation,
)
from cyberrange.compiler import ExecutionPlan, PlanStep
from cyberrange.domain import (
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    derive_key,
)
from cyberrange.workflow.errors import WorkflowNotFoundError
from cyberrange.workflow.model import (
    Effect,
    OperatorAction,
    StepRecord,
    StepStatus,
    WorkflowKind,
    WorkflowRecord,
    WorkflowStatus,
)
from cyberrange.workflow.screening import screen_actor
from cyberrange.workflow.store import WorkflowStore


class StepOwner(Protocol):
    """What :meth:`WorkflowEngine.execute_step` needs of the thing a step belongs to: a
    :class:`WorkflowRecord` or an :class:`~cyberrange.workflow.OperationRecord` (T42)."""

    @property
    def id(self) -> str: ...
    @property
    def site(self) -> str: ...
    @property
    def tenant(self) -> str: ...
    @property
    def actor(self) -> str: ...
    @property
    def reservation_id(self) -> str: ...
    @property
    def correlation_id(self) -> str: ...
    @property
    def range_id(self) -> str | None: ...


DEFAULT_CONTEXT_TTL = timedelta(hours=1)
"""How long each adapter call's workload context is valid (<= the contract's 24h cap)."""


class WorkflowEngine:
    """Executes compiled plans durably. See the module docstring for the model."""

    def __init__(
        self,
        *,
        store: WorkflowStore,
        registry: AdapterRegistry,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        context_ttl: timedelta = DEFAULT_CONTEXT_TTL,
        connections_for: Callable[[StepOwner], Mapping[str, ConnectionRef]] | None = None,
    ) -> None:
        self._store = store
        self._registry = registry
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._ttl = context_ttl
        self._connections_for = connections_for

    # -- creation -------------------------------------------------------------------

    def create_provision(
        self,
        plan: ExecutionPlan,
        *,
        actor: str,
        range_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkflowRecord:
        """Create (or return the existing) provisioning workflow for ``plan``.

        Dedup is per ``(reservation, kind)`` and atomic, so a second call for the same
        reservation - even concurrently - returns the existing workflow and creates no new
        steps, never allocating a second resource set (safety invariant 4; acceptance 4).
        A re-submit carrying a different plan, or a conflicting ``idempotency_key``, for an
        existing reservation raises :class:`IdempotencyConflictError`."""
        return self._create(plan, WorkflowKind.PROVISION, actor, range_id, idempotency_key)

    def create_teardown(
        self, plan: ExecutionPlan, *, actor: str, range_id: str | None = None
    ) -> WorkflowRecord:
        """Create (or return the existing) teardown workflow for ``plan.teardown``."""
        return self._create(plan, WorkflowKind.TEARDOWN, actor, range_id, None)

    def _create(
        self,
        plan: ExecutionPlan,
        kind: WorkflowKind,
        actor: str,
        range_id: str | None,
        idempotency_key: str | None,
    ) -> WorkflowRecord:
        actor = screen_actor(actor)
        plan_hash = plan.compute_hash()
        now = self._clock.now()
        steps = self._plan_steps(plan, kind)
        workflow = WorkflowRecord(
            id=self._ids.new_id(IdPrefix.WORKFLOW),
            kind=kind,
            plan_id=plan.id,
            tenant=plan.tenant,
            site=plan.site,
            actor=actor,
            reservation_id=plan.reservation_id,
            correlation_id=plan.correlation_id,
            plan_hash=plan_hash,
            range_id=range_id,
            idempotency_key=idempotency_key,
            status=WorkflowStatus.RUNNING,
            created_at=now,
            updated_at=now,
        )
        step_records = tuple(
            StepRecord(
                workflow_id=workflow.id,
                step_id=step.id,
                stage=str(step.stage.value),
                family=step.adapter.family,
                operation=step.operation,
                effect=step.effect,
                target=step.target,
                compensation=step.compensation,
                idempotency_key=step.idempotency_key,
                retry_max_attempts=step.retry_max_attempts,
                retry_backoff_seconds=step.retry_backoff_seconds,
            )
            for step in steps
        )
        # Atomic find-or-insert: two concurrent submissions for one reservation yield one
        # workflow (safety invariant 4; re-submit "returns the existing operation").
        stored, created = self._store.get_or_create_workflow(workflow, plan, step_records)
        if not created:
            self._check_idempotent(stored, plan_hash, idempotency_key)
            return stored
        self._emit(
            stored, f"workflow.{kind.value}", AuditOutcome.SUCCESS, {"step_count": len(steps)}
        )
        return stored

    @staticmethod
    def _check_idempotent(
        existing: WorkflowRecord, plan_hash: str, idempotency_key: str | None
    ) -> None:
        """A re-submit must describe the same operation: the same plan, and (if a client
        idempotency key is given) not a key that conflicts with the stored one."""
        if idempotency_key is not None and existing.idempotency_key not in (
            None,
            idempotency_key,
        ):
            raise IdempotencyConflictError(
                "a workflow for this reservation already exists under a different idempotency key",
                details={
                    "reservation_id": existing.reservation_id,
                    "workflow_id": existing.id,
                },
            )
        if existing.plan_hash != plan_hash:
            raise IdempotencyConflictError(
                "a workflow for this reservation already exists for a different plan",
                details={
                    "reservation_id": existing.reservation_id,
                    "workflow_id": existing.id,
                },
            )

    @staticmethod
    def _plan_steps(plan: ExecutionPlan, kind: WorkflowKind) -> Sequence[PlanStep]:
        return plan.steps if kind is WorkflowKind.PROVISION else plan.teardown.steps

    # -- execution ------------------------------------------------------------------

    def run(self, workflow_id: str) -> WorkflowRecord:
        """Drive the workflow to a terminal state and return it."""
        workflow = self._require(workflow_id)
        while not workflow.status.terminal:
            workflow = self.tick(workflow_id)
        return workflow

    def tick(self, workflow_id: str) -> WorkflowRecord:
        """Advance the workflow by one unit (run one step, or compensate one step)."""
        workflow = self._require(workflow_id)
        if workflow.status.terminal:
            return workflow
        plan = self._store.load_plan(workflow_id)
        steps = self._plan_steps(plan, workflow.kind)
        adapters = self._resolve_adapters(plan)
        if workflow.status is WorkflowStatus.COMPENSATING:
            return self._compensate_tick(workflow, plan, steps, adapters)
        return self._forward_tick(workflow, plan, steps, adapters)

    def _forward_tick(
        self,
        workflow: WorkflowRecord,
        plan: ExecutionPlan,
        steps: Sequence[PlanStep],
        adapters: dict[AdapterFamily, Adapter],
    ) -> WorkflowRecord:
        for step in steps:
            record = self._store.get_step(workflow.id, step.id)
            assert record is not None
            if record.status.done:
                continue
            if record.status.failed:
                return self._on_failure(workflow, step, record, adapters)
            record, _ = self.execute_step(
                workflow,
                adapters[step.adapter.family],
                step.request,
                step.id,
                step_connections=step.connections,
            )
            if record.status is StepStatus.SUCCEEDED:
                return workflow
            return self._on_failure(workflow, step, record, adapters)
        return self._finish(workflow, WorkflowStatus.SUCCEEDED)

    def _on_failure(
        self,
        workflow: WorkflowRecord,
        step: PlanStep,
        record: StepRecord,
        adapters: dict[AdapterFamily, Adapter],
    ) -> WorkflowRecord:
        workflow = workflow.evolve(failed_step_id=step.id, updated_at=self._clock.now())
        if workflow.compensate_on_failure:
            workflow = workflow.evolve(status=WorkflowStatus.COMPENSATING)
            self._store.update_workflow(workflow)
            self._emit(
                workflow,
                "workflow.compensate",
                AuditOutcome.FAILURE,
                {"failed_step": step.id, "error_code": record.error_code},
            )
            return workflow
        # Teardown: its steps are the compensations, so there is nothing to roll back. What
        # remains is whatever the reservation still owns at the provider (plan §9: name
        # exactly what remains for the operator).
        residual = sorted(
            resource.id
            for adapter in adapters.values()
            for resource in adapter.provider_inventory(workflow.reservation_id)
        )
        action = OperatorAction(
            step_id=step.id,
            operation=record.operation,
            code=record.error_code or "step_failed",
            detail=record.operator_action
            or f"teardown step {step.id} ({record.operation}) failed; complete it by hand",
            resource_ids=tuple(residual),
        )
        return self._stop(workflow, (action,), residual)

    def _compensate_tick(
        self,
        workflow: WorkflowRecord,
        plan: ExecutionPlan,
        steps: Sequence[PlanStep],
        adapters: dict[AdapterFamily, Adapter],
    ) -> WorkflowRecord:
        for step in reversed(list(steps)):
            record = self._store.get_step(workflow.id, step.id)
            assert record is not None
            if not self._needs_compensation(record):
                continue
            self._compensate_one(workflow, step, record, adapters[step.adapter.family])
            return workflow
        # Nothing left to compensate: finalise.
        failures = [
            s for s in self._store.steps(workflow.id) if s.status is StepStatus.COMPENSATION_FAILED
        ]
        if failures:
            actions = tuple(
                OperatorAction(
                    step_id=s.step_id,
                    operation=s.compensation or s.operation,
                    code=s.error_code or "compensation_failed",
                    detail=s.operator_action
                    or f"could not roll back {s.step_id}; remove its resources by hand",
                    resource_ids=s.residual,
                )
                for s in failures
            )
            residuals = tuple(r for s in failures for r in s.residual)
            return self._stop(workflow, actions, residuals)
        return self._finish(workflow, WorkflowStatus.COMPENSATED)

    @staticmethod
    def _needs_compensation(record: StepRecord) -> bool:
        """A committed (or partially committed) create step with resources still present."""
        if record.status in {StepStatus.COMPENSATED, StepStatus.COMPENSATION_FAILED}:
            return False
        return (
            record.effect is Effect.CREATE
            and record.compensation is not None
            and bool(record.residual)
        )

    def _compensate_one(
        self,
        workflow: WorkflowRecord,
        step: PlanStep,
        record: StepRecord,
        adapter: Adapter,
    ) -> None:
        assert record.compensation is not None
        # Carry the create step's parameters that the compensation also needs (e.g. the
        # snapshot name for ``compute.snapshot.delete``); drop the rest so the call does
        # not fail on unexpected parameters.
        accepted = get_operation(record.compensation).parameters
        parameters = {
            name: value for name, value in step.request.parameters.items() if name in accepted
        }
        request = AdapterRequest(
            operation=record.compensation,
            idempotency_key=_comp_key(workflow.reservation_id, step.id),
            target=record.target,
            parameters=parameters,
            timeout_seconds=step.request.timeout_seconds,
        )
        self.execute_step(
            workflow,
            adapter,
            request,
            step.id,
            on_success=StepStatus.COMPENSATED,
            on_failure=StepStatus.COMPENSATION_FAILED,
            base=record,
            step_connections=step.connections,
        )

    # -- one adapter call with retries ----------------------------------------------

    def execute_step(
        self,
        workflow: StepOwner,
        adapter: Adapter,
        request: AdapterRequest,
        step_id: str,
        *,
        on_success: StepStatus = StepStatus.SUCCEEDED,
        on_failure: StepStatus | None = None,
        base: StepRecord | None = None,
        step_connections: Mapping[str, ConnectionRef] | None = None,
    ) -> tuple[StepRecord, ExecutionReceipt]:
        """Run one adapter call, retrying a retryable failure within the step's budget.

        Persists ``running`` before the call and the outcome after it. ``on_failure`` of
        ``None`` means the terminal failure is ``timed_out`` or ``failed`` by receipt
        status (the forward pass); for compensation it is ``compensation_failed``."""
        record = base if base is not None else self._store.get_step(workflow.id, step_id)
        assert record is not None
        context = self._context(workflow, adapter, step_connections=step_connections)
        attempts = record.attempts
        # A step found already ``running`` is a crashed-and-resumed in-flight attempt, not a
        # new one: re-running it with the same key does not consume a retry slot (repeated
        # crashes at one step must not exhaust the budget). A fresh attempt always counts.
        resuming = record.status is StepStatus.RUNNING
        while True:
            if not resuming:
                attempts += 1
            resuming = False
            now = self._clock.now()
            record = record.evolve(
                status=StepStatus.RUNNING,
                attempts=attempts,
                started_at=record.started_at or now,
                updated_at=now,
            )
            self._store.update_step(record)
            receipt = adapter.execute(context, request)
            created = tuple(r.id for r in receipt.resources_created)
            released = tuple(r.id for r in receipt.resources_released)
            if receipt.ok:
                record = record.evolve(
                    status=on_success,
                    receipt_id=receipt.id,
                    created=_merge(record.created, created) if base is not None else created,
                    released=_merge(record.released, released),
                    error_code=None,
                    operator_action=None,
                    updated_at=self._clock.now(),
                )
                self._store.update_step(record)
                return record, receipt
            retryable = receipt.error is not None and receipt.error.retryable
            if retryable and attempts < record.retry_max_attempts:
                self._clock.sleep(record.retry_backoff_seconds)
                continue
            status = on_failure or (
                StepStatus.TIMED_OUT
                if receipt.status is ReceiptStatus.TIMED_OUT
                else StepStatus.FAILED
            )
            record = record.evolve(
                status=status,
                receipt_id=receipt.id,
                created=_merge(record.created, created),
                released=_merge(record.released, released),
                error_code=receipt.error_code,
                operator_action=receipt.error.operator_action if receipt.error else None,
                updated_at=self._clock.now(),
            )
            self._store.update_step(record)
            return record, receipt

    # -- finalisation ---------------------------------------------------------------

    def _finish(self, workflow: WorkflowRecord, status: WorkflowStatus) -> WorkflowRecord:
        workflow = workflow.evolve(status=status, updated_at=self._clock.now())
        self._store.update_workflow(workflow)
        outcome = (
            AuditOutcome.SUCCESS if status is WorkflowStatus.SUCCEEDED else AuditOutcome.FAILURE
        )
        self._emit(
            workflow, f"workflow.{workflow.kind.value}.finish", outcome, {"status": status.value}
        )
        return workflow

    def _stop(
        self,
        workflow: WorkflowRecord,
        actions: tuple[OperatorAction, ...],
        residuals: Sequence[str],
    ) -> WorkflowRecord:
        workflow = workflow.evolve(
            status=WorkflowStatus.STOPPED,
            operator_actions=actions,
            residual_resource_ids=tuple(dict.fromkeys(residuals)),
            updated_at=self._clock.now(),
        )
        self._store.update_workflow(workflow)
        self._emit(
            workflow,
            f"workflow.{workflow.kind.value}.finish",
            AuditOutcome.FAILURE,
            {
                "status": WorkflowStatus.STOPPED.value,
                "residual_resource_ids": list(workflow.residual_resource_ids),
                "operator_actions": [a.detail for a in actions],
            },
        )
        return workflow

    # -- helpers --------------------------------------------------------------------

    def _resolve_adapters(self, plan: ExecutionPlan) -> dict[AdapterFamily, Adapter]:
        return {
            pin.family: self._registry.resolve(pin, site=plan.site).require_adapter()
            for pin in plan.adapters
        }

    def _plan_connections(self, workflow: StepOwner) -> dict[str, ConnectionRef]:
        plan: ExecutionPlan | None = None
        if isinstance(workflow, WorkflowRecord):
            plan = self._store.load_plan(workflow.id)
        else:
            prov = self._store.find_workflow(
                reservation_id=workflow.reservation_id, kind=WorkflowKind.PROVISION
            )
            if prov is not None:
                plan = self._store.load_plan(prov.id)
        return dict(plan.connections) if plan is not None else {}

    def _context(
        self,
        workflow: StepOwner,
        adapter: Adapter,
        *,
        step_connections: Mapping[str, ConnectionRef] | None = None,
    ) -> WorkloadContext:
        now = self._clock.now()
        refs = sorted(adapter.manifest.policy.secret_references)
        credentials = {ref: f"secret://{workflow.site}/workflow/{ref}" for ref in refs}
        connections = self._plan_connections(workflow)
        if self._connections_for is not None:
            connections.update(self._connections_for(workflow))
        if step_connections is not None:
            connections.update(step_connections)
        return WorkloadContext(
            reservation_id=workflow.reservation_id,
            tenant=workflow.tenant,
            correlation_id=workflow.correlation_id,
            site=workflow.site,
            actor=workflow.actor,
            families=(adapter.family,),
            issued_at=now,
            expires_at=now + self._ttl,
            credentials=credentials,
            connections=connections,
            range_id=workflow.range_id,
        )

    def _require(self, workflow_id: str) -> WorkflowRecord:
        workflow = self._store.get_workflow(workflow_id)
        if workflow is None:
            raise WorkflowNotFoundError(
                f"no workflow {workflow_id!r}", details={"workflow_id": workflow_id}
            )
        return workflow

    def _emit(
        self,
        workflow: WorkflowRecord,
        action: str,
        outcome: AuditOutcome,
        details: dict[str, Any],
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=workflow.actor,
                action=action,
                subject_type="workflow",
                subject_id=workflow.id,
                tenant=workflow.tenant,
                correlation_id=workflow.correlation_id,
                outcome=outcome,
                details={
                    "reservation_id": workflow.reservation_id,
                    "kind": workflow.kind.value,
                    **details,
                },
            )
        )


def _comp_key(reservation_id: str, step_id: str) -> str:
    """A fresh, reservation-scoped idempotency key for a compensation call."""
    return derive_key("wf-comp", reservation_id, step_id)


def _merge(existing: tuple[str, ...], more: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((*existing, *more)))


__all__ = ["DEFAULT_CONTEXT_TTL", "StepOwner", "WorkflowEngine"]
