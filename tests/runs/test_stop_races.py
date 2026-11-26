"""An emergency stop that lands between any two driver steps leaves nothing started after it
(review round 1, finding 1), and the driver treats it as a normal early exit."""

from __future__ import annotations

import threading

import pytest

from cyberrange.adapters import AdapterRequest
from cyberrange.domain import RunPhase, RunState
from cyberrange.runs import EndCondition
from cyberrange.stimulus import engine_status

from .conftest import OPERATOR, World

BUNDLE = "tcs_runBundleIpsEdr"
GUARDED = {
    "stimulus.engine.attach",
    "stimulus.profile.configure",
    "stimulus.run.start",
    "stimulus.run.resume",
}
CALLS = 9  # three engines: attach, configure and start each


class Tracker:
    """Wraps every adapter's ``execute``; fires ``on_call(index)`` after each guarded call."""

    def __init__(self, world: World, monkeypatch: pytest.MonkeyPatch, on_call) -> None:
        self.world = world
        self.count = 0
        self.stopped = False
        self.after_stop: list[str] = []
        self.on_call = on_call
        for adapter in world.site.adapters:
            original = adapter.execute

            def execute(context, request: AdapterRequest, _original=original):
                if self.stopped and request.operation in GUARDED:
                    self.after_stop.append(request.operation)
                receipt = _original(context, request)
                if request.operation in GUARDED:
                    index = self.count
                    self.count += 1
                    self.on_call(self, index)
                return receipt

            monkeypatch.setattr(adapter, "execute", execute)

    def running(self) -> list[str]:
        return [
            r.name
            for a in self.world.site.adapters
            for r in a.provider_inventory("res_000001")
            if engine_status(r.attributes) in ("running", "paused")
        ]


def _assert_clean_stop(world: World, tracker: Tracker, record, running_after_stop) -> None:
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.STOPPED
    assert running_after_stop == []  # nothing running when the stop returned
    assert tracker.after_stop == []  # nothing started, attached or configured afterwards
    assert not [f for f in record.failures if f.step == "controller"]
    assert record.result.package_verified
    assert [r for a in world.site.adapters for r in a.provider_inventory("res_000001")] == []


@pytest.mark.parametrize("stop_after", range(CALLS))
def test_stop_between_any_two_adapter_calls_same_thread(
    world: World, monkeypatch: pytest.MonkeyPatch, stop_after: int
) -> None:
    seen: dict = {}

    def on_call(tracker: Tracker, index: int) -> None:
        if index == stop_after and not tracker.stopped:
            world.controller.emergency_stop(
                next(iter(world.store.list())).id, principal=OPERATOR, reason="race"
            )
            tracker.stopped = True
            seen["running"] = tracker.running()

    tracker = Tracker(world, monkeypatch, on_call)
    record = world.run(BUNDLE)  # must return normally, never raise
    _assert_clean_stop(world, tracker, record, seen["running"])
    assert record.stop.reason == "race"


@pytest.mark.parametrize("stop_after", range(CALLS))
def test_stop_from_another_thread_between_adapter_calls(
    world: World, monkeypatch: pytest.MonkeyPatch, stop_after: int
) -> None:
    threads: list[threading.Thread] = []
    results: dict = {}

    def stopper() -> None:
        run_id = next(iter(world.store.list())).id
        world.controller.emergency_stop(run_id, principal=OPERATOR, reason="race")
        results["running"] = tracker.running()
        tracker.stopped = True

    def on_call(tracker: Tracker, index: int) -> None:
        if index == stop_after:
            thread = threading.Thread(target=stopper)
            thread.start()
            threads.append(thread)

    tracker = Tracker(world, monkeypatch, on_call)
    record = world.run(BUNDLE)
    for thread in threads:
        thread.join(timeout=20)
    assert threads and not threads[0].is_alive()
    # `tracker.stopped` flips when the stop returns: nothing guarded ran after that point
    assert tracker.after_stop == []
    assert results["running"] == []
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.STOPPED
    assert not [f for f in record.failures if f.step == "controller"]
    assert world.controller.get(record.id).result.package_verified
    assert [r for a in world.site.adapters for r in a.provider_inventory("res_000001")] == []


@pytest.mark.parametrize("phase", [RunPhase.BASELINE, RunPhase.STIMULUS, RunPhase.RECOVERY])
def test_stop_at_the_first_tick_of_each_phase(world: World, phase: RunPhase) -> None:
    done: list = []

    def hook(run_id, current, elapsed):
        if current is phase and not done:
            world.controller.emergency_stop(run_id, principal=OPERATOR, reason="phase stop")
            done.append(
                [
                    r.name
                    for a in world.site.adapters
                    for r in a.provider_inventory("res_000001")
                    if engine_status(r.attributes) in ("running", "paused")
                ]
            )

    world.on_tick(hook)
    record = world.run(BUNDLE)
    assert done == [[]]
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.STOPPED
    assert not [f for f in record.failures if f.step == "controller"]


def test_stop_during_the_dry_health_check(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    fired: list = []
    original = world.probe.target_health

    def target_health(scope):
        if not fired:
            fired.append(
                world.controller.emergency_stop(
                    scope.run_id, principal=OPERATOR, reason="during health check"
                )
            )
        return original(scope)

    monkeypatch.setattr(world.probe, "target_health", target_health)
    record = world.run(BUNDLE)  # returns normally: no InvalidTransitionError on READY
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.STOPPED
    assert not [f for f in record.failures if f.step == "controller"]
    assert world.receipts(record, "stimulus.run.start") == []  # nothing started after the stop
    assert [r for a in world.site.adapters for r in a.provider_inventory("res_000001")] == []
