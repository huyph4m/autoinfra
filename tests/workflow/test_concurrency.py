"""Concurrency: two simultaneous provision submissions for one reservation must yield
exactly one workflow and one resource set (safety invariant 4; review finding 1)."""

from __future__ import annotations

import threading
from pathlib import Path

from cyberrange.inventory import InMemoryInventoryStore
from cyberrange.workflow import (
    SqliteWorkflowStore,
    WorkflowEngine,
    WorkflowKind,
)

from .conftest import Backend
from .topologies import approved, inline_topology
from .world import World, build_world


def _race_two_creates(world: World, engine_a: WorkflowEngine, engine_b: WorkflowEngine, plan):
    results: dict[str, str] = {}
    barrier = threading.Barrier(2)

    def go(name: str, engine: WorkflowEngine) -> None:
        barrier.wait()
        results[name] = engine.create_provision(plan, actor="operator").id

    threads = [
        threading.Thread(target=go, args=("a", engine_a)),
        threading.Thread(target=go, args=("b", engine_b)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_create_yields_one_workflow(backend: Backend) -> None:
    world = backend.world()
    plan = world.compile(approved(inline_topology())).plan

    # Two engines: in-memory share the one store object (two threads, one process); sqlite
    # use separate connections to the same file (like two processes).
    if backend.kind == "memory":
        engine_b = WorkflowEngine(
            store=world.wf_store,
            registry=world.registry,
            clock=world.clock,
            ids=world.ids,
            audit=world.audit,
        )
    else:
        engine_b = WorkflowEngine(
            store=backend.reopen_workflow_store(),
            registry=world.registry,
            clock=world.clock,
            ids=world.ids,
            audit=world.audit,
        )

    results = _race_two_creates(world, world.engine, engine_b, plan)

    # Both callers get the same workflow id.
    assert results["a"] == results["b"]
    # Exactly one provision workflow exists for the reservation.
    provision_workflows = [
        w
        for w in backend.reopen_workflow_store().list_workflows()
        if w.kind is WorkflowKind.PROVISION and w.reservation_id == plan.reservation_id
    ]
    assert len(provision_workflows) == 1

    # Running it produces exactly one resource set, no duplicate keys.
    world.engine.run(results["a"])
    owned = world.provider().inventory(plan.reservation_id)
    keys = [r.idempotency_key for r in owned if r.idempotency_key is not None]
    assert keys and len(keys) == len(set(keys))


def test_concurrent_create_across_two_sqlite_connections(tmp_path: Path) -> None:
    """Two engines on separate connections to one sqlite file dedup to one workflow."""
    path = tmp_path / "wf.db"
    store0 = SqliteWorkflowStore(path)
    world = build_world(store0, InMemoryInventoryStore())
    plan = world.compile(approved(inline_topology())).plan

    store_a = SqliteWorkflowStore(path)
    store_b = SqliteWorkflowStore(path)
    common = {
        "registry": world.registry,
        "clock": world.clock,
        "ids": world.ids,
        "audit": world.audit,
    }
    engine_a = WorkflowEngine(store=store_a, **common)
    engine_b = WorkflowEngine(store=store_b, **common)

    results = _race_two_creates(world, engine_a, engine_b, plan)
    assert results["a"] == results["b"]

    truth = SqliteWorkflowStore(path)
    provision = [
        w
        for w in truth.list_workflows()
        if w.kind is WorkflowKind.PROVISION and w.reservation_id == plan.reservation_id
    ]
    assert len(provision) == 1

    engine_a.run(results["a"])
    owned = world.provider().inventory(plan.reservation_id)
    keys = [r.idempotency_key for r in owned if r.idempotency_key is not None]
    assert keys and len(keys) == len(set(keys))
    for store in (store0, store_a, store_b, truth):
        store.close()
