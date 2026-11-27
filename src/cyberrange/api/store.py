"""API-owned state: idempotency records, compiled/resolved plans and background jobs.

The domain services own the domain facts; this store holds only what the HTTP layer needs
to remember between requests:

* **Idempotency records** - ``Idempotency-Key`` handling for mutating routes. A record is
  scoped by ``(tenant, principal, scope, key)`` and carries the request fingerprint and, once
  the first execution succeeded, the response to replay. ``begin`` is atomic, so two
  concurrent requests with one key execute once; a failed execution abandons its record so a
  retry runs again.
* **Plans** - the execution plan a reservation was compiled into (the compiler returns it only
  once) and the stimulus plans the resolver produced (so ``POST /runs`` names a plan the
  server resolved, never one the client supplied).
* **Jobs** - the status resource of a long-running operation (see :mod:`.jobs`).

``InMemoryApiStore`` and ``SqliteApiStore`` implement the same protocol.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import ConflictError, InvariantViolationError
from cyberrange.testcases import StimulusPlan


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"

    @property
    def active(self) -> bool:
        return self in (JobStatus.QUEUED, JobStatus.RUNNING)


class JobRecord(BaseModel):
    """The status resource of one background operation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    tenant: str
    requested_by: str
    kind: str
    subject_type: str
    subject_id: str
    reservation_id: str | None
    view_action: str
    """The policy action a caller needs to read this job (checked against the reservation)."""
    status: JobStatus
    created_at: datetime
    updated_at: datetime
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class IdempotencyRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    completed: bool
    status_code: int = 0
    body: Any = None


class IdempotencyState(StrEnum):
    NEW = "new"
    REPLAY = "replay"
    CONFLICT = "conflict"
    IN_PROGRESS = "in_progress"


@runtime_checkable
class ApiStore(Protocol):
    def begin_idempotent(
        self, tenant: str, principal: str, scope: str, key: str, fingerprint: str
    ) -> tuple[IdempotencyState, IdempotencyRecord | None]: ...

    def complete_idempotent(
        self,
        tenant: str,
        principal: str,
        scope: str,
        key: str,
        status_code: int,
        body: Any,
    ) -> None: ...

    def abandon_idempotent(self, tenant: str, principal: str, scope: str, key: str) -> None: ...

    def put_execution_plan(self, plan: ExecutionPlan) -> None: ...
    def get_execution_plan(self, reservation_id: str) -> ExecutionPlan | None: ...

    def put_stimulus_plan(self, plan: StimulusPlan, *, reservation_id: str) -> None: ...
    def get_stimulus_plan(self, plan_id: str) -> tuple[StimulusPlan, str] | None: ...

    def put_job(self, job: JobRecord) -> None: ...
    def update_job(self, job: JobRecord) -> None: ...
    def get_job(self, job_id: str) -> JobRecord | None: ...
    def find_active_job(self, tenant: str, kind: str, subject_id: str) -> JobRecord | None: ...
    def active_jobs(self) -> tuple[JobRecord, ...]: ...

    def close(self) -> None: ...


def _same_key(*parts: str) -> tuple[str, ...]:
    return parts


class InMemoryApiStore:
    """Process-local implementation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._idem: dict[tuple[str, ...], IdempotencyRecord] = {}
        self._plans: dict[str, ExecutionPlan] = {}
        self._stim: dict[str, tuple[StimulusPlan, str]] = {}
        self._jobs: dict[str, JobRecord] = {}

    def begin_idempotent(
        self, tenant: str, principal: str, scope: str, key: str, fingerprint: str
    ) -> tuple[IdempotencyState, IdempotencyRecord | None]:
        ident = _same_key(tenant, principal, scope, key)
        with self._lock:
            found = self._idem.get(ident)
            if found is None:
                self._idem[ident] = IdempotencyRecord(fingerprint=fingerprint, completed=False)
                return IdempotencyState.NEW, None
            if found.fingerprint != fingerprint:
                return IdempotencyState.CONFLICT, None
            if not found.completed:
                return IdempotencyState.IN_PROGRESS, None
            return IdempotencyState.REPLAY, found

    def complete_idempotent(
        self, tenant: str, principal: str, scope: str, key: str, status_code: int, body: Any
    ) -> None:
        ident = _same_key(tenant, principal, scope, key)
        with self._lock:
            found = self._idem.get(ident)
            if found is None or found.completed:
                raise InvariantViolationError(
                    "no open idempotency record to complete", code="idempotency_state"
                )
            self._idem[ident] = IdempotencyRecord(
                fingerprint=found.fingerprint, completed=True, status_code=status_code, body=body
            )

    def abandon_idempotent(self, tenant: str, principal: str, scope: str, key: str) -> None:
        ident = _same_key(tenant, principal, scope, key)
        with self._lock:
            found = self._idem.get(ident)
            if found is not None and not found.completed:
                del self._idem[ident]

    def put_execution_plan(self, plan: ExecutionPlan) -> None:
        with self._lock:
            self._plans.setdefault(plan.reservation_id, plan)

    def get_execution_plan(self, reservation_id: str) -> ExecutionPlan | None:
        with self._lock:
            return self._plans.get(reservation_id)

    def put_stimulus_plan(self, plan: StimulusPlan, *, reservation_id: str) -> None:
        with self._lock:
            self._stim.setdefault(plan.id, (plan, reservation_id))

    def get_stimulus_plan(self, plan_id: str) -> tuple[StimulusPlan, str] | None:
        with self._lock:
            return self._stim.get(plan_id)

    def put_job(self, job: JobRecord) -> None:
        with self._lock:
            if job.id in self._jobs:
                raise ConflictError(f"job {job.id} exists", code="job_exists")
            self._jobs[job.id] = job

    def update_job(self, job: JobRecord) -> None:
        with self._lock:
            if job.id not in self._jobs:
                raise InvariantViolationError("unknown job", code="job_missing")
            self._jobs[job.id] = job

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def find_active_job(self, tenant: str, kind: str, subject_id: str) -> JobRecord | None:
        with self._lock:
            return next(
                (
                    j
                    for j in self._jobs.values()
                    if j.tenant == tenant
                    and j.kind == kind
                    and j.subject_id == subject_id
                    and j.status.active
                ),
                None,
            )

    def active_jobs(self) -> tuple[JobRecord, ...]:
        with self._lock:
            return tuple(j for j in self._jobs.values() if j.status.active)

    def close(self) -> None:
        return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    tenant TEXT NOT NULL, principal TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL,
    fingerprint TEXT NOT NULL, completed INTEGER NOT NULL,
    status_code INTEGER NOT NULL, body TEXT,
    PRIMARY KEY (tenant, principal, scope, key)
);
CREATE TABLE IF NOT EXISTS execution_plans (
    reservation_id TEXT PRIMARY KEY, document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stimulus_plans (
    plan_id TEXT PRIMARY KEY, reservation_id TEXT NOT NULL, document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY, tenant TEXT NOT NULL, kind TEXT NOT NULL, subject_id TEXT NOT NULL,
    active INTEGER NOT NULL, document TEXT NOT NULL
);
"""


class SqliteApiStore:
    """sqlite implementation (one connection, serialised by a lock)."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _one(self, sql: str, params: Iterable[Any] = ()) -> tuple[Any, ...] | None:
        with self._lock:
            return self._db.execute(sql, tuple(params)).fetchone()

    def begin_idempotent(
        self, tenant: str, principal: str, scope: str, key: str, fingerprint: str
    ) -> tuple[IdempotencyState, IdempotencyRecord | None]:
        with self._lock:
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO idempotency VALUES (?, ?, ?, ?, ?, 0, 0, NULL)",
                (tenant, principal, scope, key, fingerprint),
            )
            if cursor.rowcount == 1:
                return IdempotencyState.NEW, None
            row = self._one(
                "SELECT fingerprint, completed, status_code, body FROM idempotency "
                "WHERE tenant=? AND principal=? AND scope=? AND key=?",
                (tenant, principal, scope, key),
            )
        if row is None:  # pragma: no cover - the insert was ignored, so the row exists
            raise InvariantViolationError("idempotency row vanished", code="idempotency_state")
        if row[0] != fingerprint:
            return IdempotencyState.CONFLICT, None
        if not row[1]:
            return IdempotencyState.IN_PROGRESS, None
        return IdempotencyState.REPLAY, IdempotencyRecord(
            fingerprint=row[0], completed=True, status_code=row[2], body=json.loads(row[3])
        )

    def complete_idempotent(
        self, tenant: str, principal: str, scope: str, key: str, status_code: int, body: Any
    ) -> None:
        with self._lock:
            cursor = self._db.execute(
                "UPDATE idempotency SET completed=1, status_code=?, body=? "
                "WHERE tenant=? AND principal=? AND scope=? AND key=? AND completed=0",
                (status_code, json.dumps(body, sort_keys=True), tenant, principal, scope, key),
            )
            if cursor.rowcount != 1:
                raise InvariantViolationError(
                    "no open idempotency record to complete", code="idempotency_state"
                )

    def abandon_idempotent(self, tenant: str, principal: str, scope: str, key: str) -> None:
        with self._lock:
            self._db.execute(
                "DELETE FROM idempotency "
                "WHERE tenant=? AND principal=? AND scope=? AND key=? AND completed=0",
                (tenant, principal, scope, key),
            )

    def put_execution_plan(self, plan: ExecutionPlan) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO execution_plans VALUES (?, ?)",
                (plan.reservation_id, plan.to_json()),
            )

    def get_execution_plan(self, reservation_id: str) -> ExecutionPlan | None:
        row = self._one(
            "SELECT document FROM execution_plans WHERE reservation_id=?", (reservation_id,)
        )
        return None if row is None else ExecutionPlan.from_json(row[0])

    def put_stimulus_plan(self, plan: StimulusPlan, *, reservation_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO stimulus_plans VALUES (?, ?, ?)",
                (plan.id, reservation_id, plan.to_json()),
            )

    def get_stimulus_plan(self, plan_id: str) -> tuple[StimulusPlan, str] | None:
        row = self._one(
            "SELECT document, reservation_id FROM stimulus_plans WHERE plan_id=?", (plan_id,)
        )
        return None if row is None else (StimulusPlan.from_json(row[0]), row[1])

    def put_job(self, job: JobRecord) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        job.id,
                        job.tenant,
                        job.kind,
                        job.subject_id,
                        int(job.status.active),
                        job.model_dump_json(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(f"job {job.id} exists", code="job_exists") from None

    def update_job(self, job: JobRecord) -> None:
        with self._lock:
            cursor = self._db.execute(
                "UPDATE jobs SET active=?, document=? WHERE id=?",
                (int(job.status.active), job.model_dump_json(), job.id),
            )
            if cursor.rowcount != 1:
                raise InvariantViolationError("unknown job", code="job_missing")

    def get_job(self, job_id: str) -> JobRecord | None:
        row = self._one("SELECT document FROM jobs WHERE id=?", (job_id,))
        return None if row is None else JobRecord.model_validate_json(row[0])

    def find_active_job(self, tenant: str, kind: str, subject_id: str) -> JobRecord | None:
        row = self._one(
            "SELECT document FROM jobs WHERE tenant=? AND kind=? AND subject_id=? AND active=1",
            (tenant, kind, subject_id),
        )
        return None if row is None else JobRecord.model_validate_json(row[0])

    def active_jobs(self) -> tuple[JobRecord, ...]:
        with self._lock:
            rows = self._db.execute("SELECT document FROM jobs WHERE active=1 ORDER BY id")
            return tuple(JobRecord.model_validate_json(r[0]) for r in rows.fetchall())
