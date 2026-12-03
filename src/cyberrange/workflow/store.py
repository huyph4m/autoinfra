"""Durable storage for the workflow engine and range lifecycle (task T13).

One :class:`WorkflowStore` protocol, two implementations: :class:`InMemoryWorkflowStore`
for tests and development and :class:`SqliteWorkflowStore` for durability (plan §3 "durable
job state"). The two are parametrized in the tests so every behaviour is proven on both,
and "kill and resume" is exercised by discarding a :class:`SqliteWorkflowStore` object and
re-opening the same file.

The store holds four things, all keyed so that nothing collides across plans or ranges:

* **workflows** by ``workflow_id``; a secondary index on ``(reservation_id, kind)`` lets
  the engine find an existing workflow for an idempotent re-submit (safety invariant 4);
* **steps** by ``(workflow_id, step_id)`` - compiled step IDs are only plan-unique;
* **plans**: the frozen :class:`~cyberrange.compiler.ExecutionPlan` a workflow executes,
  so a resumed engine reloads it from disk rather than needing it passed back in;
* **ranges** and their append-only lifecycle **transitions**, so a range's state machine
  can be rebuilt with :meth:`~cyberrange.domain.StateMachine.restore`.

Writes never update in place destructively: a workflow/step/range row is replaced wholesale
with an evolved record, and transitions are append-only. sqlite uses ``isolation_level=None``
with explicit ``BEGIN IMMEDIATE`` so a multi-row update is atomic.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import ConflictError, InvariantViolationError, TransitionRecord
from cyberrange.workflow.model import (
    OperationRecord,
    RangeRecord,
    StepRecord,
    WorkflowKind,
    WorkflowRecord,
)


@runtime_checkable
class WorkflowStore(Protocol):
    """Everything the engine and the lifecycle service persist."""

    def create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> None:
        """Insert a new workflow, its plan and all its steps atomically. A duplicate ID is
        a ``ConflictError`` (``workflow_exists``); a second workflow for the same
        ``(reservation_id, kind)`` is a ``ConflictError`` (``workflow_reservation_exists``)."""
        ...

    def get_or_create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> tuple[WorkflowRecord, bool]:
        """Atomically insert ``workflow`` if no workflow exists for its
        ``(reservation_id, kind)``, else return the existing one. The second element is
        ``True`` iff this call inserted the workflow. Two concurrent callers racing the same
        reservation therefore see exactly one workflow (safety invariant 4)."""
        ...

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None: ...

    def find_workflow(self, *, reservation_id: str, kind: WorkflowKind) -> WorkflowRecord | None:
        """The workflow of ``kind`` for ``reservation_id`` (for idempotent re-submits)."""
        ...

    def update_workflow(self, workflow: WorkflowRecord) -> None:
        """Replace an existing workflow row; a missing row is an ``InvariantViolationError``."""
        ...

    def load_plan(self, workflow_id: str) -> ExecutionPlan: ...

    def get_step(self, workflow_id: str, step_id: str) -> StepRecord | None: ...

    def steps(self, workflow_id: str) -> tuple[StepRecord, ...]:
        """Every step of a workflow, in insertion (topological) order."""
        ...

    def update_step(self, step: StepRecord) -> None: ...

    def list_workflows(self) -> tuple[WorkflowRecord, ...]: ...

    # -- lifecycle operations (suspend, resume, extend, reset, redeploy; task T42) -----

    def get_or_create_operation(
        self, operation: OperationRecord, steps: tuple[StepRecord, ...]
    ) -> tuple[OperationRecord, bool]:
        """Atomically insert ``operation`` and its steps unless an operation with the same
        ``(range_id, idempotency_key)`` exists, in which case that one is returned. The
        second element is ``True`` iff this call inserted it. The steps are stored beside
        workflow steps and are read with :meth:`steps` / :meth:`get_step` / updated with
        :meth:`update_step`, keyed by the operation's ID."""
        ...

    def get_operation(self, operation_id: str) -> OperationRecord | None: ...

    def find_operation(self, *, range_id: str, idempotency_key: str) -> OperationRecord | None: ...

    def update_operation(self, operation: OperationRecord) -> None:
        """Replace an operation row; a missing row is an ``InvariantViolationError``."""
        ...

    def list_operations(self, *, range_id: str | None = None) -> tuple[OperationRecord, ...]:
        """Operations (of one range, or all), in creation order."""
        ...

    # -- range lifecycle --------------------------------------------------------------

    def create_range(self, record: RangeRecord) -> None: ...

    def get_range(self, range_id: str) -> RangeRecord | None: ...

    def update_range(self, record: RangeRecord) -> None: ...

    def list_ranges(self) -> tuple[RangeRecord, ...]: ...

    def append_transition(self, record: TransitionRecord) -> None: ...

    def transitions(self, subject_id: str) -> tuple[TransitionRecord, ...]:
        """The append-only lifecycle history of a range, in sequence order."""
        ...


class InMemoryWorkflowStore:
    """Non-durable store backed by dicts (thread-safe)."""

    def __init__(self) -> None:
        self._workflows: dict[str, WorkflowRecord] = {}
        self._plans: dict[str, ExecutionPlan] = {}
        self._steps: dict[tuple[str, str], StepRecord] = {}
        self._step_order: dict[str, list[str]] = {}
        self._ranges: dict[str, RangeRecord] = {}
        self._transitions: dict[str, list[TransitionRecord]] = {}
        self._operations: dict[str, OperationRecord] = {}
        self._lock = threading.RLock()

    def create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> None:
        with self._lock:
            if workflow.id in self._workflows:
                raise _exists(workflow.id)
            if self._find(workflow.reservation_id, workflow.kind) is not None:
                raise _reservation_exists(workflow.reservation_id, workflow.kind)
            self._insert(workflow, plan, steps)

    def get_or_create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> tuple[WorkflowRecord, bool]:
        with self._lock:  # find + insert under one lock: no check-then-act race
            existing = self._find(workflow.reservation_id, workflow.kind)
            if existing is not None:
                return existing, False
            if workflow.id in self._workflows:
                raise _exists(workflow.id)
            self._insert(workflow, plan, steps)
            return workflow, True

    def _insert(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> None:
        self._workflows[workflow.id] = workflow
        self._plans[workflow.id] = plan
        self._step_order[workflow.id] = [s.step_id for s in steps]
        for step in steps:
            self._steps[(workflow.id, step.step_id)] = step

    def _find(self, reservation_id: str, kind: WorkflowKind) -> WorkflowRecord | None:
        found = [
            w
            for w in self._workflows.values()
            if w.reservation_id == reservation_id and w.kind is kind
        ]
        return min(found, key=lambda w: w.id) if found else None

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        with self._lock:
            return self._workflows.get(workflow_id)

    def find_workflow(self, *, reservation_id: str, kind: WorkflowKind) -> WorkflowRecord | None:
        with self._lock:
            return self._find(reservation_id, kind)

    def update_workflow(self, workflow: WorkflowRecord) -> None:
        with self._lock:
            if workflow.id not in self._workflows:
                raise _missing("workflow", workflow.id)
            self._workflows[workflow.id] = workflow

    def load_plan(self, workflow_id: str) -> ExecutionPlan:
        with self._lock:
            plan = self._plans.get(workflow_id)
        if plan is None:
            raise _missing("plan", workflow_id)
        return plan

    def get_step(self, workflow_id: str, step_id: str) -> StepRecord | None:
        with self._lock:
            return self._steps.get((workflow_id, step_id))

    def steps(self, workflow_id: str) -> tuple[StepRecord, ...]:
        with self._lock:
            order = self._step_order.get(workflow_id, [])
            return tuple(self._steps[(workflow_id, sid)] for sid in order)

    def update_step(self, step: StepRecord) -> None:
        with self._lock:
            if (step.workflow_id, step.step_id) not in self._steps:
                raise _missing("step", f"{step.workflow_id}/{step.step_id}")
            self._steps[(step.workflow_id, step.step_id)] = step

    def list_workflows(self) -> tuple[WorkflowRecord, ...]:
        with self._lock:
            return tuple(sorted(self._workflows.values(), key=lambda w: w.id))

    def get_or_create_operation(
        self, operation: OperationRecord, steps: tuple[StepRecord, ...]
    ) -> tuple[OperationRecord, bool]:
        with self._lock:
            existing = self._find_operation(operation.range_id, operation.idempotency_key)
            if existing is not None:
                return existing, False
            if operation.id in self._operations or operation.id in self._workflows:
                raise _exists(operation.id)
            self._operations[operation.id] = operation
            self._step_order[operation.id] = [s.step_id for s in steps]
            for step in steps:
                self._steps[(operation.id, step.step_id)] = step
            return operation, True

    def _find_operation(self, range_id: str, key: str) -> OperationRecord | None:
        for op in self._operations.values():
            if op.range_id == range_id and op.idempotency_key == key:
                return op
        return None

    def get_operation(self, operation_id: str) -> OperationRecord | None:
        with self._lock:
            return self._operations.get(operation_id)

    def find_operation(self, *, range_id: str, idempotency_key: str) -> OperationRecord | None:
        with self._lock:
            return self._find_operation(range_id, idempotency_key)

    def update_operation(self, operation: OperationRecord) -> None:
        with self._lock:
            if operation.id not in self._operations:
                raise _missing("operation", operation.id)
            self._operations[operation.id] = operation

    def list_operations(self, *, range_id: str | None = None) -> tuple[OperationRecord, ...]:
        with self._lock:
            return tuple(
                op
                for op in self._operations.values()
                if range_id is None or op.range_id == range_id
            )

    def create_range(self, record: RangeRecord) -> None:
        with self._lock:
            if record.id in self._ranges:
                raise _exists(record.id)
            self._ranges[record.id] = record
            self._transitions.setdefault(record.id, [])

    def get_range(self, range_id: str) -> RangeRecord | None:
        with self._lock:
            return self._ranges.get(range_id)

    def update_range(self, record: RangeRecord) -> None:
        with self._lock:
            if record.id not in self._ranges:
                raise _missing("range", record.id)
            self._ranges[record.id] = record

    def list_ranges(self) -> tuple[RangeRecord, ...]:
        with self._lock:
            return tuple(sorted(self._ranges.values(), key=lambda r: r.id))

    def append_transition(self, record: TransitionRecord) -> None:
        with self._lock:
            self._transitions.setdefault(record.subject_id, []).append(record)

    def transitions(self, subject_id: str) -> tuple[TransitionRecord, ...]:
        with self._lock:
            return tuple(self._transitions.get(subject_id, []))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS workflows (
    id TEXT PRIMARY KEY, reservation_id TEXT NOT NULL, kind TEXT NOT NULL,
    plan TEXT NOT NULL, body TEXT NOT NULL,
    UNIQUE (reservation_id, kind));
CREATE TABLE IF NOT EXISTS workflow_steps (
    workflow_id TEXT NOT NULL, step_id TEXT NOT NULL, seq INTEGER NOT NULL,
    body TEXT NOT NULL, PRIMARY KEY (workflow_id, step_id));
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY, seq INTEGER NOT NULL, range_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL, body TEXT NOT NULL,
    UNIQUE (range_id, idempotency_key));
CREATE TABLE IF NOT EXISTS ranges (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS range_transitions (
    subject_id TEXT NOT NULL, sequence INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (subject_id, sequence));
"""


class SqliteWorkflowStore:
    """Durable store in a sqlite database (a path, or ``":memory:"``)."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM workflows WHERE id = ?", (workflow.id,)).fetchone():
                raise _exists(workflow.id)
            if conn.execute(
                "SELECT 1 FROM workflows WHERE reservation_id = ? AND kind = ?",
                (workflow.reservation_id, workflow.kind.value),
            ).fetchone():
                raise _reservation_exists(workflow.reservation_id, workflow.kind)
            self._insert(conn, workflow, plan, steps)

    def get_or_create_workflow(
        self, workflow: WorkflowRecord, plan: ExecutionPlan, steps: tuple[StepRecord, ...]
    ) -> tuple[WorkflowRecord, bool]:
        # One BEGIN IMMEDIATE transaction holds the write lock across the SELECT and the
        # INSERT, so a concurrent caller on another connection blocks and then sees our row;
        # the UNIQUE (reservation_id, kind) constraint is the backstop.
        with self._tx() as conn:
            row = conn.execute(
                "SELECT body FROM workflows WHERE reservation_id = ? AND kind = ?"
                " ORDER BY id LIMIT 1",
                (workflow.reservation_id, workflow.kind.value),
            ).fetchone()
            if row is not None:
                return WorkflowRecord.from_json(row[0]), False
            try:
                self._insert(conn, workflow, plan, steps)
            except sqlite3.IntegrityError:
                row = conn.execute(
                    "SELECT body FROM workflows WHERE reservation_id = ? AND kind = ?"
                    " ORDER BY id LIMIT 1",
                    (workflow.reservation_id, workflow.kind.value),
                ).fetchone()
                if row is not None:
                    return WorkflowRecord.from_json(row[0]), False
                raise
            return workflow, True

    @staticmethod
    def _insert(
        conn: sqlite3.Connection,
        workflow: WorkflowRecord,
        plan: ExecutionPlan,
        steps: tuple[StepRecord, ...],
    ) -> None:
        conn.execute(
            "INSERT INTO workflows (id, reservation_id, kind, plan, body) VALUES (?, ?, ?, ?, ?)",
            (
                workflow.id,
                workflow.reservation_id,
                workflow.kind.value,
                plan.to_json(),
                workflow.to_json(),
            ),
        )
        conn.executemany(
            "INSERT INTO workflow_steps (workflow_id, step_id, seq, body) VALUES (?, ?, ?, ?)",
            [(workflow.id, s.step_id, i, s.to_json()) for i, s in enumerate(steps)],
        )

    def get_workflow(self, workflow_id: str) -> WorkflowRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
        return None if row is None else WorkflowRecord.from_json(row[0])

    def find_workflow(self, *, reservation_id: str, kind: WorkflowKind) -> WorkflowRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM workflows WHERE reservation_id = ? AND kind = ?"
                " ORDER BY id LIMIT 1",
                (reservation_id, kind.value),
            ).fetchone()
        return None if row is None else WorkflowRecord.from_json(row[0])

    def update_workflow(self, workflow: WorkflowRecord) -> None:
        with self._tx() as conn:
            changed = conn.execute(
                "UPDATE workflows SET body = ? WHERE id = ?", (workflow.to_json(), workflow.id)
            ).rowcount
        if not changed:
            raise _missing("workflow", workflow.id)

    def load_plan(self, workflow_id: str) -> ExecutionPlan:
        with self._lock:
            row = self._conn.execute(
                "SELECT plan FROM workflows WHERE id = ?", (workflow_id,)
            ).fetchone()
        if row is None:
            raise _missing("plan", workflow_id)
        return ExecutionPlan.from_json(row[0])

    def get_step(self, workflow_id: str, step_id: str) -> StepRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM workflow_steps WHERE workflow_id = ? AND step_id = ?",
                (workflow_id, step_id),
            ).fetchone()
        return None if row is None else StepRecord.from_json(row[0])

    def steps(self, workflow_id: str) -> tuple[StepRecord, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT body FROM workflow_steps WHERE workflow_id = ? ORDER BY seq",
                (workflow_id,),
            ).fetchall()
        return tuple(StepRecord.from_json(body) for (body,) in rows)

    def update_step(self, step: StepRecord) -> None:
        with self._tx() as conn:
            changed = conn.execute(
                "UPDATE workflow_steps SET body = ? WHERE workflow_id = ? AND step_id = ?",
                (step.to_json(), step.workflow_id, step.step_id),
            ).rowcount
        if not changed:
            raise _missing("step", f"{step.workflow_id}/{step.step_id}")

    def list_workflows(self) -> tuple[WorkflowRecord, ...]:
        with self._lock:
            rows = self._conn.execute("SELECT body FROM workflows ORDER BY id").fetchall()
        return tuple(WorkflowRecord.from_json(body) for (body,) in rows)

    def get_or_create_operation(
        self, operation: OperationRecord, steps: tuple[StepRecord, ...]
    ) -> tuple[OperationRecord, bool]:
        with self._tx() as conn:
            row = conn.execute(
                "SELECT body FROM operations WHERE range_id = ? AND idempotency_key = ?",
                (operation.range_id, operation.idempotency_key),
            ).fetchone()
            if row is not None:
                return OperationRecord.from_json(row[0]), False
            if conn.execute("SELECT 1 FROM operations WHERE id = ?", (operation.id,)).fetchone():
                raise _exists(operation.id)
            (seq,) = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM operations").fetchone()
            conn.execute(
                "INSERT INTO operations (id, seq, range_id, idempotency_key, body)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    operation.id,
                    seq,
                    operation.range_id,
                    operation.idempotency_key,
                    operation.to_json(),
                ),
            )
            conn.executemany(
                "INSERT INTO workflow_steps (workflow_id, step_id, seq, body) VALUES (?, ?, ?, ?)",
                [(operation.id, s.step_id, i, s.to_json()) for i, s in enumerate(steps)],
            )
            return operation, True

    def get_operation(self, operation_id: str) -> OperationRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM operations WHERE id = ?", (operation_id,)
            ).fetchone()
        return None if row is None else OperationRecord.from_json(row[0])

    def find_operation(self, *, range_id: str, idempotency_key: str) -> OperationRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM operations WHERE range_id = ? AND idempotency_key = ?",
                (range_id, idempotency_key),
            ).fetchone()
        return None if row is None else OperationRecord.from_json(row[0])

    def update_operation(self, operation: OperationRecord) -> None:
        with self._tx() as conn:
            changed = conn.execute(
                "UPDATE operations SET body = ? WHERE id = ?", (operation.to_json(), operation.id)
            ).rowcount
        if not changed:
            raise _missing("operation", operation.id)

    def list_operations(self, *, range_id: str | None = None) -> tuple[OperationRecord, ...]:
        with self._lock:
            if range_id is None:
                rows = self._conn.execute("SELECT body FROM operations ORDER BY seq").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT body FROM operations WHERE range_id = ? ORDER BY seq", (range_id,)
                ).fetchall()
        return tuple(OperationRecord.from_json(body) for (body,) in rows)

    def create_range(self, record: RangeRecord) -> None:
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM ranges WHERE id = ?", (record.id,)).fetchone():
                raise _exists(record.id)
            conn.execute(
                "INSERT INTO ranges (id, body) VALUES (?, ?)", (record.id, record.to_json())
            )

    def get_range(self, range_id: str) -> RangeRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT body FROM ranges WHERE id = ?", (range_id,)).fetchone()
        return None if row is None else RangeRecord.from_json(row[0])

    def update_range(self, record: RangeRecord) -> None:
        with self._tx() as conn:
            changed = conn.execute(
                "UPDATE ranges SET body = ? WHERE id = ?", (record.to_json(), record.id)
            ).rowcount
        if not changed:
            raise _missing("range", record.id)

    def list_ranges(self) -> tuple[RangeRecord, ...]:
        with self._lock:
            rows = self._conn.execute("SELECT body FROM ranges ORDER BY id").fetchall()
        return tuple(RangeRecord.from_json(body) for (body,) in rows)

    def append_transition(self, record: TransitionRecord) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO range_transitions (subject_id, sequence, body) VALUES (?, ?, ?)",
                (record.subject_id, record.sequence, record.to_json()),
            )

    def transitions(self, subject_id: str) -> tuple[TransitionRecord, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT body FROM range_transitions WHERE subject_id = ? ORDER BY sequence",
                (subject_id,),
            ).fetchall()
        return tuple(TransitionRecord.from_json(body) for (body,) in rows)


def _exists(entity_id: str) -> ConflictError:
    return ConflictError(
        f"a workflow-store record {entity_id!r} already exists",
        code="workflow_exists",
        details={"id": entity_id},
    )


def _reservation_exists(reservation_id: str, kind: WorkflowKind) -> ConflictError:
    return ConflictError(
        f"a {kind.value} workflow already exists for reservation {reservation_id!r}",
        code="workflow_reservation_exists",
        details={"reservation_id": reservation_id, "kind": kind.value},
    )


def _missing(kind: str, entity_id: str) -> InvariantViolationError:
    return InvariantViolationError(
        f"no {kind} {entity_id!r} to update", code="workflow_record_missing"
    )
