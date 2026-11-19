"""Fixtures for the workflow tests: a :class:`~world.World` over both an in-memory and a
sqlite workflow store (parametrized), plus a helper to open sqlite stores at known paths
for the kill-and-resume test."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cyberrange.inventory import InMemoryInventoryStore, SqliteInventoryStore
from cyberrange.workflow import InMemoryWorkflowStore, SqliteWorkflowStore

from .world import World, build_world


class Backend:
    """Builds stores of one kind (memory or sqlite) and closes sqlite ones at teardown."""

    def __init__(self, kind: str, tmp_path: Path) -> None:
        self.kind = kind
        self._tmp = tmp_path
        self._n = 0
        self._last_wf: Any = None
        self._last_wf_path: Path | None = None
        self._opened: list[Any] = []

    def workflow_store(self, name: str | None = None) -> Any:
        if self.kind == "memory":
            self._last_wf = InMemoryWorkflowStore()
            return self._last_wf
        if name is None:
            self._n += 1
            name = f"wf-{self._n}"
        self._last_wf_path = self._tmp / f"{name}.db"
        store = SqliteWorkflowStore(self._last_wf_path)
        self._opened.append(store)
        self._last_wf = store
        return store

    def reopen_workflow_store(self) -> Any:
        """A fresh store object over the most recent workflow DB (memory: the same object)."""
        if self.kind == "memory":
            return self._last_wf
        store = SqliteWorkflowStore(self._last_wf_path)
        self._opened.append(store)
        return store

    def inventory_store(self) -> Any:
        if self.kind == "memory":
            return InMemoryInventoryStore()
        self._n += 1
        store = SqliteInventoryStore(self._tmp / f"inv-{self._n}.db")
        self._opened.append(store)
        return store

    def world(self, **kwargs: Any) -> World:
        return build_world(self.workflow_store(), self.inventory_store(), **kwargs)

    def close(self) -> None:
        for store in self._opened:
            store.close()


@pytest.fixture(params=["memory", "sqlite"])
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Backend]:
    be = Backend(request.param, tmp_path)
    yield be
    be.close()


@pytest.fixture
def world(backend: Backend) -> World:
    return backend.world()
