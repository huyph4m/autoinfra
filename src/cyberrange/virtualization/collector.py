"""Read-only virtualization platform collector on the T50 scheduler pattern (task T75).

Driven strictly by the injected :class:`~cyberrange.domain.Clock` (never wall-clock timers or
``time.sleep`` in tests):

* Follows ``virtualization_monitor``, ``virtualization_poll_seconds``, and
  ``virtualization_poll_timeout_seconds`` live from
  :class:`~cyberrange.platform_settings.LiveSettingsProvider` without restart.
* Polls due platforms concurrently when more than one platform is due so a slow, hung, or
  failing platform never delays healthy platforms (criterion 8).
* Per-platform non-blocking locks inside :meth:`VirtualizationService.execute_poll` guarantee a
  single platform is never polled twice at once.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable

from cyberrange.virtualization.errors import (
    PlatformDisabledError,
    PollInProgressError,
    RealVCenterOptInRequiredError,
)
from cyberrange.virtualization.models import CollectorTickReport
from cyberrange.virtualization.service import VirtualizationService

MAX_CONCURRENT_PLATFORM_POLLS = 8
DEFAULT_COLLECTOR_LOOP_SLEEP_SECONDS = 5.0


class VirtualizationCollector:
    """Periodic read-only snapshot collector over :class:`VirtualizationService`."""

    def __init__(
        self,
        service: VirtualizationService,
        *,
        max_workers: int = MAX_CONCURRENT_PLATFORM_POLLS,
    ) -> None:
        self.service = service
        self._max_workers = max(1, int(max_workers))
        self.last_error: str | None = None
        """Class name of the last unexpected error :meth:`serve` survived (never its message)."""

    def tick(self, *, respect_switch: bool = True) -> CollectorTickReport:
        """Poll every due virtualization platform once.

        When ``respect_switch=True`` (the default for background collection), returns an empty
        report immediately if ``virtualization_monitor`` is switched off in Settings.
        """
        if respect_switch and not self.service.monitoring_enabled():
            return CollectorTickReport()

        due = self.service.due_platforms()
        if not due:
            return CollectorTickReport()

        if len(due) == 1:
            polled_one, failed_one, skipped_one = self._poll_one(due[0].id)
            return CollectorTickReport(
                polled=(due[0].id,) if polled_one else (),
                failed=(due[0].id,) if failed_one else (),
                skipped=(due[0].id,) if skipped_one else (),
            )

        # Multiple platforms due: fan out across daemon worker threads bounded by poll timeout so a
        # slow, failing, or hung platform never delays healthy peers (criterion 8).
        results_lock = threading.Lock()
        polled: list[str] = []
        failed: list[str] = []
        skipped: list[str] = []
        sem = threading.Semaphore(min(len(due), self._max_workers))

        def run_worker(pid: str) -> None:
            with sem:
                ok, err, skip = self._poll_one(pid)
                with results_lock:
                    if ok:
                        polled.append(pid)
                    elif err:
                        failed.append(pid)
                    elif skip:
                        skipped.append(pid)

        threads = [
            threading.Thread(
                target=run_worker,
                args=(platform.id,),
                name=f"virt-poll-{platform.id}",
                daemon=True,
            )
            for platform in due
        ]
        for t in threads:
            t.start()

        wait_budget = max(0.5, float(self.service.poll_timeout_seconds()))
        for t in threads:
            t.join(timeout=wait_budget)

        with results_lock:
            done_ids = set(polled) | set(failed) | set(skipped)
            for platform in due:
                if platform.id not in done_ids:
                    skipped.append(platform.id)
            return CollectorTickReport(
                polled=tuple(sorted(polled)),
                failed=tuple(sorted(failed)),
                skipped=tuple(sorted(skipped)),
            )

    def _poll_one(self, platform_id: str) -> tuple[bool, bool, bool]:
        """Return ``(polled_ok, failed, skipped)`` for one platform without propagating errors."""
        try:
            event = self.service.execute_poll(platform_id)
        except (PollInProgressError, PlatformDisabledError, RealVCenterOptInRequiredError):
            return (False, False, True)
        except Exception as exc:
            self.last_error = type(exc).__name__
            return (False, True, False)
        if event.succeeded:
            return (True, False, False)
        return (False, True, False)

    def next_sleep_seconds(self) -> float:
        """Compute bounded loop wait interval respecting live platform polling intervals."""
        base = float(self.service.default_poll_seconds())
        return max(0.05, min(DEFAULT_COLLECTOR_LOOP_SLEEP_SECONDS, base))

    def serve(
        self,
        *,
        stopped: Callable[[], bool],
        sleep: Callable[[float], None],
        period_seconds: float | Callable[[], float] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Run :meth:`tick` until ``stopped()`` returns ``True`` (T50 scheduler loop pattern)."""
        period_fn: Callable[[], float]
        if period_seconds is None:
            period_fn = self.next_sleep_seconds
        elif callable(period_seconds):
            period_fn = period_seconds
        else:
            fixed = float(period_seconds)
            period_fn = lambda: fixed  # noqa: E731

        while not stopped():
            try:
                self.tick(respect_switch=True)
            except Exception as exc:
                self.last_error = type(exc).__name__
                if on_error is not None:
                    with contextlib.suppress(Exception):
                        on_error(exc)
            sleep(period_fn())


class CollectorThread:
    """Runs :meth:`VirtualizationCollector.serve` on a daemon thread with clean wake/stop."""

    def __init__(
        self,
        collector: VirtualizationCollector,
        *,
        period_seconds: float | Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._collector = collector
        self._period = period_seconds
        self._cond = threading.Condition()
        self._stopped = False
        self._woken = False
        self._sleep = sleep or self._wait
        self._thread = threading.Thread(
            target=self._run,
            name="virtualization-collector",
            daemon=True,
        )

    def _is_stopped(self) -> bool:
        with self._cond:
            return self._stopped

    def _wait(self, seconds: float) -> None:
        with self._cond:
            if self._stopped:
                return
            if self._woken:
                self._woken = False
                return
            self._cond.wait(timeout=seconds)
            self._woken = False

    def _run(self) -> None:
        self._collector.serve(
            stopped=self._is_stopped,
            sleep=self._sleep,
            period_seconds=self._period,
        )

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        """Wake an in-progress wait immediately (e.g. when live polling settings change)."""
        with self._cond:
            self._woken = True
            self._cond.notify_all()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def stop(self, join_seconds: float = 10.0) -> bool:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(join_seconds)
        return not self._thread.is_alive()
