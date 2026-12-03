"""The simulated health probe of the mock adapters (task T46).

With a connection target the outcome follows the connection's ``simulate`` setting, so every
probe result (healthy, degraded, down, unreachable, timeout, TLS failure, authentication
failure, unresolvable credential) is reproducible without touching anything. Nothing is
reached, nothing is created, and the credential is only *resolved* (to prove the reference
works), never inspected, stored or returned.
"""

from __future__ import annotations

from cyberrange.adapters.connection import ProbeReason, ProbeResult, ProbeTarget
from cyberrange.domain import Clock, CyberRangeError, HealthStatus


def simulated_probe(target: ProbeTarget, clock: Clock, *, timeout_seconds: float) -> ProbeResult:
    now = clock.now()
    latency = int(target.settings.get("latency_ms", 3))

    def result(status: HealthStatus, reason: ProbeReason, ms: int = latency) -> ProbeResult:
        return ProbeResult(status=status, reason=reason.value, latency_ms=ms, observed_at=now)

    if target.credential is not None:
        try:
            target.credential()
        except CyberRangeError:
            return result(HealthStatus.DOWN, ProbeReason.CREDENTIAL_UNRESOLVED, 0)
    mode = str(target.settings.get("simulate", "healthy"))
    if mode == "unreachable":
        return result(HealthStatus.DOWN, ProbeReason.UNREACHABLE, 0)
    if mode == "timeout" or latency >= timeout_seconds * 1000:
        return result(HealthStatus.DOWN, ProbeReason.TIMEOUT, int(timeout_seconds * 1000))
    if mode == "tls_failure":
        if target.tls_verify:
            return result(HealthStatus.DOWN, ProbeReason.TLS_VERIFICATION_FAILED)
        return result(HealthStatus.DEGRADED, ProbeReason.TLS_VERIFICATION_DISABLED)
    if mode == "auth_failure":
        return result(HealthStatus.DOWN, ProbeReason.AUTH_FAILED)
    if mode == "down":
        return result(HealthStatus.DOWN, ProbeReason.UNHEALTHY)
    if mode == "degraded":
        return result(HealthStatus.DEGRADED, ProbeReason.DEGRADED)
    if not target.tls_verify:
        return result(HealthStatus.DEGRADED, ProbeReason.TLS_VERIFICATION_DISABLED)
    return result(HealthStatus.HEALTHY, ProbeReason.OK)
