"""``ExpirySweeper.serve`` survives a failing tick and stops when told."""

from __future__ import annotations

from typing import Any

from cyberrange.instances import ExpirySweeper


class Flaky:
    def __init__(self) -> None:
        self.calls = 0

    def sweep(self) -> Any:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("store down")
        return None


def test_serve_survives_an_exception_in_a_tick() -> None:
    service = Flaky()
    sweeper = ExpirySweeper(service)  # type: ignore[arg-type]
    seen: list[Exception] = []
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    sweeper.serve(
        stopped=lambda: len(sleeps) >= 3, sleep=sleep, period_seconds=7, on_error=seen.append
    )
    assert service.calls == 3  # the first failed, the loop went on
    assert [type(e).__name__ for e in seen] == ["RuntimeError"]
    assert sweeper.last_error == "RuntimeError" and sleeps == [7, 7, 7]


def test_serve_reads_live_period_provider_on_each_pass() -> None:
    service = Flaky()
    service.calls = 1  # skip initial failure
    sweeper = ExpirySweeper(service)  # type: ignore[arg-type]
    periods = iter([10.0, 25.0, 45.0])
    sleeps: list[float] = []
    sweeper.serve(
        stopped=lambda: len(sleeps) >= 3,
        sleep=sleeps.append,
        period_seconds=lambda: next(periods),
    )
    assert sleeps == [10.0, 25.0, 45.0]
