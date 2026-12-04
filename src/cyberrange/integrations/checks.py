"""Checks beyond reachability (task T50): credential validity, API version in range,
certificate expiry, licence and capacity signals.

A :class:`SignalSource` reports :class:`Signals` for a resolved connection target; a system
that does not report a signal leaves it ``None`` and that check is skipped. Sources and
platform checks run through :func:`~cyberrange.connections.run_probe` (daemon thread, deadline,
process-wide cap), so a hanging or raising source is a ``check_timeout`` / ``check_error``
result and never an exception the scheduler sees. Exception text is never kept.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol, runtime_checkable

from cyberrange.adapters import ConnectionRef, ProbeReason, ProbeResult, ProbeTarget
from cyberrange.connections import run_probe
from cyberrange.domain import Clock, HealthStatus
from cyberrange.integrations.models import (
    CheckReason,
    DetailValue,
    HealthPolicy,
    Signals,
    parse_range,
    parse_version,
    severity,
    version_in_range,
)


@runtime_checkable
class SignalSource(Protocol):
    def signals(self, target: ProbeTarget) -> Signals:
        """What the system behind ``target`` reports. May call the credential callable."""
        ...


class StaticSignalSource:
    """Test and simulation source: ``{connection_id: Signals}`` (settable)."""

    def __init__(self, values: Mapping[str, Signals] | None = None) -> None:
        self.values: dict[str, Signals] = dict(values or {})

    def signals(self, target: ProbeTarget) -> Signals:
        return self.values.get(target.ref.connection_id, Signals())


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    status: HealthStatus
    reason: str
    detail: Mapping[str, DetailValue]


_REASON_ORDER = (
    CheckReason.CREDENTIAL_INVALID,
    CheckReason.CERTIFICATE_EXPIRED,
    CheckReason.API_VERSION_OUT_OF_RANGE,
    CheckReason.API_VERSION_UNREADABLE,
    CheckReason.CERTIFICATE_EXPIRING,
    CheckReason.CAPACITY_LOW,
    CheckReason.LICENCE_LOW,
)


def evaluate(
    signals: Signals, *, connection_type: str, clock: Clock, policy: HealthPolicy
) -> tuple[CheckOutcome, ...]:
    """The failing checks for ``signals`` (empty when everything reported is fine)."""
    out: list[CheckOutcome] = []
    if signals.credential_valid is False:
        out.append(CheckOutcome("auth", HealthStatus.DOWN, CheckReason.CREDENTIAL_INVALID, {}))
    if signals.certificate_expires_at is not None:
        left = signals.certificate_expires_at - clock.now()
        days = int(left // timedelta(days=1))  # floor: 0 means less than a day left
        if left <= timedelta(0):
            out.append(
                CheckOutcome(
                    "certificate",
                    HealthStatus.DOWN,
                    CheckReason.CERTIFICATE_EXPIRED,
                    {"certificate_days_left": 0},
                )
            )
        elif left <= timedelta(days=policy.certificate_warn_days):
            out.append(
                CheckOutcome(
                    "certificate",
                    HealthStatus.DEGRADED,
                    CheckReason.CERTIFICATE_EXPIRING,
                    {"certificate_days_left": days},
                )
            )
    wanted = policy.api_versions.get(connection_type)
    if wanted is not None and signals.api_version is not None:
        low, high = parse_range(wanted)
        version = parse_version(signals.api_version)
        if version is None:
            out.append(
                CheckOutcome(
                    "api_version", HealthStatus.DEGRADED, CheckReason.API_VERSION_UNREADABLE, {}
                )
            )
        elif not version_in_range(version, low, high):
            out.append(
                CheckOutcome(
                    "api_version",
                    HealthStatus.DEGRADED,
                    CheckReason.API_VERSION_OUT_OF_RANGE,
                    {"api_version": signals.api_version},
                )
            )
    if (
        signals.capacity_free_percent is not None
        and signals.capacity_free_percent < policy.capacity_warn_below_percent
    ):
        out.append(
            CheckOutcome(
                "capacity",
                HealthStatus.DEGRADED,
                CheckReason.CAPACITY_LOW,
                {"capacity_free_percent": signals.capacity_free_percent},
            )
        )
    if signals.licence_remaining is not None and signals.licence_remaining < max(
        policy.licence_warn_below, 0
    ):
        out.append(
            CheckOutcome(
                "licence",
                HealthStatus.DEGRADED,
                CheckReason.LICENCE_LOW,
                {"licence_remaining": signals.licence_remaining},
            )
        )
    return tuple(out)


def worst(outcomes: tuple[CheckOutcome, ...]) -> CheckOutcome | None:
    """The most severe failing check; ties go to the fixed reason order (deterministic)."""
    if not outcomes:
        return None
    order = {r.value: i for i, r in enumerate(_REASON_ORDER)}
    return min(outcomes, key=lambda o: (-severity(o.status), order.get(o.reason, 99), o.name))


def merged_detail(outcomes: tuple[CheckOutcome, ...]) -> dict[str, DetailValue]:
    detail: dict[str, DetailValue] = {}
    for outcome in outcomes:
        detail.update(outcome.detail)
    if outcomes:
        detail["failing_checks"] = ",".join(sorted(o.name for o in outcomes))
    return detail


# ------------------------------------------------------- running things under a deadline


class _CallableAdapter:
    """Duck-typed stand-in for an ``Adapter`` so :func:`run_probe` can bound any callable."""

    def __init__(self, fn: Callable[[], Any], clock: Clock) -> None:
        self._fn = fn
        self._clock = clock
        self.value: Any = None

    def probe(self, target: ProbeTarget, *, timeout_seconds: float) -> ProbeResult:
        self.value = self._fn()
        return ProbeResult(
            status=HealthStatus.HEALTHY,
            reason=ProbeReason.OK.value,
            latency_ms=0,
            observed_at=self._clock.now(),
        )


_PLATFORM_REF = ConnectionRef(connection_id="con_platform", connection_type="platform")


def bounded(
    fn: Callable[[], Any], *, clock: Clock, timeout_seconds: float
) -> tuple[bool, str, Any]:
    """Run ``fn`` under the probe deadline: ``(ok, probe_reason, value)``. On failure the
    reason is ``timeout``, ``probe_error`` or ``probe_capacity``; ``value`` is ``None``."""
    adapter = _CallableAdapter(fn, clock)
    target = ProbeTarget(ref=_PLATFORM_REF, endpoint=None)
    result = run_probe(adapter, target, timeout_seconds=timeout_seconds, clock=clock)  # type: ignore[arg-type]
    if result.status is HealthStatus.HEALTHY:
        return True, ProbeReason.OK.value, adapter.value
    return False, result.reason, None
