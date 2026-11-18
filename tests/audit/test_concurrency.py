"""Concurrent appends produce a gap-free, valid chain (acceptance 6).

Threads exercise both stores; multiple processes writing one sqlite file exercise the
cross-process locking (BEGIN IMMEDIATE plus a busy timeout).
"""

from __future__ import annotations

import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from tests.audit.conftest import Harness, make_event

from cyberrange.audit import SqliteAuditStore
from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent, FixedClock, SequentialIdFactory

_SRC = str(Path(__file__).resolve().parents[2] / "src")


def test_concurrent_thread_appends_form_a_gap_free_chain(
    store: AuditStore, clock: FixedClock, ids: SequentialIdFactory
) -> None:
    threads_count, per_thread = 8, 25
    barrier = threading.Barrier(threads_count)
    lock = threading.Lock()

    def worker(worker_id: int) -> None:
        barrier.wait()
        for i in range(per_thread):
            # The clock and id factory are shared mutable state; guard event construction
            # (the store itself is independently thread-safe).
            with lock:
                event = make_event(
                    clock, ids, actor=f"w{worker_id}", subject_id=f"s-{worker_id}-{i}"
                )
            store.append(event)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(threads_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total = threads_count * per_thread
    records = store.records()
    assert store.count() == total
    assert [r.sequence for r in records] == list(range(1, total + 1))
    assert store.verify_chain().ok


_WORKER = """
import os, sys
sys.path.insert(0, os.environ["AUDIT_SRC"])
from cyberrange.domain import AuditEvent, AuditOutcome, FixedClock, SequentialIdFactory
from cyberrange.audit import SqliteAuditStore

path, worker_id, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
store = SqliteAuditStore(path)
clock, ids = FixedClock(), SequentialIdFactory()
for i in range(count):
    clock.advance(1)
    store.append(AuditEvent.new(
        clock=clock, ids=ids, actor="p" + worker_id, action="reservation.create",
        subject_type="reservation", subject_id=f"p-{worker_id}-{i}", tenant="acme",
        correlation_id="cor_000001", outcome=AuditOutcome.SUCCESS, details={},
    ))
store.close()
"""


def test_concurrent_process_appends_form_a_gap_free_chain(tmp_path: Path) -> None:
    import os

    path = tmp_path / "mp_audit.db"
    # Create the schema first so every process opens an existing, initialised file.
    SqliteAuditStore(path).close()

    procs = 4
    per_proc = 20
    full_env = {**os.environ, "AUDIT_SRC": _SRC, "PYTHONPATH": _SRC}
    running = [
        subprocess.Popen(
            [sys.executable, "-c", _WORKER, str(path), str(w), str(per_proc)],
            env=full_env,
        )
        for w in range(procs)
    ]
    for p in running:
        assert p.wait(timeout=60) == 0, "worker process failed"

    store = SqliteAuditStore(path)
    try:
        total = procs * per_proc
        assert store.count() == total
        assert [r.sequence for r in store.records()] == list(range(1, total + 1))
        result = store.verify_chain()
        assert result.ok
        assert result.checked == total
    finally:
        store.close()


def test_threads_never_duplicate_a_sequence(
    store_harness: Harness, events: Callable[..., AuditEvent]
) -> None:
    seen: list[int] = []
    seen_lock = threading.Lock()

    def worker() -> None:
        for _ in range(15):
            rec = store_harness.store.append(events(advance=0))
            with seen_lock:
                seen.append(rec.sequence)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(seen) == list(range(1, len(seen) + 1))
    assert len(set(seen)) == len(seen)  # no duplicates
