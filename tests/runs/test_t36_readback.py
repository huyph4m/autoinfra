"""T36 item 2: the mid-run read-back costs a bounded amount per sample (every artifact stored
since the previous sample, plus a fixed rotating window of older ones) yet still reaches every
stored artifact, and still catches a corrupted old artifact within the window bound."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from cyberrange.runs.controller import READBACK_WINDOW, readback_batch

from .conftest import World

CASE = "tcs_ipsBaselineHttp"


class CountingStore:
    def __init__(self, corrupt: set[str] | None = None) -> None:
        self.verified: list[str] = []
        self.corrupt = corrupt or set()

    def ping(self) -> None:
        return None

    def verify(self, tenant: str, artifact_id: str) -> None:
        self.verified.append(artifact_id)
        if artifact_id in self.corrupt:
            raise OSError("corrupt")


def _controller(world: World, store: CountingStore) -> Any:
    world.controller._artifacts = store  # test-only seam
    world.controller._note_store_failure = lambda run_id, work, name, exc: (  # type: ignore[method-assign]
        work.store_failures.setdefault(name, "x")
    )
    return world.controller


def _work(ids: list[str]) -> Any:
    return SimpleNamespace(store_failures={}, artifact_ids=ids, readback_seen=0, readback_cursor=0)


def test_a_sample_costs_the_new_artifacts_plus_a_fixed_window_however_many_exist(
    world: World,
) -> None:
    record = world.run(CASE)
    store = CountingStore()
    controller = _controller(world, store)
    work = _work([f"a{i:04d}" for i in range(500)])
    controller._check_store(record.id, work)  # first sample: everything is new
    assert len(store.verified) == 500
    for _ in range(5):
        store.verified.clear()
        controller._check_store(record.id, work)  # nothing new: only the window
        assert len(store.verified) == READBACK_WINDOW
    store.verified.clear()
    work.artifact_ids.extend(["new1", "new2"])
    controller._check_store(record.id, work)
    assert len(store.verified) == 2 + READBACK_WINDOW and {"new1", "new2"} <= set(store.verified)


@pytest.mark.parametrize("total", [1, 3, READBACK_WINDOW, READBACK_WINDOW + 1, 37])
def test_across_enough_samples_every_stored_artifact_is_verified_at_least_once(
    world: World, total: int
) -> None:
    record = world.run(CASE)
    store = CountingStore()
    controller = _controller(world, store)
    ids = [f"a{i:03d}" for i in range(total)]
    work = _work([])
    for artifact_id in ids:  # artifacts trickle in, a few per sample
        work.artifact_ids.append(artifact_id)
        controller._check_store(record.id, work)
    store.verified.clear()
    seen: set[str] = set()
    bound = math.ceil(total / READBACK_WINDOW)
    for sample in range(bound):
        controller._check_store(record.id, work)
        seen.update(store.verified)
        assert len(store.verified) <= READBACK_WINDOW, f"sample {sample} was not bounded"
        store.verified.clear()
    assert seen == set(ids)


@pytest.mark.parametrize("position", [0, 10, 36])
def test_a_corrupted_older_artifact_is_caught_within_the_window_bound(
    world: World, position: int
) -> None:
    record = world.run(CASE)
    ids = [f"a{i:03d}" for i in range(37)]
    store = CountingStore()
    controller = _controller(world, store)
    work = _work(list(ids))
    controller._check_store(record.id, work)  # all stored and verified clean
    assert not work.store_failures
    store.corrupt.add(ids[position])  # the older artifact rots afterwards
    bound = math.ceil(len(ids) / READBACK_WINDOW)
    for _ in range(bound):
        controller._check_store(record.id, work)
        if work.store_failures:
            break
    assert "store_check" in work.store_failures


def test_a_failed_check_does_not_advance_past_unchecked_artifacts(world: World) -> None:
    record = world.run(CASE)
    store = CountingStore(corrupt={"a001"})
    controller = _controller(world, store)
    work = _work(["a000", "a001", "a002"])
    controller._check_store(record.id, work)
    assert work.store_failures and work.readback_seen == 0


def test_batch_is_new_artifacts_then_round_robin_older_and_wraps() -> None:
    ids = [str(i) for i in range(10)]
    batch, cursor = readback_batch(ids, 10, 8, window=4)
    assert batch == ["8", "9", "0", "1"] and cursor == 2
    batch, cursor = readback_batch([*ids, "x"], 10, 2, window=4)
    assert batch == ["x", "2", "3", "4", "5"] and cursor == 6
    assert readback_batch(["a", "b"], 0, 0, window=4) == (["a", "b"], 0)
    assert readback_batch(["a", "b"], 2, 0, window=4)[0] == ["a", "b"]
