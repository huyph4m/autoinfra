"""AC2: capacity and exclusive locks are never oversubscribed under concurrent attempts.

Threads race against sqlite in two configurations: one shared store (one connection,
serialised by its lock) and one store per thread on the same file (separate connections,
serialised only by sqlite's ``BEGIN IMMEDIATE``). The in-memory store is raced too.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import ConflictError, CyberRangeError, FixedClock, SequentialIdFactory
from cyberrange.inventory import (
    InMemoryInventoryStore,
    InventoryStore,
    ReservationState,
    SqliteInventoryStore,
)

from .conftest import Env, build_env, request, window

THREADS = 12


def _race(envs: list[Env], make_request: Callable[[int], Any]) -> tuple[list[Any], list[Any]]:
    barrier = threading.Barrier(len(envs))
    successes: list[Any] = []
    failures: list[Any] = []
    guard = threading.Lock()

    def attempt(i: int) -> None:
        barrier.wait()
        try:
            result = envs[i].reservations.reserve(make_request(i), actor=f"user{i}")
        except CyberRangeError as exc:
            with guard:
                failures.append(exc)
        else:
            with guard:
                successes.append(result)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(len(envs))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads)
    return successes, failures


def _envs(mode: str, tmp_path: Path) -> tuple[list[Env], list[SqliteInventoryStore]]:
    clock = FixedClock()
    ids = SequentialIdFactory()  # shared: IDs stay unique across connections
    opened: list[SqliteInventoryStore] = []
    if mode == "memory":
        store: InventoryStore = InMemoryInventoryStore()
        return [build_env(store, clock=clock, ids=ids) for _ in range(THREADS)], opened
    if mode == "sqlite-shared":
        shared = SqliteInventoryStore(tmp_path / "inv.db")
        opened.append(shared)
        return [build_env(shared, clock=clock, ids=ids) for _ in range(THREADS)], opened
    envs = []
    for _ in range(THREADS):
        s = SqliteInventoryStore(tmp_path / "inv.db")
        opened.append(s)
        envs.append(build_env(s, clock=clock, ids=ids))
    return envs, opened


MODES = ["memory", "sqlite-shared", "sqlite-per-thread"]


@pytest.mark.parametrize("mode", MODES)
def test_capacity_never_oversubscribed(mode: str, tmp_path: Path) -> None:
    envs, opened = _envs(mode, tmp_path)
    try:
        # site-a has 16 vCPU; each request asks for 3 in overlapping windows -> at most 5
        successes, failures = _race(
            envs,
            lambda i: request(
                tenant="tenant-a" if i % 2 else "tenant-b",
                window=window(i % 3, 5 + i % 3),
                compute={"vcpu": 3},
            ),
        )
        assert len(successes) == 5
        assert len(failures) == THREADS - 5
        assert all(isinstance(f, ConflictError) and f.code == "capacity_exceeded" for f in failures)
        held = envs[0].reservations.list(state=ReservationState.HELD)
        assert len(held) == 5
        assert sum(r.compute.vcpu for r in held) <= 16
        assert envs[0].reservations.availability("site-a", window(3, 4)).free_capacity.vcpu == 1
    finally:
        for s in opened:
            s.close()


@pytest.mark.parametrize("mode", MODES)
def test_exclusive_lock_has_exactly_one_winner(mode: str, tmp_path: Path) -> None:
    envs, opened = _envs(mode, tmp_path)
    try:
        successes, failures = _race(
            envs,
            lambda i: request(
                window=window(i % 4, 4 + i % 4),
                resources=[{"kind": "physical_dut", "resource_id": "dut-1"}],
                allocations=[
                    {"kind": "subnet", "purpose": "lan", "plane": "lab_data", "prefix_length": 24}
                ],
            ),
        )
        assert len(successes) == 1
        winner = successes[0].record.id
        assert all(f.code == "lock_conflict" and f.details["holder"] == winner for f in failures)
        # losers left no allocation behind
        assert [a.reservation_id for a in envs[0].allocations.list()] == [winner]
    finally:
        for s in opened:
            s.close()


@pytest.mark.parametrize("mode", MODES)
def test_concurrent_identical_idempotent_requests_create_one(mode: str, tmp_path: Path) -> None:
    envs, opened = _envs(mode, tmp_path)
    try:
        req = request(
            compute={"vcpu": 2},
            idempotency_key="same-op",
            allocations=[{"kind": "vlan", "purpose": "seg"}],
        )
        successes, failures = _race(envs, lambda i: req)
        assert failures == []
        assert len({s.record.id for s in successes}) == 1
        assert sum(1 for s in successes if s.created) == 1
        assert len(envs[0].reservations.list()) == 1
        assert len(envs[0].allocations.list()) == 1
    finally:
        for s in opened:
            s.close()


@pytest.mark.parametrize("mode", MODES)
def test_concurrent_subnet_allocations_never_overlap(mode: str, tmp_path: Path) -> None:
    envs, opened = _envs(mode, tmp_path)
    try:
        base = envs[0].reservations.reserve(request(), actor="a").record.id
        barrier = threading.Barrier(THREADS)
        results: list[Any] = []
        guard = threading.Lock()

        def attempt(i: int) -> None:
            barrier.wait()
            try:
                got = envs[i].allocations.allocate(
                    base,
                    [
                        {
                            "kind": "subnet",
                            "purpose": f"p{i}",
                            "plane": "lab_data",
                            "prefix_length": 26,
                        }
                    ],
                    actor="a",
                )
            except CyberRangeError as exc:
                got = exc
            with guard:
                results.append(got)

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        live = envs[0].allocations.list()
        assert len(live) == THREADS  # 16 /26 fit in the /22 pool
        assert len({a.value for a in live}) == THREADS
    finally:
        for s in opened:
            s.close()
