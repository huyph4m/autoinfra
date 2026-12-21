"""Day-two lifecycle operations: suspend, resume, extend, reset, redeploy (task T42; D14).

Each operation is a durable :class:`~cyberrange.workflow.OperationRecord` with its own
persisted steps, driven one unit at a time by :meth:`LifecycleOperations.tick` exactly like
the provision workflow, so discarding the service between ticks and rebuilding it from the
store resumes without repeating a side effect:

* the **idempotency key** identifies the operation (``(range, key)`` is unique); a repeat
  returns the existing record and, if it had not finished, drives it on. The same key with
  different parameters is an ``IdempotencyConflictError``. One operation runs per range at
  a time (a second, different request is ``operation_in_progress``).
* every adapter step is persisted ``running`` before the call and ``succeeded`` /
  ``failed`` / ``timed_out`` after it (:meth:`WorkflowEngine.execute_step`), with the
  provision workflow's retry budget, and a step found ``running`` after a crash is re-run
  under the same key, which the adapter de-duplicates.
* **failure handling** mirrors provisioning: the committed steps are compensated in reverse
  (suspend <-> resume, create -> delete), ending ``compensated`` (nothing left behind) or
  ``stopped`` with operator actions naming the residual resources; the range then moves to
  ``Degraded`` (a failed reset, which cannot be undone, moves it to ``Invalid``).
* **range state** is the single source of truth for progress: the next unit is derived from
  the persisted range history and step rows, never from memory, so a resumed operation
  never repeats a transition (one state event per step) and every transition and operation
  event is audited on the reservation's correlation ID.

What each operation does
------------------------
``suspend``  Active: suspend every running compute workload (resources, port bindings and
             addresses are kept; the reservation is untouched) -> Suspended.
``resume``   Suspended: resume the suspended workloads -> Active, with the same resources.
``extend``   Active / Suspended / Expiring: extend the reservation (capacity and locks are
             re-checked over the added time by the reservation service; on a conflict the
             original is unchanged and the error names the holder). Expiring -> Active,
             cancelling the pending expiry. Never after teardown has started.
``reset``    Active -> Resetting: revert every checkpointed workload to the checkpoint
             snapshot -> ReadinessVerification -> Active (Invalid if readiness fails).
``redeploy`` Active -> Resetting: remove and re-create *one node* from the compiled plan's
             own steps for it (workload, port bindings, attachments, power, checkpoint) ->
             ReadinessVerification -> Active. Only that node's resources are touched
             (safety invariant 3); a node other nodes depend on is refused.

Capabilities are checked before anything changes (fail closed): an adapter whose manifest
lacks an operation the request needs (ESXi has no suspend/resume) is refused with
``operation_unsupported``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

from cyberrange.adapters import Adapter, AdapterRequest, get_operation
from cyberrange.compiler import ExecutionPlan, PlanStep
from cyberrange.domain import (
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    IdempotencyConflictError,
    IdPrefix,
    NotFoundError,
    PolicyDeniedError,
    RangeState,
    StateMachine,
    canonical_hash,
    canonical_json,
    derive_key,
    ensure_utc,
    load_json,
)
from cyberrange.workflow.errors import WorkflowError, WorkflowStateError
from cyberrange.workflow.model import (
    OperationKind,
    OperationRecord,
    OperationStep,
    OperatorAction,
    RangeRecord,
    StepRecord,
    StepStatus,
    WorkflowStatus,
)
from cyberrange.workflow.readiness import ReadinessResult
from cyberrange.workflow.screening import screen_actor

if TYPE_CHECKING:
    from cyberrange.workflow.lifecycle import RangeLifecycleService

_COMPUTE_KINDS = frozenset({"vm", "container"})
_CREATE_OPERATIONS = frozenset(
    {"compute.vm.create", "compute.vm.clone", "compute.container.create"}
)
_ENTRY_STATES = (RangeState.ACTIVE, RangeState.DEGRADED)
_RESET_STATES = (RangeState.RESETTING, RangeState.READINESS_VERIFICATION)
_ERRORS: dict[str, type[CyberRangeError]] = {
    cls.__name__: cls
    for cls in (
        ConflictError,
        PolicyDeniedError,
        DomainValidationError,
        NotFoundError,
        WorkflowStateError,
    )
}


class OperationError(WorkflowError):
    """A lifecycle operation was refused before it started."""

    default_code = "operation_error"


@dataclass(frozen=True)
class OperationResult:
    """What an operation produced: its durable record, its steps, and the range after it.

    ``replayed`` is true when the idempotency key matched an existing operation (which was
    driven on if it had not finished, and otherwise not re-run)."""

    operation: OperationRecord
    steps: tuple[StepRecord, ...]
    range: RangeRecord
    state: RangeState
    replayed: bool = False

    @property
    def ok(self) -> bool:
        return self.operation.status is WorkflowStatus.SUCCEEDED

    @property
    def touched_resource_ids(self) -> tuple[str, ...]:
        """Provider resources the steps' receipts report created or released."""
        out: dict[str, None] = {}
        for step in self.steps:
            for rid in (*step.created, *step.released):
                out.setdefault(rid, None)
        return tuple(out)


class LifecycleOperations:
    """The five operations, over a :class:`RangeLifecycleService`'s store and services."""

    def __init__(self, service: RangeLifecycleService) -> None:
        self._svc = service
        self._store = service._store
        self._engine = service._engine
        self._clock = service._clock
        self._ids = service._ids
        self._audit = service._audit

    # -- public entry points --------------------------------------------------------

    def suspend(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        return self._submit(OperationKind.SUSPEND, range_id, actor, idempotency_key, {})

    def resume(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        return self._submit(OperationKind.RESUME, range_id, actor, idempotency_key, {})

    def extend(
        self, range_id: str, *, new_end: datetime, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        """Extend the range's reservation to ``new_end``. A conflict (a lock or capacity
        taken over the added time, a spent extension allowance, an expired reservation)
        raises the reservation service's error after recording the rejected operation; the
        reservation is unchanged."""
        end = ensure_utc(new_end)
        return self._submit(
            OperationKind.EXTEND, range_id, actor, idempotency_key, {"new_end": end.isoformat()}
        )

    def reset(
        self, range_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        return self._submit(OperationKind.RESET, range_id, actor, idempotency_key, {})

    def redeploy_node(
        self, range_id: str, node: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        return self._submit(
            OperationKind.REDEPLOY, range_id, actor, idempotency_key, {"node": node}
        )

    def resume_operation(self, operation_id: str) -> OperationResult:
        """Drive an unfinished operation on (crash recovery); a finished one is returned."""
        op = self._require(operation_id)
        return self._drive(op, replayed=True)

    def recover(self) -> tuple[OperationResult, ...]:
        """Drive every unfinished operation to a terminal state (control-plane restart)."""
        return tuple(
            self._drive(op, replayed=True)
            for op in self._store.list_operations()
            if not op.status.terminal
        )

    def operations(self, range_id: str) -> tuple[OperationRecord, ...]:
        self._svc._require_range(range_id)
        return self._store.list_operations(range_id=range_id)

    def tick(self, operation_id: str) -> OperationRecord:
        """Advance one unit (one step, one compensation, or one transition)."""
        op = self._require(operation_id)
        if op.status.terminal:
            return op
        if op.status is WorkflowStatus.COMPENSATING:
            return self._compensate_tick(op)
        if op.kind is OperationKind.EXTEND:
            return self._extend_tick(op)
        return self._forward_tick(op)

    # -- submission -----------------------------------------------------------------

    def _submit(
        self,
        kind: OperationKind,
        range_id: str,
        actor: str,
        key: str | None,
        parameters: Mapping[str, str],
    ) -> OperationResult:
        actor = screen_actor(actor)
        record = self._svc._require_range(range_id)
        request_hash = canonical_hash(
            {"kind": kind.value, "range_id": range_id, "parameters": dict(parameters)}
        )
        if key is not None:
            existing = self._store.find_operation(range_id=range_id, idempotency_key=key)
            if existing is not None:
                self._check_same_request(existing, request_hash)
                return self._drive(existing, replayed=True)
        busy = [
            op for op in self._store.list_operations(range_id=range_id) if not op.status.terminal
        ]
        if busy:
            raise ConflictError(
                f"range {range_id} already has an unfinished {busy[0].kind.value} operation",
                code="operation_in_progress",
                details={"range_id": range_id, "operation_id": busy[0].id},
            )
        if key is None:
            count = len(self._store.list_operations(range_id=range_id))
            key = derive_key("op", kind.value, range_id, str(count))
        machine = self._svc._restore(range_id)
        steps = self._plan_steps(kind, record, machine, parameters)
        now = self._clock.now()
        op_id = self._ids.new_id(IdPrefix.WORKFLOW)
        specs = tuple(
            spec.evolve(
                request=spec.request.evolve(
                    idempotency_key=derive_key("op-step", op_id, str(i), spec.request.operation)
                ),
                step_id=derive_step_id(op_id, i),
            )
            for i, spec in enumerate(steps)
        )
        operation = OperationRecord(
            id=op_id,
            kind=kind,
            range_id=range_id,
            reservation_id=record.reservation_id,
            correlation_id=record.correlation_id,
            tenant=record.tenant,
            site=record.site,
            actor=actor,
            idempotency_key=key,
            request_hash=request_hash,
            parameters=self._stored_parameters(kind, record, parameters),
            steps=specs,
            created_at=now,
            updated_at=now,
        )
        step_records = tuple(
            StepRecord(
                workflow_id=op_id,
                step_id=s.step_id,
                stage=s.stage,
                family=s.family,
                operation=s.request.operation,
                effect=s.effect,
                target=s.request.target,
                compensation=s.compensation,
                idempotency_key=s.request.idempotency_key,
                retry_max_attempts=s.retry_max_attempts,
                retry_backoff_seconds=s.retry_backoff_seconds,
            )
            for s in specs
        )
        stored, created = self._store.get_or_create_operation(operation, step_records)
        if not created:
            self._check_same_request(stored, request_hash)
            return self._drive(stored, replayed=True)
        self._emit(
            stored,
            f"workflow.{kind.value}",
            AuditOutcome.SUCCESS,
            {"step_count": len(specs), "parameters": dict(parameters)},
        )
        return self._drive(stored, replayed=False)

    def _stored_parameters(
        self, kind: OperationKind, record: RangeRecord, parameters: Mapping[str, str]
    ) -> dict[str, str]:
        """The request's parameters; an extension also records the window end it started
        from (not part of the request identity) so crash recovery can tell whether the
        reservation service already applied it."""
        stored = dict(parameters)
        if kind is OperationKind.EXTEND:
            end = self._svc._reservations.get(record.reservation_id).reservation.window.end
            stored["base_end"] = end.isoformat()
        return stored

    @staticmethod
    def _check_same_request(existing: OperationRecord, request_hash: str) -> None:
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "the idempotency key was already used for a different operation request",
                details={"operation_id": existing.id, "kind": existing.kind.value},
            )

    def _drive(self, op: OperationRecord, *, replayed: bool) -> OperationResult:
        while not op.status.terminal:
            op = self.tick(op.id)
        if op.kind is OperationKind.EXTEND and op.status is WorkflowStatus.COMPENSATED:
            self._raise_recorded(op)
        return self._result(op, replayed=replayed)

    def _result(self, op: OperationRecord, *, replayed: bool) -> OperationResult:
        return OperationResult(
            operation=op,
            steps=self._store.steps(op.id),
            range=self._svc._require_range(op.range_id),
            state=self._svc._restore(op.range_id).state,
            replayed=replayed,
        )

    @staticmethod
    def _raise_recorded(op: OperationRecord) -> None:
        """Re-raise the error a rejected extension recorded (first run and replays alike)."""
        cls = _ERRORS.get(op.error_details.get("error_type", ""), WorkflowStateError)
        details = {k: load_json(v) for k, v in op.error_details.items() if k != "error_type"}
        raise cls(op.error_message or "extension rejected", code=op.error_code, details=details)

    # -- planning the steps ---------------------------------------------------------

    def _plan_steps(
        self,
        kind: OperationKind,
        record: RangeRecord,
        machine: StateMachine[RangeState],
        parameters: Mapping[str, str],
    ) -> tuple[OperationStep, ...]:
        """Check the preconditions (fail closed) and build the operation's steps."""
        state = machine.state
        if kind is OperationKind.EXTEND:
            if state not in (RangeState.ACTIVE, RangeState.SUSPENDED, RangeState.EXPIRING):
                raise self._not_in_state(record, state, "extend", "range_not_extendable")
            current = self._svc._reservations.get(record.reservation_id).reservation.window.end
            if datetime.fromisoformat(parameters["new_end"]) <= current:
                raise DomainValidationError(
                    "an extension must end later than the current window",
                    code="extension_not_later",
                    details={"range_id": record.id, "current_end": current.isoformat()},
                )
            return ()
        plan = self._svc._plan_of(record)
        adapters = self._svc._resolve(plan)
        compute = adapters.get(AdapterFamily.COMPUTE)
        if compute is None:
            raise OperationError(
                f"range {record.id} has no compute adapter", code="operation_unsupported"
            )
        if kind is OperationKind.SUSPEND:
            if state is not RangeState.ACTIVE:
                raise self._not_in_state(record, state, "suspend", "range_not_active")
            self._require_supported(compute, "compute.workload.suspend", "compute.workload.resume")
            return tuple(
                self._compute_step("suspend", "compute.workload.suspend", r.name, compute)
                for r in self._workloads(compute, record)
                if r.running and r.attributes.get("power") != "suspended"
            )
        if kind is OperationKind.RESUME:
            if state is not RangeState.SUSPENDED:
                raise self._not_in_state(record, state, "resume", "range_not_suspended")
            self._require_supported(compute, "compute.workload.resume", "compute.workload.suspend")
            return tuple(
                self._compute_step("resume", "compute.workload.resume", r.name, compute)
                for r in self._workloads(compute, record)
                if r.attributes.get("power") == "suspended"
            )
        if not self._can_enter_resetting(machine):
            raise self._not_in_state(record, state, kind.value, "range_not_active")
        if kind is OperationKind.RESET:
            if record.checkpoint is None:
                raise WorkflowStateError(
                    f"range {record.id} has no reset checkpoint", code="no_checkpoint"
                )
            self._require_supported(compute, "compute.workload.revert")
            snapshot = record.checkpoint.snapshot
            return tuple(
                self._compute_step(
                    "revert",
                    "compute.workload.revert",
                    workload,
                    compute,
                    parameters={"snapshot": snapshot},
                )
                for workload in record.checkpoint.workloads
            )
        return self._redeploy_steps(plan, adapters, parameters["node"])

    @staticmethod
    def _can_enter_resetting(machine: StateMachine[RangeState]) -> bool:
        return machine.state in _ENTRY_STATES and machine.can_transition(RangeState.RESETTING)

    @staticmethod
    def _not_in_state(
        record: RangeRecord, state: RangeState, verb: str, code: str
    ) -> WorkflowStateError:
        needs = {
            "range_not_active": "active",
            "range_not_suspended": "suspended",
            "range_not_extendable": "active, suspended or expiring",
        }.get(code, "ready")
        return WorkflowStateError(
            f"range {record.id} is {state.value}, not {needs}; cannot {verb}",
            code=code,
            details={"range_id": record.id, "state": state.value},
        )

    @staticmethod
    def _require_supported(adapter: Adapter, *operations: str) -> None:
        missing = [op for op in operations if not adapter.manifest.supports(op)]
        if missing:
            raise OperationError(
                f"adapter {adapter.name} does not support {', '.join(missing)}",
                code="operation_unsupported",
                details={"adapter": adapter.name, "operations": ", ".join(missing)},
            )

    def _workloads(self, compute: Adapter, record: RangeRecord) -> list[Any]:
        return sorted(
            (
                r
                for r in compute.provider_inventory(record.reservation_id)
                if r.kind in _COMPUTE_KINDS and r.state == "present"
            ),
            key=lambda r: r.name,
        )

    @staticmethod
    def _compute_step(
        stage: str,
        operation: str,
        target: str,
        adapter: Adapter,
        *,
        parameters: Mapping[str, Any] | None = None,
    ) -> OperationStep:
        spec = get_operation(operation)
        retry = adapter.manifest.runtime.retry
        return OperationStep(
            step_id="stp_pending",
            stage=stage,
            family=AdapterFamily.COMPUTE,
            request=AdapterRequest(
                operation=operation,
                idempotency_key="pending",
                target=target,
                parameters=dict(parameters or {}),
            ),
            effect=spec.effect,
            compensation=spec.compensation,
            retry_max_attempts=retry.max_attempts,
            retry_backoff_seconds=retry.backoff_seconds,
        )

    def _redeploy_steps(
        self, plan: ExecutionPlan, adapters: Mapping[AdapterFamily, Adapter], node: str
    ) -> tuple[OperationStep, ...]:
        """Remove then re-create exactly the named node, from the plan's own steps for it."""
        own = [s for s in plan.steps if s.operation in _CREATE_OPERATIONS and s.target == node]
        if len(own) != 1:
            raise OperationError(
                f"node {node!r} is not a compute node of this range's plan",
                code="unknown_node",
                details={"node": node},
            )
        dependents = sorted(
            s.target or ""
            for s in plan.steps
            if s.operation == "compute.container.create"
            and s.request.parameters.get("host") == node
        )
        if dependents:
            raise OperationError(
                f"node {node!r} hosts other nodes ({', '.join(dependents)}); redeploying it would "
                "remove their resources",
                code="node_has_dependents",
                details={"node": node, "dependents": ", ".join(dependents)},
            )
        binds = [
            s
            for s in plan.steps
            if s.operation == "network.port.bind" and s.request.parameters.get("workload") == node
        ]
        mirrors = [
            s
            for s in plan.steps
            if s.operation == "network.mirror.create"
            and s.request.parameters.get("destination_workload") == node
        ]
        rebuild = [
            s
            for s in plan.steps
            if s in own
            or s in binds
            or s in mirrors
            or (
                s.operation
                in {
                    "compute.workload.power_on",
                    "compute.workload.customize_os",
                    "compute.workload.snapshot",
                }
                and s.target == node
            )
        ]
        for step in (*rebuild,):
            self._require_supported(adapters[step.adapter.family], step.operation)
        compute = adapters[AdapterFamily.COMPUTE]
        network = adapters.get(AdapterFamily.NETWORK)
        remove: list[OperationStep] = []
        for step in mirrors:
            if network is None:
                break
            remove.append(
                _removal("network.mirror.delete", step.target, AdapterFamily.NETWORK, network, step)
            )
        for step in binds:
            if network is None:
                break
            remove.append(
                _removal("network.port.unbind", step.target, AdapterFamily.NETWORK, network, step)
            )
        remove.append(
            _removal("compute.workload.power_off", node, AdapterFamily.COMPUTE, compute, own[0])
        )
        remove.append(
            _removal("compute.workload.delete", node, AdapterFamily.COMPUTE, compute, own[0])
        )
        create = [_recreate(s, adapters[s.adapter.family]) for s in rebuild]
        return (*remove, *create)

    # -- extend ---------------------------------------------------------------------

    def _extend_tick(self, op: OperationRecord) -> OperationRecord:
        svc = self._svc
        record = svc._require_range(op.range_id)
        machine = svc._restore(op.range_id)
        new_end = datetime.fromisoformat(op.parameters["new_end"])
        if not op.extended:
            reservation = svc._reservations.get(op.reservation_id)
            base_end = datetime.fromisoformat(op.parameters["base_end"])
            window_end = reservation.reservation.window.end
            if window_end == new_end and window_end > base_end:
                # Crash between the reservation change and the marker: it was applied.
                return self._mark_extended(op)
            if machine.state not in (RangeState.ACTIVE, RangeState.SUSPENDED, RangeState.EXPIRING):
                return self._reject(
                    op,
                    self._not_in_state(record, machine.state, "extend", "range_not_extendable"),
                )
            try:
                svc._reservations.extend(op.reservation_id, new_end=new_end, actor=op.actor)
            except CyberRangeError as exc:
                return self._reject(op, exc)
            return self._mark_extended(op)
        if machine.state is RangeState.EXPIRING:
            svc._to(
                machine,
                record,
                RangeState.ACTIVE,
                actor=op.actor,
                reason="extended before teardown: pending expiry cancelled",
            )
            svc._emit(
                record,
                "range.expiry.cancelled",
                AuditOutcome.SUCCESS,
                {"new_end": new_end.isoformat(), "operation": op.id},
            )
            return op
        if machine.state not in (RangeState.ACTIVE, RangeState.SUSPENDED):
            # The reservation moved, but teardown (or a failure) took the range meanwhile.
            return self._halt(op, machine.state, "range left the extendable states")
        return self._finish(op, WorkflowStatus.SUCCEEDED)

    def _mark_extended(self, op: OperationRecord) -> OperationRecord:
        op = op.evolve(extended=True, updated_at=self._clock.now())
        self._store.update_operation(op)
        return op

    def _reject(self, op: OperationRecord, exc: CyberRangeError) -> OperationRecord:
        """Record a rejected extension: nothing changed, so it is ``compensated``."""
        details = {k: canonical_json(_plain(v)) for k, v in exc.details.items()}
        details["error_type"] = type(exc).__name__
        op = op.evolve(
            status=WorkflowStatus.COMPENSATED,
            error_code=exc.code,
            error_message=str(exc),
            error_details=details,
            updated_at=self._clock.now(),
        )
        self._store.update_operation(op)
        self._emit(
            op,
            f"workflow.{op.kind.value}.finish",
            AuditOutcome.DENIED if isinstance(exc, PolicyDeniedError) else AuditOutcome.FAILURE,
            {"status": op.status.value, "error": exc.code, "error_details": details},
        )
        return op

    # -- forward execution (suspend, resume, reset, redeploy) -----------------------

    def _forward_tick(self, op: OperationRecord) -> OperationRecord:
        svc = self._svc
        record = svc._require_range(op.range_id)
        machine = svc._restore(op.range_id)
        resets = op.kind in (OperationKind.RESET, OperationKind.REDEPLOY)
        if resets and machine.state in _ENTRY_STATES and not self._all_done(op):
            if not self._can_enter_resetting(machine):
                return self._halt(op, machine.state, "range cannot enter resetting")
            svc._to(
                machine,
                record,
                RangeState.RESETTING,
                actor=op.actor,
                reason=f"{op.kind.value}"
                + (f" {op.parameters['node']}" if resets and "node" in op.parameters else ""),
            )
            return op
        expected = self._expected_states(op)
        if machine.state not in expected:
            return self._halt(op, machine.state, "range left the states this operation runs in")
        plan = svc._plan_of(record)
        adapters = svc._resolve(plan)
        for spec in op.steps:
            step = self._store.get_step(op.id, spec.step_id)
            assert step is not None
            if step.status.done:
                continue
            if step.status.failed:
                return self._on_failure(op, spec, step)
            step, _ = self._engine.execute_step(
                op, adapters[spec.family], spec.request, spec.step_id
            )
            self._emit(
                op,
                f"workflow.{op.kind.value}.step",
                AuditOutcome.SUCCESS
                if step.status is StepStatus.SUCCEEDED
                else AuditOutcome.FAILURE,
                {
                    "step": spec.step_id,
                    "operation": step.operation,
                    "target": step.target or "",
                    "status": step.status.value,
                },
            )
            if step.status is StepStatus.SUCCEEDED:
                return op
            return self._on_failure(op, spec, step)
        return self._after_steps(op, record, machine, plan)

    @staticmethod
    def _expected_states(op: OperationRecord) -> tuple[RangeState, ...]:
        if op.kind is OperationKind.SUSPEND:
            return (RangeState.ACTIVE, RangeState.SUSPENDED)
        if op.kind is OperationKind.RESUME:
            return (RangeState.SUSPENDED, RangeState.ACTIVE)
        return (*_RESET_STATES, RangeState.ACTIVE)

    def _all_done(self, op: OperationRecord) -> bool:
        return all(self._store.get_step(op.id, s.step_id).status.done for s in op.steps)  # type: ignore[union-attr]

    def _after_steps(
        self,
        op: OperationRecord,
        record: RangeRecord,
        machine: StateMachine[RangeState],
        plan: ExecutionPlan,
    ) -> OperationRecord:
        svc = self._svc
        state = machine.state
        if op.kind is OperationKind.SUSPEND:
            if state is RangeState.ACTIVE:
                svc._to(machine, record, RangeState.SUSPENDED, actor=op.actor, reason="suspended")
            return self._finish(op, WorkflowStatus.SUCCEEDED)
        if op.kind is OperationKind.RESUME:
            if state is RangeState.SUSPENDED:
                svc._to(machine, record, RangeState.ACTIVE, actor=op.actor, reason="resumed")
            return self._finish(op, WorkflowStatus.SUCCEEDED)
        # reset / redeploy
        if state is RangeState.ACTIVE:
            return self._finish(op, WorkflowStatus.SUCCEEDED)
        if state is RangeState.RESETTING:
            svc._to(
                machine,
                record,
                RangeState.READINESS_VERIFICATION,
                actor=op.actor,
                reason=f"verifying readiness after {op.kind.value}",
            )
            return op
        readiness = svc._verify_readiness(plan, record)
        if readiness.passed:
            svc._to(
                machine,
                record,
                RangeState.ACTIVE,
                actor=op.actor,
                reason=f"ready after {op.kind.value}",
            )
            return self._finish(op, WorkflowStatus.SUCCEEDED)
        return self._readiness_failed(op, record, machine, readiness)

    def _readiness_failed(
        self,
        op: OperationRecord,
        record: RangeRecord,
        machine: StateMachine[RangeState],
        readiness: ReadinessResult,
    ) -> OperationRecord:
        failed = ", ".join(c.name for c in readiness.failures)
        svc = self._svc
        svc._to(
            machine,
            record,
            RangeState.INVALID,
            actor=op.actor,
            reason=f"readiness failed after {op.kind.value}",
        )
        svc._emit(record, "range.readiness", AuditOutcome.FAILURE, {"failed_checks": failed})
        action = OperatorAction(
            step_id=op.steps[-1].step_id if op.steps else op.id.replace("wf_", "stp_", 1),
            operation=f"{op.kind.value}.readiness",
            code="readiness_failed",
            detail=(
                f"readiness failed after {op.kind.value}: {failed}; inspect or tear the range down"
            ),
        )
        return self._stop(op, (action,), ())

    def _halt(self, op: OperationRecord, state: RangeState, why: str) -> OperationRecord:
        """The range left the states this operation can act in (for example it is being torn
        down). Stop without touching anything further and say so."""
        step_id = op.steps[-1].step_id if op.steps else "stp_" + op.id.split("_", 1)[1]
        action = OperatorAction(
            step_id=step_id,
            operation=op.kind.value,
            code="range_state_changed",
            detail=f"{why}: the range is {state.value}; the operation was stopped",
        )
        return self._stop(op, (action,), ())

    # -- failure handling -----------------------------------------------------------

    def _on_failure(
        self, op: OperationRecord, spec: OperationStep, step: StepRecord
    ) -> OperationRecord:
        op = op.evolve(failed_step_id=spec.step_id, updated_at=self._clock.now())
        if op.kind is OperationKind.RESET:
            # A revert cannot be undone: stop with an operator action and mark the range.
            action = OperatorAction(
                step_id=spec.step_id,
                operation=step.operation,
                code=step.error_code or "step_failed",
                detail=step.operator_action
                or f"reset step {spec.step_id} ({step.operation}) failed; the range is not "
                "at its checkpoint",
                resource_ids=tuple(step.created),
            )
            self._range_to(op, RangeState.INVALID, "reset failed")
            return self._stop(op, (action,), step.residual)
        op = op.evolve(status=WorkflowStatus.COMPENSATING)
        self._store.update_operation(op)
        self._emit(
            op,
            f"workflow.{op.kind.value}.compensate",
            AuditOutcome.FAILURE,
            {"failed_step": spec.step_id, "error_code": step.error_code or ""},
        )
        return op

    def _compensate_tick(self, op: OperationRecord) -> OperationRecord:
        svc = self._svc
        record = svc._require_range(op.range_id)
        adapters = svc._resolve(svc._plan_of(record))
        for spec in reversed(op.steps):
            step = self._store.get_step(op.id, spec.step_id)
            assert step is not None
            if not self._needs_compensation(step):
                continue
            assert spec.compensation is not None
            accepted = get_operation(spec.compensation).parameters
            request = AdapterRequest(
                operation=spec.compensation,
                idempotency_key=derive_key("op-comp", op.id, spec.step_id),
                target=step.target,
                parameters={k: v for k, v in spec.request.parameters.items() if k in accepted},
                timeout_seconds=spec.request.timeout_seconds,
            )
            done, _ = self._engine.execute_step(
                op,
                adapters[spec.family],
                request,
                spec.step_id,
                on_success=StepStatus.COMPENSATED,
                on_failure=StepStatus.COMPENSATION_FAILED,
                base=step,
            )
            self._emit(
                op,
                f"workflow.{op.kind.value}.compensation",
                AuditOutcome.SUCCESS
                if done.status is StepStatus.COMPENSATED
                else AuditOutcome.FAILURE,
                {"step": spec.step_id, "operation": spec.compensation, "status": done.status.value},
            )
            return op
        failures = [
            s for s in self._store.steps(op.id) if s.status is StepStatus.COMPENSATION_FAILED
        ]
        # The range ends Degraded when anything is left in doubt; a compensated suspend or
        # resume leaves it exactly where it started.
        redeploy = op.kind is OperationKind.REDEPLOY
        if failures:
            actions = tuple(
                OperatorAction(
                    step_id=s.step_id,
                    operation=s.compensation or s.operation,
                    code=s.error_code or "compensation_failed",
                    detail=s.operator_action
                    or f"could not roll back {s.step_id}; restore its resources by hand",
                    resource_ids=s.residual,
                )
                for s in failures
            )
            self._range_to(op, RangeState.DEGRADED, f"{op.kind.value} could not be rolled back")
            return self._stop(op, actions, tuple(r for s in failures for r in s.residual))
        if redeploy:
            self._range_to(op, RangeState.DEGRADED, "redeploy failed; the node is not deployed")
        return self._finish(op, WorkflowStatus.COMPENSATED)

    @staticmethod
    def _needs_compensation(step: StepRecord) -> bool:
        """Any attempted step that has an undo and has not been undone. Undos are idempotent
        and absent-tolerant (resume of a running workload, delete of a missing one), so an
        attempt whose outcome is unknown (timed out) is safely compensated too."""
        return step.compensation is not None and step.status not in {
            StepStatus.PENDING,
            StepStatus.COMPENSATED,
            StepStatus.COMPENSATION_FAILED,
        }

    def _range_to(self, op: OperationRecord, state: RangeState, reason: str) -> None:
        """Move the range to an exception state when the machine allows it."""
        svc = self._svc
        machine = svc._restore(op.range_id)
        if machine.state is state or not machine.can_transition(state):
            return
        svc._to(machine, svc._require_range(op.range_id), state, actor=op.actor, reason=reason)

    # -- finalisation ---------------------------------------------------------------

    def _finish(self, op: OperationRecord, status: WorkflowStatus) -> OperationRecord:
        op = op.evolve(status=status, updated_at=self._clock.now())
        self._store.update_operation(op)
        self._emit(
            op,
            f"workflow.{op.kind.value}.finish",
            AuditOutcome.SUCCESS if status is WorkflowStatus.SUCCEEDED else AuditOutcome.FAILURE,
            {"status": status.value},
        )
        return op

    def _stop(
        self,
        op: OperationRecord,
        actions: Sequence[OperatorAction],
        residuals: Sequence[str],
    ) -> OperationRecord:
        op = op.evolve(
            status=WorkflowStatus.STOPPED,
            operator_actions=tuple(actions),
            residual_resource_ids=tuple(dict.fromkeys(residuals)),
            updated_at=self._clock.now(),
        )
        self._store.update_operation(op)
        self._emit(
            op,
            f"workflow.{op.kind.value}.finish",
            AuditOutcome.FAILURE,
            {
                "status": WorkflowStatus.STOPPED.value,
                "residual_resource_ids": list(op.residual_resource_ids),
                "operator_actions": [a.detail for a in actions],
            },
        )
        return op

    # -- helpers --------------------------------------------------------------------

    def _require(self, operation_id: str) -> OperationRecord:
        op = self._store.get_operation(operation_id)
        if op is None:
            raise NotFoundError(
                f"no operation {operation_id!r}",
                code="operation_not_found",
                details={"operation_id": operation_id},
            )
        return op

    def _emit(
        self, op: OperationRecord, action: str, outcome: AuditOutcome, details: Mapping[str, Any]
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=op.actor,
                action=action,
                subject_type="operation",
                subject_id=op.id,
                tenant=op.tenant,
                correlation_id=op.correlation_id,
                outcome=outcome,
                details={
                    "reservation_id": op.reservation_id,
                    "range_id": op.range_id,
                    "kind": op.kind.value,
                    **dict(details),
                },
            )
        )


def _plain(value: Any) -> Any:
    """A JSON-safe copy of error details (anything else becomes its text)."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, str | bool | int | float) or value is None:
        return value
    return str(value)


def derive_step_id(operation_id: str, index: int) -> str:
    """A plan-style step ID (``stp_<16 hex>``) unique within one operation."""
    return "stp_" + derive_key("op-step-id", operation_id, str(index)).split(":", 1)[1][:16]


def _removal(
    operation: str,
    target: str | None,
    family: AdapterFamily,
    adapter: Adapter,
    basis: PlanStep,
) -> OperationStep:
    """A removal step for the node, with the retry budget of the plan step it undoes."""
    spec = get_operation(operation)
    return OperationStep(
        step_id="stp_pending",
        stage="remove",
        family=family,
        request=AdapterRequest(
            operation=operation, idempotency_key="pending", target=target, parameters={}
        ),
        effect=spec.effect,
        compensation=None,
        retry_max_attempts=basis.retry_max_attempts,
        retry_backoff_seconds=basis.retry_backoff_seconds,
    )


def _recreate(step: PlanStep, adapter: Adapter) -> OperationStep:
    """The plan step again, with its own parameters, under a fresh operation-scoped key."""
    del adapter
    return OperationStep(
        step_id="stp_pending",
        stage="recreate",
        family=step.adapter.family,
        request=AdapterRequest(
            operation=step.operation,
            idempotency_key="pending",
            target=step.target,
            parameters=dict(step.request.parameters),
            timeout_seconds=step.request.timeout_seconds,
        ),
        effect=step.effect,
        compensation=step.compensation,
        retry_max_attempts=step.retry_max_attempts,
        retry_backoff_seconds=step.retry_backoff_seconds,
    )


__all__ = [
    "LifecycleOperations",
    "OperationError",
    "OperationResult",
    "derive_step_id",
]
