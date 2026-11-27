"""Fixtures for the POC tests: a world over an in-memory and a sqlite POC store."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from ._world import PocWorld, SqlitePocStore, build_poc_world


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[PocWorld]:
    if request.param == "memory":
        yield build_poc_world(tmp_path)
        return
    store = SqlitePocStore(tmp_path / "poc.db")
    try:
        yield build_poc_world(tmp_path, store)
    finally:
        store.close()
