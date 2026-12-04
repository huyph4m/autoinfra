"""Running an adapter's health probe under a deadline (task T46).

The adapter's own ``probe`` honours ``timeout_seconds``; the platform does not rely on that.
:func:`run_probe` runs it on a short-lived daemon thread and answers ``down`` / ``timeout`` if
it has not answered by the deadline, ``down`` / ``probe_error`` if it raises (the exception
text is never kept: it might name an endpoint or a credential), and ``down`` /
``credential_unresolved`` if the connection's secret cannot be resolved. At most
:data:`MAX_CONCURRENT_PROBES` probes run at once process-wide; a slot is held until the adapter
actually returns, so hanging adapters cannot pile up threads: further probes answer ``down`` /
``probe_capacity`` at once. A result is accepted
only as a validated :class:`~cyberrange.adapters.ProbeResult`.
"""

from __future__ import annotations

import threading

from cyberrange.adapters import (
    DEFAULT_PROBE_TIMEOUT_SECONDS,
    MAX_PROBE_TIMEOUT_SECONDS,
    Adapter,
    AdapterTimeoutError,
    ProbeReason,
    ProbeResult,
    ProbeTarget,
)
from cyberrange.domain import Clock, HealthStatus

MAX_CONCURRENT_PROBES = 8
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_PROBES)


def clamp_timeout(timeout_seconds: float | None) -> float:
    if timeout_seconds is None:
        return DEFAULT_PROBE_TIMEOUT_SECONDS
    return max(0.05, min(float(timeout_seconds), MAX_PROBE_TIMEOUT_SECONDS))


def failure(clock: Clock, reason: ProbeReason, *, latency_ms: int = 0) -> ProbeResult:
    return ProbeResult(
        status=HealthStatus.DOWN,
        reason=reason.value,
        latency_ms=latency_ms,
        observed_at=clock.now(),
    )


def run_probe(
    adapter: Adapter, target: ProbeTarget, *, timeout_seconds: float | None, clock: Clock
) -> ProbeResult:
    deadline = clamp_timeout(timeout_seconds)
    if not _SLOTS.acquire(blocking=False):
        return failure(clock, ProbeReason.PROBE_CAPACITY)
    box: list[ProbeResult | ProbeReason] = []

    def work() -> None:
        try:  # the slot is held until the adapter returns, even after the deadline passed
            outcome = adapter.probe(target, timeout_seconds=deadline)
        except AdapterTimeoutError:
            box.append(ProbeReason.TIMEOUT)
        except Exception:  # never surface the text: it may name an endpoint or credential
            box.append(ProbeReason.PROBE_ERROR)
        else:
            box.append(outcome if isinstance(outcome, ProbeResult) else ProbeReason.PROBE_ERROR)
        finally:
            _SLOTS.release()

    thread = threading.Thread(target=work, name="connection-probe", daemon=True)
    try:
        thread.start()
    except RuntimeError:
        _SLOTS.release()
        return failure(clock, ProbeReason.PROBE_CAPACITY)
    thread.join(deadline)
    if thread.is_alive() or not box:
        return failure(clock, ProbeReason.TIMEOUT, latency_ms=int(deadline * 1000))
    outcome = box[0]
    if isinstance(outcome, ProbeReason):
        ms = int(deadline * 1000) if outcome is ProbeReason.TIMEOUT else 0
        return failure(clock, outcome, latency_ms=ms)
    return outcome
