"""Receipt stores: where an adapter remembers the receipts of completed calls.

The store is what makes a repeated call with the same idempotency key return the same
receipt. Only *succeeded* receipts are stored: a failed or timed-out call may be retried
with the same key, and the adapter then finds its own partial work in provider inventory
(every resource is tagged with the creating call's idempotency key) and completes it.

Two implementations share the :class:`ReceiptStore` protocol: in-memory and sqlite (so a
restarted adapter worker keeps answering repeats from the receipts it already issued).
"""

from __future__ import annotations

import sqlite3
import threading
from typing import Protocol, runtime_checkable

from cyberrange.adapters.model import ExecutionReceipt
from cyberrange.domain import ConflictError


@runtime_checkable
class ReceiptStore(Protocol):
    """Succeeded receipts by ``(adapter, reservation_id, idempotency_key)``."""

    def get(self, adapter: str, reservation_id: str, key: str) -> ExecutionReceipt | None: ...

    def put(self, receipt: ExecutionReceipt) -> None:
        """Store a receipt. A different receipt under the same key raises ``ConflictError``;
        storing the identical receipt again is a no-op."""
        ...

    def receipts(
        self, *, adapter: str | None = None, reservation_id: str | None = None
    ) -> tuple[ExecutionReceipt, ...]:
        """Stored receipts in insertion order, optionally filtered."""
        ...


def _conflict(receipt: ExecutionReceipt) -> ConflictError:
    return ConflictError(
        "a different receipt is already stored for this idempotency key",
        code="receipt_conflict",
        details={
            "adapter": receipt.adapter,
            "reservation_id": receipt.reservation_id,
            "idempotency_key": receipt.idempotency_key,
        },
    )


class InMemoryReceiptStore:
    def __init__(self) -> None:
        self._items: dict[tuple[str, str, str], ExecutionReceipt] = {}
        self._lock = threading.Lock()

    def get(self, adapter: str, reservation_id: str, key: str) -> ExecutionReceipt | None:
        with self._lock:
            return self._items.get((adapter, reservation_id, key))

    def put(self, receipt: ExecutionReceipt) -> None:
        slot = (receipt.adapter, receipt.reservation_id, receipt.idempotency_key)
        with self._lock:
            existing = self._items.get(slot)
            if existing is not None:
                if existing != receipt:
                    raise _conflict(receipt)
                return
            self._items[slot] = receipt

    def receipts(
        self, *, adapter: str | None = None, reservation_id: str | None = None
    ) -> tuple[ExecutionReceipt, ...]:
        with self._lock:
            return tuple(
                r
                for (a, res, _), r in self._items.items()
                if (adapter is None or a == adapter)
                and (reservation_id is None or res == reservation_id)
            )


class SqliteReceiptStore:
    """Durable receipts in a sqlite database (a path, or ``":memory:"``)."""

    def __init__(self, path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS adapter_receipts ("
                " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                " adapter TEXT NOT NULL,"
                " reservation_id TEXT NOT NULL,"
                " idempotency_key TEXT NOT NULL,"
                " body TEXT NOT NULL,"
                " UNIQUE (adapter, reservation_id, idempotency_key))"
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get(self, adapter: str, reservation_id: str, key: str) -> ExecutionReceipt | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM adapter_receipts"
                " WHERE adapter = ? AND reservation_id = ? AND idempotency_key = ?",
                (adapter, reservation_id, key),
            ).fetchone()
        return None if row is None else ExecutionReceipt.from_json(row[0])

    def put(self, receipt: ExecutionReceipt) -> None:
        existing = self.get(receipt.adapter, receipt.reservation_id, receipt.idempotency_key)
        if existing is not None:
            if existing != receipt:
                raise _conflict(receipt)
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO adapter_receipts (adapter, reservation_id, idempotency_key, body)"
                " VALUES (?, ?, ?, ?)",
                (
                    receipt.adapter,
                    receipt.reservation_id,
                    receipt.idempotency_key,
                    receipt.to_json(),
                ),
            )

    def receipts(
        self, *, adapter: str | None = None, reservation_id: str | None = None
    ) -> tuple[ExecutionReceipt, ...]:
        query = "SELECT body FROM adapter_receipts WHERE 1 = 1"
        args: list[str] = []
        if adapter is not None:
            query += " AND adapter = ?"
            args.append(adapter)
        if reservation_id is not None:
            query += " AND reservation_id = ?"
            args.append(reservation_id)
        with self._lock:
            rows = self._conn.execute(query + " ORDER BY seq", args).fetchall()
        return tuple(ExecutionReceipt.from_json(body) for (body,) in rows)
