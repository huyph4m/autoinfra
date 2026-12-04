"""Durable storage of the compiled plan between launch and provision (task T53).

Only the :class:`~cyberrange.compiler.ExecutionPlan` is stored (topology references, steps,
adapter versions, allocated addresses): it holds no credential, only ``secret://`` references
where the plan names any. A plan is replaced by ``put`` for the same reservation (the compile
is deterministic) and read back verified: a row whose document does not parse, or whose
reservation differs from its key, is refused as corrupt rather than trusted.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from pydantic import ValidationError

from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import InvariantViolationError


class SqlitePlanStore:
    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS instance_plans ("
                "reservation_id TEXT PRIMARY KEY, document TEXT NOT NULL)"
            )

    def put(self, plan: ExecutionPlan) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO instance_plans (reservation_id, document) VALUES (?, ?)",
                (plan.reservation_id, plan.model_dump_json()),
            )

    def get(self, reservation_id: str) -> ExecutionPlan | None:
        with self._lock:
            row = self._db.execute(
                "SELECT document FROM instance_plans WHERE reservation_id = ?", (reservation_id,)
            ).fetchone()
        if row is None:
            return None
        try:
            plan = ExecutionPlan.model_validate_json(row[0])
        except ValidationError as exc:
            raise InvariantViolationError(
                "a stored plan is corrupt or was tampered with",
                code="plan_corrupt",
                details={"reservation_id": reservation_id},
            ) from exc
        if plan.reservation_id != reservation_id:
            raise InvariantViolationError(
                "a stored plan is corrupt or was tampered with",
                code="plan_corrupt",
                details={"reservation_id": reservation_id},
            )
        return plan

    def delete(self, reservation_id: str) -> None:
        with self._lock:
            self._db.execute(
                "DELETE FROM instance_plans WHERE reservation_id = ?", (reservation_id,)
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()
