"""Persisted state of the workflow engine and range lifecycle (task T13; plan §4.3 step 5).

Everything here is a frozen :class:`~cyberrange.domain.DomainModel` that the stores write
to sqlite as canonical JSON and read back. The engine never mutates a record in place: it
:meth:`~cyberrange.domain.DomainModel.evolve` s a new value and writes it, so a crash
between two writes always leaves a consistent earlier version on disk.

Durability model (plan §3 "durable job state and idempotency keys")
-------------------------------------------------------------------
A :class:`WorkflowRecord` is one execution of a compiled plan - a provisioning pass over
``plan.steps`` or a teardown pass over ``plan.teardown.steps``. Each of its steps is a
:class:`StepRecord`, keyed by ``(workflow_id, step_id)`` because a compiled step ID is
revision-derived and only plan-unique, not globally unique (see the T10 compiler module
docstring). The engine persists a step's :class:`StepStatus` *before* it calls the adapter
(``running``) and *after* the receipt comes back (``succeeded`` / ``failed`` /
``timed_out``); on resume a ``succeeded`` step is skipped and a ``running`` step is re-run
with the same idempotency key, which the adapter deduplicates - so no side effect is ever
repeated (safety invariant 4).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field, NonNegativeInt, PositiveInt

from cyberrange.adapters import AdapterRequest, Effect
from cyberrange.domain import (
    AdapterFamily,
    ContentHash,
    CorrelationId,
    DomainModel,
    EntityId,
    FrozenMap,
    IdempotencyKey,
    Name,
    RangeId,
    ReservationId,
    Text,
    UtcDatetime,
    prefixed_id,
)
from cyberrange.domain import IdPrefix as _IdPrefix

WorkflowId = prefixed_id(_IdPrefix.WORKFLOW)
CheckpointId = prefixed_id(_IdPrefix.CHECKPOINT)


class WorkflowKind(StrEnum):
    """Which direction a workflow drives the plan."""

    PROVISION = "provision"
    """Executes ``plan.steps`` forward; compensates in reverse on failure."""
    TEARDOWN = "teardown"
    """Executes ``plan.teardown.steps`` (themselves the compensations); stops on failure."""


class WorkflowStatus(StrEnum):
    """The state of a whole workflow."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    COMPENSATING = "compensating"
    """A forward step failed; the engine is undoing the committed ones in reverse."""
    COMPENSATED = "compensated"
    """Rolled back fully: every created resource was removed (zero residuals)."""
    STOPPED = "stopped"
    """Stopped in a safe state with explicit operator actions; some resources remain."""

    @property
    def terminal(self) -> bool:
        return self in {
            WorkflowStatus.SUCCEEDED,
            WorkflowStatus.COMPENSATED,
            WorkflowStatus.STOPPED,
        }


class StepStatus(StrEnum):
    """The state of one plan step within a workflow."""

    PENDING = "pending"
    RUNNING = "running"
    """Persisted before the side effect; a step found like this on resume is re-run."""
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    COMPENSATED = "compensated"
    """A succeeded create step whose resource was later removed during rollback."""
    COMPENSATION_FAILED = "compensation_failed"
    """Rollback of this step's resource did not finish; its resources are residual."""

    @property
    def done(self) -> bool:
        """True once the forward pass need not run this step again."""
        return self in {StepStatus.SUCCEEDED, StepStatus.COMPENSATED}

    @property
    def failed(self) -> bool:
        return self in {StepStatus.FAILED, StepStatus.TIMED_OUT}


class OperatorAction(DomainModel):
    """A plain-language action a human must take when the engine cannot reach a clean
    state by itself (plan §9 "surface a clear operator action")."""

    step_id: EntityId
    operation: Name
    code: Name
    detail: Text
    resource_ids: tuple[Text, ...] = ()


class StepRecord(DomainModel):
    """Durable state of one plan step.

    ``created`` / ``released`` are the provider resource IDs this step's receipt reported;
    they are kept truthfully even for a failed (partial-create) step so compensation and
    reconciliation know what was left behind. The ``request`` fields (operation, family,
    target, idempotency key, retry budget) are copied from the compiled step so the engine
    can re-issue the exact same call on resume without the plan in hand.
    """

    workflow_id: WorkflowId  # type: ignore[valid-type]
    step_id: EntityId
    stage: Name
    family: AdapterFamily
    operation: Name
    effect: Effect
    target: Text | None = None
    compensation: Name | None = None
    idempotency_key: IdempotencyKey
    retry_max_attempts: PositiveInt = 1
    retry_backoff_seconds: NonNegativeInt = 0
    status: StepStatus = StepStatus.PENDING
    attempts: NonNegativeInt = 0
    receipt_id: EntityId | None = None
    created: tuple[Text, ...] = ()
    released: tuple[Text, ...] = ()
    error_code: Name | None = None
    operator_action: Text | None = None
    started_at: UtcDatetime | None = None
    updated_at: UtcDatetime | None = None

    @property
    def residual(self) -> tuple[str, ...]:
        """Resource IDs this step created that it has not (yet) released."""
        gone = set(self.released)
        return tuple(r for r in self.created if r not in gone)


class WorkflowRecord(DomainModel):
    """Durable state of one plan execution."""

    id: WorkflowId  # type: ignore[valid-type]
    kind: WorkflowKind
    plan_id: EntityId
    tenant: Name
    site: Name
    actor: Name
    reservation_id: ReservationId
    correlation_id: CorrelationId
    plan_hash: ContentHash
    """Content hash of the plan this workflow executes; the idempotency identity of a
    re-submit (a re-submit carrying a different plan for the same reservation conflicts)."""
    range_id: RangeId | None = None
    idempotency_key: IdempotencyKey | None = None
    status: WorkflowStatus = WorkflowStatus.RUNNING
    failed_step_id: EntityId | None = None
    operator_actions: tuple[OperatorAction, ...] = ()
    residual_resource_ids: tuple[Text, ...] = ()
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @property
    def compensate_on_failure(self) -> bool:
        return self.kind is WorkflowKind.PROVISION


class Checkpoint(DomainModel):
    """A recorded reset point for a range (plan §4.3 step 6 / §10.1 step 6).

    The range's compute workloads are snapshotted under ``snapshot`` during bootstrap; a
    reset reverts every listed workload to it. The snapshot name matches the compiler's
    bootstrap ``compute.workload.snapshot`` step (``"ready"``)."""

    id: CheckpointId  # type: ignore[valid-type]
    snapshot: Name
    workloads: tuple[Text, ...]
    created_at: UtcDatetime


class RangeRecord(DomainModel):
    """Durable identity and bindings of one range (its lifecycle history is stored as a
    sequence of :class:`~cyberrange.domain.TransitionRecord` s alongside it)."""

    id: RangeId
    tenant: Name
    site: Name
    plan_id: EntityId
    reservation_id: ReservationId
    correlation_id: CorrelationId
    provision_workflow_id: WorkflowId | None = None  # type: ignore[valid-type]
    teardown_workflow_id: WorkflowId | None = None  # type: ignore[valid-type]
    checkpoint: Checkpoint | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class OperationKind(StrEnum):
    """The day-two operations on a live range (decision D14)."""

    SUSPEND = "suspend"
    RESUME = "resume"
    EXTEND = "extend"
    RESET = "reset"
    REDEPLOY = "redeploy"

    @property
    def uses_adapter_steps(self) -> bool:
        """Extension is a reservation change; every other operation calls adapters."""
        return self is not OperationKind.EXTEND


class OperationStep(DomainModel):
    """One adapter call of an operation, fixed when the operation is created.

    The operation record carries the exact request of every step (the same shape a compiled
    plan step has), so a resumed operation re-issues the identical call with the identical
    idempotency key without needing the live provider or the caller."""

    step_id: EntityId
    stage: Name
    family: AdapterFamily
    request: AdapterRequest
    effect: Effect
    compensation: Name | None = None
    retry_max_attempts: PositiveInt = 1
    retry_backoff_seconds: NonNegativeInt = 0


class OperationRecord(DomainModel):
    """Durable state of one lifecycle operation (an instance of the provision workflow's
    failure model: steps, retries, compensation, operator actions).

    ``(range_id, idempotency_key)`` is unique: a repeated request with the same key returns
    this record and never repeats a side effect (safety invariant 4). ``request_hash``
    fingerprints what was asked, so the same key with different parameters conflicts.
    Per-step state lives in :class:`StepRecord` rows keyed by this record's ``id``.
    """

    id: WorkflowId  # type: ignore[valid-type]
    kind: OperationKind
    range_id: RangeId
    reservation_id: ReservationId
    correlation_id: CorrelationId
    tenant: Name
    site: Name
    actor: Name
    idempotency_key: IdempotencyKey
    request_hash: ContentHash
    parameters: FrozenMap[Name, Text] = Field(default_factory=dict)
    steps: tuple[OperationStep, ...] = ()
    status: WorkflowStatus = WorkflowStatus.RUNNING
    extended: bool = False
    """Extension only: set once the reservation service has applied this extension, so a
    resumed operation never infers it from the window and never extends twice."""
    failed_step_id: EntityId | None = None
    operator_actions: tuple[OperatorAction, ...] = ()
    residual_resource_ids: tuple[Text, ...] = ()
    error_code: Name | None = None
    error_message: Text | None = None
    error_details: FrozenMap[Name, Text] = Field(default_factory=dict)
    created_at: UtcDatetime
    updated_at: UtcDatetime
