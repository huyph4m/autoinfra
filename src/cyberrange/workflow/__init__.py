"""Durable workflow engine and range lifecycle (task T13; plan §4.3 steps 5-6, §9, §10.1).

Public surface (import from ``cyberrange.workflow``):

* **Engine** - :class:`WorkflowEngine` executes a compiled
  :class:`~cyberrange.compiler.ExecutionPlan` as a durable DAG of adapter calls, with
  idempotency keys, per-step timeouts, bounded retries and reverse-order compensation.
  ``create_provision`` / ``create_teardown`` create a :class:`WorkflowRecord`; ``run`` /
  ``tick`` drive it to a terminal :class:`WorkflowStatus`. A rebuilt engine resumes from
  the store without repeating a side effect.
* **Lifecycle** - :class:`RangeLifecycleService` drives a range through
  :class:`~cyberrange.domain.RangeState`: ``provision`` -> Active (with a reset
  checkpoint) or Invalid, ``reset``, ``expire_due`` (schedules
  ``ReservationService.expire_due``), ``teardown`` -> Archived, and ``reconcile``. It
  returns :class:`ProvisionResult` / :class:`TeardownResult`. An :class:`AccessRevoker`
  hook models access revocation before addresses are released.
* **Readiness** - :class:`ReadinessGate` -> :class:`ReadinessResult` (plan §10.1 step 6).
* **Reconciliation** - :class:`Reconciler` -> :class:`ReconciliationReport` (plan §12).
* **Stores** - :class:`WorkflowStore` protocol with :class:`InMemoryWorkflowStore` and
  :class:`SqliteWorkflowStore`.
* **Records** - :class:`WorkflowRecord`, :class:`StepRecord`, :class:`RangeRecord`,
  :class:`Checkpoint`, :class:`OperatorAction`, and the :class:`WorkflowKind` /
  :class:`WorkflowStatus` / :class:`StepStatus` enums.
"""

from cyberrange.workflow.engine import DEFAULT_CONTEXT_TTL, WorkflowEngine
from cyberrange.workflow.errors import (
    WorkflowError,
    WorkflowNotFoundError,
    WorkflowStateError,
)
from cyberrange.workflow.lifecycle import (
    RESET_SNAPSHOT,
    AccessRevoker,
    ProvisionResult,
    RangeLifecycleService,
    TeardownResult,
)
from cyberrange.workflow.model import (
    Checkpoint,
    OperationKind,
    OperationRecord,
    OperationStep,
    OperatorAction,
    RangeRecord,
    StepRecord,
    StepStatus,
    WorkflowKind,
    WorkflowRecord,
    WorkflowStatus,
)
from cyberrange.workflow.operations import (
    LifecycleOperations,
    OperationError,
    OperationResult,
)
from cyberrange.workflow.readiness import (
    ReadinessCheck,
    ReadinessChecker,
    ReadinessGate,
    ReadinessResult,
)
from cyberrange.workflow.reconcile import (
    ReconcileFinding,
    Reconciler,
    ReconciliationReport,
)
from cyberrange.workflow.store import (
    InMemoryWorkflowStore,
    SqliteWorkflowStore,
    WorkflowStore,
)

__all__ = [
    "DEFAULT_CONTEXT_TTL",
    "RESET_SNAPSHOT",
    "AccessRevoker",
    "Checkpoint",
    "InMemoryWorkflowStore",
    "LifecycleOperations",
    "OperationError",
    "OperationKind",
    "OperationRecord",
    "OperationResult",
    "OperationStep",
    "OperatorAction",
    "ProvisionResult",
    "RangeLifecycleService",
    "RangeRecord",
    "ReadinessCheck",
    "ReadinessChecker",
    "ReadinessGate",
    "ReadinessResult",
    "ReconcileFinding",
    "Reconciler",
    "ReconciliationReport",
    "SqliteWorkflowStore",
    "StepRecord",
    "StepStatus",
    "TeardownResult",
    "WorkflowEngine",
    "WorkflowError",
    "WorkflowKind",
    "WorkflowNotFoundError",
    "WorkflowRecord",
    "WorkflowStateError",
    "WorkflowStatus",
    "WorkflowStore",
]
