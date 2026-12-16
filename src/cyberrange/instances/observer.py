"""Turning workflow progress into instance events (task T53, acceptance 5).

The status stream has to deliver *each* change, including the ones that happen between two
reads, so it cannot be built by diffing snapshots. :class:`ObservedWorkflowStore` wraps the
workflow store the engine and the lifecycle write to and tells an :class:`EventRecorder` about
every step update and every range transition, after the inner store has committed it. The
recorder maps the workflow or range to its instance (through the reservation) and appends:

* ``step`` - one per step status change (node, step, operation, status);
* ``node`` - when the aggregate state of a node changes (pending, running, succeeded, failed);
* ``state`` - every range transition (from, to).

Observation is best-effort *telemetry*: a failure to record an event is logged and counted but
never allowed to fail or roll back the workflow step that caused it (provisioning must not
depend on the event log). The inner store's own errors always propagate.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import TransitionRecord
from cyberrange.instances.models import EventKind, NodeState
from cyberrange.instances.store import InstanceStore
from cyberrange.workflow import (
    OperationRecord,
    RangeRecord,
    StepRecord,
    StepStatus,
    WorkflowKind,
    WorkflowRecord,
    WorkflowStore,
)

LOG = logging.getLogger("cyberrange.instances.observer")

_FAILED = frozenset(
    {
        StepStatus.FAILED,
        StepStatus.TIMED_OUT,
        StepStatus.COMPENSATED,
        StepStatus.COMPENSATION_FAILED,
    }
)


def node_of(target: str | None, nodes: Iterable[str]) -> str | None:
    """The node a step's target belongs to: the node itself or one of its ports
    (``node:port``). Links, segments and readiness checks belong to no node."""
    if target is None:
        return None
    head = target.split(":", 1)[0]
    return head if head in set(nodes) else None


def node_state(steps: Iterable[StepRecord]) -> NodeState:
    """Aggregate the steps of one node: any failure fails it; all succeeded succeeds it;
    anything started but unfinished is running; nothing started is pending."""
    seen = list(steps)
    if not seen:
        return NodeState.PENDING
    if any(s.status in _FAILED for s in seen):
        return NodeState.FAILED
    if all(s.status is StepStatus.SUCCEEDED for s in seen):
        return NodeState.SUCCEEDED
    if any(s.status is not StepStatus.PENDING for s in seen):
        return NodeState.RUNNING
    return NodeState.PENDING


class EventRecorder:
    """Appends events for the instance that owns a workflow's reservation."""

    def __init__(self, store: InstanceStore, clock: Any) -> None:
        self._store = store
        self._clock = clock
        self.failures = 0

    def step_changed(
        self,
        inner: WorkflowStore,
        step: StepRecord,
        before: tuple[StepRecord, ...],
        after: tuple[StepRecord, ...],
    ) -> None:
        owner = _owner(inner, step.workflow_id)
        if owner is None:
            return
        reservation_id, range_id = owner
        instance = self._store.find_by_reservation(reservation_id)
        if instance is None:
            return
        node = node_of(step.target, instance.nodes)
        data: dict[str, Any] = {
            "workflow_id": step.workflow_id,
            "step_id": step.step_id,
            "stage": step.stage,
            "operation": step.operation,
            "status": step.status.value,
        }
        if step.target is not None:
            data["target"] = step.target
        if node is not None:
            data["node"] = node
        if step.error_code:
            data["error_code"] = step.error_code
        self._store.append_event(
            instance.id, at=self._clock.now(), kind=EventKind.STEP, name="step", data=data
        )
        if node is None:
            return
        old = node_state(s for s in before if node_of(s.target, instance.nodes) == node)
        new = node_state(s for s in after if node_of(s.target, instance.nodes) == node)
        if old is not new:
            self._store.append_event(
                instance.id,
                at=self._clock.now(),
                kind=EventKind.NODE,
                name="node_changed",
                data={
                    "node": node,
                    "from": old.value,
                    "to": new.value,
                    "workflow_id": step.workflow_id,
                    "range_id": range_id or "",
                },
            )

    def range_created(self, record: RangeRecord) -> None:
        instance = self._store.find_by_reservation(record.reservation_id)
        if instance is None:
            return
        if instance.range_id != record.id or instance.range_state is None:
            self._store.update(
                instance.evolve(
                    range_id=record.id,
                    range_state=instance.range_state or "draft",
                    updated_at=self._clock.now(),
                )
            )

    def transitioned(self, inner: WorkflowStore, record: TransitionRecord) -> None:
        if record.lifecycle != "range":
            return
        range_record = inner.get_range(record.subject_id)
        if range_record is None:
            return
        instance = self._store.find_by_reservation(range_record.reservation_id)
        if instance is None:
            return
        if instance.range_id != record.subject_id or instance.range_state != record.to_state:
            self._store.update(
                instance.evolve(
                    range_id=record.subject_id,
                    range_state=record.to_state,
                    updated_at=self._clock.now(),
                )
            )
        self._store.append_event(
            instance.id,
            at=self._clock.now(),
            kind=EventKind.STATE,
            name="state_changed",
            data={
                "range_id": record.subject_id,
                "from": record.from_state,
                "to": record.to_state,
                "reason": record.reason,
            },
        )


def _owner(inner: WorkflowStore, workflow_id: str) -> tuple[str, str | None] | None:
    workflow = inner.get_workflow(workflow_id)
    if workflow is not None:
        return workflow.reservation_id, workflow.range_id
    operation = inner.get_operation(workflow_id)
    if operation is not None:
        return operation.reservation_id, operation.range_id
    return None


class ObservedWorkflowStore:
    """A :class:`WorkflowStore` that reports step updates and transitions to a recorder.

    Every protocol method is forwarded explicitly (not through ``__getattr__``) so the wrapper
    is a real ``WorkflowStore``. Until :meth:`observe` gives it a recorder it is transparent."""

    def __init__(self, inner: WorkflowStore) -> None:
        self._inner = inner
        self._recorder: EventRecorder | None = None

    @property
    def inner(self) -> WorkflowStore:
        return self._inner

    def observe(self, recorder: EventRecorder | None) -> None:
        self._recorder = recorder

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if close is not None:
            close()

    # -- observed writes ---------------------------------------------------------------

    def update_step(self, step: StepRecord) -> None:
        recorder = self._recorder
        before: tuple[StepRecord, ...] = ()
        if recorder is not None:
            try:
                before = self._inner.steps(step.workflow_id)
            except Exception:  # telemetry only; the write below still happens
                LOG.exception("instance observer could not read steps")
                recorder.failures += 1
                recorder = None
        old = next((s for s in before if s.step_id == step.step_id), None)
        self._inner.update_step(step)
        if recorder is None or (old is not None and old.status is step.status):
            return
        try:
            after = tuple(step if s.step_id == step.step_id else s for s in before)
            recorder.step_changed(self._inner, step, before, after)
        except Exception:
            LOG.exception("instance observer failed to record a step event")
            recorder.failures += 1

    def append_transition(self, record: TransitionRecord) -> None:
        self._inner.append_transition(record)
        recorder = self._recorder
        if recorder is None:
            return
        try:
            recorder.transitioned(self._inner, record)
        except Exception:
            LOG.exception("instance observer failed to record a transition event")
            recorder.failures += 1

    # -- plain forwarding --------------------------------------------------------------

    def create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> None:
        self._inner.create_workflow(workflow, plan, steps)

    def get_or_create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> tuple[WorkflowRecord, bool]:
        return self._inner.get_or_create_workflow(workflow, plan, steps)

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        return self._inner.get_workflow(workflow_id)

    def find_workflow(self, *, reservation_id: str, kind: WorkflowKind) -> WorkflowRecord | None:
        return self._inner.find_workflow(reservation_id=reservation_id, kind=kind)

    def update_workflow(self, workflow: WorkflowRecord) -> None:
        self._inner.update_workflow(workflow)

    def load_plan(self, workflow_id: str) -> ExecutionPlan:
        return self._inner.load_plan(workflow_id)

    def get_step(self, workflow_id: str, step_id: str) -> StepRecord | None:
        return self._inner.get_step(workflow_id, step_id)

    def steps(self, workflow_id: str) -> tuple[StepRecord, ...]:
        return self._inner.steps(workflow_id)

    def list_workflows(self) -> tuple[WorkflowRecord, ...]:
        return self._inner.list_workflows()

    def get_or_create_operation(
        self, operation: OperationRecord, steps: tuple[StepRecord, ...]
    ) -> tuple[OperationRecord, bool]:
        return self._inner.get_or_create_operation(operation, steps)

    def get_operation(self, operation_id: str) -> OperationRecord | None:
        return self._inner.get_operation(operation_id)

    def find_operation(self, *, range_id: str, idempotency_key: str) -> OperationRecord | None:
        return self._inner.find_operation(range_id=range_id, idempotency_key=idempotency_key)

    def update_operation(self, operation: OperationRecord) -> None:
        self._inner.update_operation(operation)

    def list_operations(self, *, range_id: str | None = None) -> tuple[OperationRecord, ...]:
        return self._inner.list_operations(range_id=range_id)

    def create_range(self, record: RangeRecord) -> None:
        self._inner.create_range(record)
        recorder = self._recorder
        if recorder is None:
            return
        try:
            recorder.range_created(record)
        except Exception:
            LOG.exception("instance observer failed to record range creation")
            recorder.failures += 1

    def get_range(self, range_id: str) -> RangeRecord | None:
        return self._inner.get_range(range_id)

    def update_range(self, record: RangeRecord) -> None:
        self._inner.update_range(record)

    def list_ranges(self) -> tuple[RangeRecord, ...]:
        return self._inner.list_ranges()

    def transitions(self, subject_id: str) -> tuple[TransitionRecord, ...]:
        return self._inner.transitions(subject_id)
