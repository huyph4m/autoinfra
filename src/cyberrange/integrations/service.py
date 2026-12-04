"""The integration health service (task T50).

Health of integrations (saved connections plus the platform's own parts) from scheduled and
on-demand checks, with damping, history, one event per status change, maintenance mode and
a launch pre-flight gate.

Rights and visibility (invariants 13, 16)
    * ``integration.view`` reads status, last check, latency, reason, history. ``integration
      .manage`` checks now and sets maintenance mode for **tenant** connections of the caller's
      tenant; platform connections and the platform's own parts need the platform
      administrator role.
    * A tenant sees health of its own connections and of platform connections shared with it.
      The platform's own parts are visible to platform administrators only. Anything else is an
      ``integration_not_found`` identical to a missing one.
    * Records hold reason codes from a closed set and a fixed-key numeric detail: never an
      exception text, endpoint or credential.

Damping (:meth:`HealthPolicy`)
    The status follows the raw results with hysteresis: a healthy integration turns degraded
    after ``degrade_after`` consecutive non-healthy results, down after ``down_after``
    consecutive down results, and improves after ``recover_after`` consecutive better results.
    The first ever result is taken as is. One failed probe never flips a healthy status.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from cyberrange.adapters import ProbeReason, ProbeResult, ProbeTarget
from cyberrange.connections import (
    Connection,
    ConnectionScope,
    ConnectionService,
    ConnectionStatus,
)
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    HealthStatus,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PlatformRole,
    PolicyDeniedError,
    Principal,
    find_forbidden_content,
    looks_like_secret_value,
)
from cyberrange.integrations.checks import (
    SignalSource,
    bounded,
    evaluate,
    merged_detail,
    worst,
)
from cyberrange.integrations.models import (
    PLATFORM_PARTS,
    CheckReason,
    HealthChange,
    HealthPolicy,
    HealthSample,
    IntegrationHealth,
    IntegrationKind,
    Observation,
    Signals,
    is_integration_id,
    platform_id,
)
from cyberrange.integrations.store import HealthStore
from cyberrange.policy.catalog import INTEGRATION_MANAGE, INTEGRATION_VIEW

SYSTEM_ACTOR = "system.health"
MAX_NOTE_LENGTH = 500

_SECRET_REFERENCE = re.compile(r"secret://", re.IGNORECASE)
_COMMAND_LIKE = re.compile(
    r"`|\$\(|\$\{|&&|\|\||\|\s*(?:sh|bash|zsh|python\d?|perl|nc)\b|;\s*(?:rm|curl|wget|sudo|chmod|bash|sh)\b"
    r"|\b(?:sudo|curl|wget|chmod|powershell|pwsh)\s+\S"
    r"|\b(?:eval|exec)\s*\(|\b(?:eval|exec)\s+(?:-|/|\.|\$|[\"']|(?:ba|z)?sh\b|python\d?\b|perl\b|nc\b)"
    r"|\b(?:rm\s+-[a-z]+|(?:ba|z)?sh\s+-c|python\d?\s+-c)\b|/bin/(?:ba|z)?sh\b",
    re.IGNORECASE,
)


def screen_maintenance_note(note: str | None) -> str | None:
    """The maintenance note if it is plain text; otherwise a 422 that names no internal model
    and never echoes the text. A note is read by every member of the tenant, so it must not
    carry a ``secret://`` reference, credential-shaped text or something that reads as a
    command (the platform never runs notes; this keeps them from looking like instructions)."""
    if note is None:
        return None
    if (
        len(note) > MAX_NOTE_LENGTH
        or any((ord(c) < 32 and c not in "\t") or ord(c) == 127 for c in note)
        or _SECRET_REFERENCE.search(note)
        or looks_like_secret_value(note)
        or find_forbidden_content({"note": note})
        or _COMMAND_LIKE.search(note)
    ):
        raise DomainValidationError(
            "the maintenance note must be plain text without secret references, credentials "
            "or command-like content",
            code="maintenance_note_invalid",
        )
    return note


_COUNTER_CAP = 10_000
MAX_HISTORY = 500


class IntegrationPermissionError(PolicyDeniedError):
    default_code = "policy_denied"


class IntegrationUnavailableError(ConflictError):
    """A launch onto an integration that is down or in maintenance (pre-flight refusal)."""

    default_code = "integration_unavailable"


def _not_found() -> NotFoundError:
    return NotFoundError("integration not found", code="integration_not_found", details={})


@runtime_checkable
class HealthEventSink(Protocol):
    def publish(self, event: HealthChange) -> None: ...


class InMemoryHealthEvents:
    """Records published events (tests; also a simple in-process feed)."""

    def __init__(self) -> None:
        self._events: list[HealthChange] = []
        self._lock = threading.Lock()

    def publish(self, event: HealthChange) -> None:
        with self._lock:
            self._events.append(event)

    @property
    def events(self) -> tuple[HealthChange, ...]:
        with self._lock:
            return tuple(self._events)


PlatformCheck = Callable[[], "int | None"]
"""A platform part's check: returns an optional latency in ms, raises when unhealthy."""


@dataclass(frozen=True)
class Subject:
    """What is being checked: a connection or a platform part."""

    id: str
    kind: IntegrationKind
    name: str
    connection_type: str | None = None
    tenant: str | None = None
    scope: str | None = None
    shared_with: tuple[str, ...] = ()
    enabled: bool = True


@dataclass(frozen=True)
class IntegrationSummary:
    subject: Subject
    health: IntegrationHealth
    may_manage: bool


class PreflightDecision(StrEnum):
    ALLOW = "allow"
    WARN = "warn"
    REFUSE = "refuse"


@dataclass(frozen=True)
class Preflight:
    integration_id: str
    decision: PreflightDecision
    status: HealthStatus
    reason: str
    maintenance: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class TickReport:
    checked: tuple[str, ...]
    errors: tuple[str, ...]
    pruned: tuple[str, ...]


def _is_platform_admin(principal: Principal) -> bool:
    return PlatformRole.PLATFORM_ADMIN.value in principal.roles


class IntegrationHealthService:
    def __init__(
        self,
        *,
        store: HealthStore,
        connections: ConnectionService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        events: HealthEventSink,
        policy: HealthPolicy | None = None,
        signals: SignalSource | None = None,
        platform_checks: Mapping[str, PlatformCheck] | None = None,
        permissions: Any = None,
    ) -> None:
        unknown = set(platform_checks or {}) - set(PLATFORM_PARTS)
        if unknown:
            raise ValueError(f"unknown platform parts: {sorted(unknown)}")
        self.store = store
        self.connections = connections
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.events = events
        self.policy = policy or HealthPolicy()
        self.signals = signals
        self.platform_checks: Mapping[str, PlatformCheck] = dict(platform_checks or {})
        self.permissions = permissions or connections.permissions
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ subjects

    def _connection_subject(self, connection: Connection) -> Subject:
        return Subject(
            id=connection.id,
            kind=IntegrationKind.CONNECTION,
            name=connection.name,
            connection_type=connection.connection_type,
            tenant=connection.tenant,
            scope=connection.scope.value,
            shared_with=connection.shared_with,
            enabled=connection.status is ConnectionStatus.ENABLED,
        )

    def subjects(self) -> tuple[Subject, ...]:
        """Every integration, sorted by ID: connections, then configured platform parts."""
        found = [self._connection_subject(c) for c in self.connections.store.list_all()]
        found += [
            Subject(id=platform_id(p), kind=IntegrationKind.PLATFORM, name=p)
            for p in PLATFORM_PARTS
            if p in self.platform_checks
        ]
        return tuple(sorted(found, key=lambda s: s.id))

    def _subject(self, integration_id: str) -> Subject | None:
        if not is_integration_id(integration_id):
            return None
        for subject in self.subjects():
            if subject.id == integration_id:
                return subject
        return None

    def _tenant_sees(self, subject: Subject, tenant: str) -> bool:
        if subject.kind is IntegrationKind.PLATFORM:
            return False
        if subject.scope == ConnectionScope.TENANT.value:
            return subject.tenant == tenant
        return tenant in subject.shared_with

    def _sees(self, principal: Principal, subject: Subject) -> bool:
        if self._tenant_sees(subject, principal.tenant):
            return True
        platform_owned = subject.kind is IntegrationKind.PLATFORM or (
            subject.scope == ConnectionScope.PLATFORM.value
        )
        return platform_owned and _is_platform_admin(principal)

    def _may_manage(self, principal: Principal, subject: Subject) -> bool:
        if not self.permissions.holds(principal, INTEGRATION_MANAGE):
            return False
        if subject.scope == ConnectionScope.TENANT.value:
            return subject.tenant == principal.tenant
        return _is_platform_admin(principal)

    # -------------------------------------------------------------------- audit

    def _emit(
        self,
        actor: str,
        action: str,
        subject_id: str,
        tenant: str | None,
        outcome: AuditOutcome,
        details: Mapping[str, Any] | None,
    ) -> None:
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor=actor,
                action=action,
                subject_type="integration",
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=self.ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def _require(self, principal: Principal, permission: str, action: str) -> None:
        held = self.permissions.holds(principal, permission)
        if permission == INTEGRATION_VIEW and not held:
            held = self.permissions.holds(principal, INTEGRATION_MANAGE)
        if not held:
            self._emit(
                principal.id,
                f"integration.{action}",
                "-",
                principal.tenant,
                AuditOutcome.DENIED,
                None,
            )
            raise IntegrationPermissionError(
                f"the {permission} permission is required",
                details={"permission": permission, "rule_ids": [f"permission.{permission}"]},
            )

    def require_view(self, principal: Principal) -> None:
        self._require(principal, INTEGRATION_VIEW, "view")

    def require_manage(self, principal: Principal) -> None:
        self._require(principal, INTEGRATION_MANAGE, "manage")

    # -------------------------------------------------------------------- reads

    def _initial(self, subject: Subject) -> IntegrationHealth:
        return IntegrationHealth(
            integration_id=subject.id,
            kind=subject.kind,
            tenant=subject.tenant,
        )

    def _health(self, subject: Subject) -> IntegrationHealth:
        return self.store.find(subject.id) or self._initial(subject)

    def list_for(self, principal: Principal) -> tuple[IntegrationSummary, ...]:
        """Health of every integration the caller may see; empty without view rights."""
        if not (
            self.permissions.holds(principal, INTEGRATION_VIEW)
            or self.permissions.holds(principal, INTEGRATION_MANAGE)
        ):
            return ()
        return tuple(
            IntegrationSummary(s, self._health(s), self._may_manage(principal, s))
            for s in self.subjects()
            if self._sees(principal, s)
        )

    def _visible(self, principal: Principal, integration_id: str) -> Subject:
        subject = self._subject(integration_id)
        if subject is None or not self._sees(principal, subject):
            raise _not_found()
        return subject

    def get(self, principal: Principal, integration_id: str) -> IntegrationSummary:
        self._require(principal, INTEGRATION_VIEW, "view")
        subject = self._visible(principal, integration_id)
        return IntegrationSummary(
            subject, self._health(subject), self._may_manage(principal, subject)
        )

    def history(
        self, principal: Principal, integration_id: str, *, limit: int = 100
    ) -> tuple[HealthSample, ...]:
        self._require(principal, INTEGRATION_VIEW, "view")
        subject = self._visible(principal, integration_id)
        return self.store.samples(subject.id, max(1, min(limit, MAX_HISTORY)))

    # --------------------------------------------------------------- management

    def _managed(self, principal: Principal, integration_id: str, action: str) -> Subject:
        self._require(principal, INTEGRATION_MANAGE, action)
        subject = self._visible(principal, integration_id)
        if not self._may_manage(principal, subject):
            self._emit(
                principal.id,
                f"integration.{action}",
                subject.id,
                principal.tenant,
                AuditOutcome.DENIED,
                None,
            )
            raise IntegrationPermissionError(
                "this integration is managed by platform administrators",
                details={
                    "permission": INTEGRATION_MANAGE,
                    "rule_ids": [f"permission.{INTEGRATION_MANAGE}"],
                },
            )
        return subject

    def check_now(self, principal: Principal, integration_id: str) -> IntegrationSummary:
        """Run the check immediately (audited). Damping still applies to the status."""
        subject = self._managed(principal, integration_id, "check")
        health = self.run_check(subject)
        self._emit(
            principal.id,
            "integration.check",
            subject.id,
            principal.tenant,
            AuditOutcome.SUCCESS
            if health.observed_status is HealthStatus.HEALTHY
            else AuditOutcome.FAILURE,
            {
                "observed_status": health.observed_status.value,
                "status": health.status.value,
                "reason": health.observed_reason,
                "latency_ms": health.latency_ms,
            },
        )
        return IntegrationSummary(subject, health, True)

    def set_maintenance(
        self,
        principal: Principal,
        integration_id: str,
        *,
        enabled: bool,
        reason: str | None = None,
    ) -> IntegrationSummary:
        """Put an integration in or out of maintenance mode (audited). In maintenance the
        pre-flight refuses launches; checks keep running."""
        subject = self._managed(principal, integration_id, "maintenance")
        reason = screen_maintenance_note(reason)
        with self._lock:
            current = self._health(subject)
            changed = current.maintenance != enabled
            updated = current.evolve(
                maintenance=enabled,
                maintenance_reason=(reason or None) if enabled else None,
                maintenance_since=(self.clock.now() if changed else current.maintenance_since)
                if enabled
                else None,
                maintenance_by=principal.id if enabled else None,
            )
            self.store.put(updated)
        self._emit(
            principal.id,
            "integration.maintenance",
            subject.id,
            principal.tenant,
            AuditOutcome.SUCCESS,
            {"enabled": enabled, "changed": changed, "reason": reason or ""},
        )
        return IntegrationSummary(subject, updated, True)

    # ------------------------------------------------------------------- checks

    def _observe(self, subject: Subject) -> Observation:
        if subject.kind is IntegrationKind.PLATFORM:
            return self._observe_platform(subject)
        return self._observe_connection(subject)

    def _observe_platform(self, subject: Subject) -> Observation:
        check = self.platform_checks[subject.name]
        ok, reason, value = bounded(
            check, clock=self.clock, timeout_seconds=self.policy.probe_timeout_seconds
        )
        if ok:
            latency = value if isinstance(value, int) and value >= 0 else 0
            return Observation(
                status=HealthStatus.HEALTHY,
                reason=ProbeReason.OK.value,
                latency_ms=latency,
                observed_at=self.clock.now(),
            )
        down = (
            ProbeReason.TIMEOUT.value
            if reason == ProbeReason.TIMEOUT.value
            else (
                ProbeReason.UNHEALTHY.value if reason == ProbeReason.PROBE_ERROR.value else reason
            )
        )
        return Observation(status=HealthStatus.DOWN, reason=down, observed_at=self.clock.now())

    def _observe_connection(self, subject: Subject) -> Observation:
        try:
            connection = self.connections.store.get(subject.id)
        except NotFoundError:
            return Observation(
                status=HealthStatus.DOWN,
                reason=ProbeReason.NOT_CONFIGURED.value,
                observed_at=self.clock.now(),
            )
        probe, target = self._probe_connection(connection)
        base = self._from_probe(probe)
        if probe.status is HealthStatus.DOWN or self.signals is None or target is None:
            return base
        source = self.signals
        ok, why, value = bounded(
            lambda: source.signals(target),
            clock=self.clock,
            timeout_seconds=self.policy.probe_timeout_seconds,
        )
        if not ok or not isinstance(value, Signals):
            reason = (
                CheckReason.CHECK_TIMEOUT
                if why == ProbeReason.TIMEOUT.value
                else (CheckReason.CHECK_ERROR)
            )
            return self._combine(base, HealthStatus.DEGRADED, reason.value, {})
        outcomes = evaluate(
            value,
            connection_type=connection.connection_type,
            clock=self.clock,
            policy=self.policy,
        )
        top = worst(outcomes)
        if top is None:
            return base
        return self._combine(base, top.status, top.reason, merged_detail(outcomes))

    def _probe_connection(self, connection: Connection) -> tuple[ProbeResult, ProbeTarget | None]:
        """Probe through the connection service's system entry points (guards, deadline and
        probe cap included); the target is fetched only when the probe found the system up."""
        probe = self.connections.probe_as_system(
            connection.id, timeout_seconds=self.policy.probe_timeout_seconds
        )
        target: ProbeTarget | None = None
        if probe.status is not HealthStatus.DOWN:
            try:
                target = self.connections.target_as_system(connection.id)
            except Exception:  # never surface text; the signals check is simply skipped
                target = None
        return probe, target

    def _from_probe(self, probe: ProbeResult) -> Observation:
        return Observation(
            status=probe.status,
            reason=probe.reason,
            latency_ms=probe.latency_ms,
            observed_at=self.clock.now(),
        )

    def _combine(
        self, base: Observation, status: HealthStatus, reason: str, detail: Mapping[str, Any]
    ) -> Observation:
        """The probe's own non-healthy result wins over a check of equal severity."""
        from cyberrange.integrations.models import severity

        if severity(base.status) >= severity(status) and base.status is not HealthStatus.HEALTHY:
            return base.evolve(detail=dict(detail))
        return base.evolve(status=status, reason=reason, detail=dict(detail))

    def run_check(self, subject: Subject, *, actor: str = SYSTEM_ACTOR) -> IntegrationHealth:
        """Check one subject now, damp, record, trim and (on a status change) emit one event."""
        observation = self._observe(subject)
        with self._lock:
            return self._record(subject, observation, actor)

    def _record(self, subject: Subject, obs: Observation, actor: str) -> IntegrationHealth:
        policy = self.policy
        state = self._health(subject)
        failures = state.consecutive_failures
        down = state.consecutive_down
        ok = state.consecutive_ok
        not_down = state.consecutive_not_down
        if obs.status is HealthStatus.HEALTHY:
            ok, failures, down, not_down = ok + 1, 0, 0, not_down + 1
        elif obs.status is HealthStatus.DEGRADED:
            ok, failures, down, not_down = 0, failures + 1, 0, not_down + 1
        else:
            ok, failures, down, not_down = 0, failures + 1, down + 1, 0
        ok, failures, down, not_down = (
            min(v, _COUNTER_CAP) for v in (ok, failures, down, not_down)
        )

        previous = state.status
        if previous is HealthStatus.UNKNOWN:
            status = obs.status
        elif down >= policy.down_after:
            status = HealthStatus.DOWN
        elif ok >= policy.recover_after:
            status = HealthStatus.HEALTHY
        elif (previous is HealthStatus.DOWN and not_down >= policy.recover_after) or (
            previous is HealthStatus.HEALTHY and failures >= policy.degrade_after
        ):
            status = HealthStatus.DEGRADED
        else:
            status = previous

        changed = status is not previous
        reason = state.reason
        if changed or obs.status is status:
            reason = obs.reason
        now = self.clock.now()
        interval = (
            policy.interval_seconds
            if status is HealthStatus.HEALTHY and obs.status is HealthStatus.HEALTHY
            else policy.retry_interval_seconds
        )
        updated = state.evolve(
            status=status,
            reason=reason,
            observed_status=obs.status,
            observed_reason=obs.reason,
            detail=dict(obs.detail),
            latency_ms=obs.latency_ms,
            last_checked_at=now,
            next_check_at=now + timedelta(seconds=interval),
            checks_total=state.checks_total + 1,
            consecutive_failures=failures,
            consecutive_down=down,
            consecutive_ok=ok,
            consecutive_not_down=not_down,
            status_since=now if changed else state.status_since,
            change_seq=state.change_seq + (1 if changed else 0),
        )
        self.store.put(updated)
        self.store.add_sample(
            HealthSample(
                integration_id=subject.id,
                seq=updated.checks_total,
                observed_at=now,
                observed_status=obs.status,
                status=status,
                reason=obs.reason,
                latency_ms=obs.latency_ms,
            )
        )
        self.store.trim(
            subject.id,
            older_than=now - timedelta(seconds=policy.retention_seconds),
            keep_last=policy.max_samples,
        )
        if changed:
            self.events.publish(
                HealthChange(
                    integration_id=subject.id,
                    kind=subject.kind,
                    tenant=subject.tenant,
                    previous=previous,
                    current=status,
                    reason=reason,
                    sequence=updated.change_seq,
                    occurred_at=now,
                )
            )
            self._emit(
                actor,
                "integration.status_change",
                subject.id,
                subject.tenant,
                AuditOutcome.SUCCESS if status is HealthStatus.HEALTHY else AuditOutcome.FAILURE,
                {"previous": previous.value, "current": status.value, "reason": reason},
            )
        return updated

    def prune(self) -> tuple[str, ...]:
        """Drop records of integrations that no longer exist (a deleted connection)."""
        live = {s.id for s in self.subjects()}
        gone = tuple(
            h.integration_id for h in self.store.list_states() if h.integration_id not in live
        )
        for integration_id in gone:
            self.store.delete(integration_id)
        return gone

    def due(self) -> tuple[Subject, ...]:
        now = self.clock.now()
        out = []
        for subject in self.subjects():
            state = self.store.find(subject.id)
            if state is None or state.next_check_at is None or state.next_check_at <= now:
                out.append(subject)
        return tuple(out)

    # ---------------------------------------------------------------- pre-flight

    def preflight(self, tenant: str, integration_id: str) -> Preflight:
        """The launch gate (for the instance service): ``refuse`` for down or maintenance,
        ``warn`` for degraded, ``allow`` otherwise. An integration never checked, or not
        checked within ``stale_after_seconds``, is checked first (fail closed on unknown).
        Only integrations the tenant may use are answered; others are the one 404."""
        subject = self._subject(integration_id)
        if subject is None or not self._tenant_sees(subject, tenant):
            raise _not_found()
        state = self.store.find(subject.id)
        stale = timedelta(seconds=self.policy.stale_after_seconds)
        if (
            state is None
            or state.status is HealthStatus.UNKNOWN
            or state.last_checked_at is None
            or self.clock.now() - state.last_checked_at > stale
        ):
            state = self.run_check(subject)
        warnings: list[str] = []
        if state.maintenance:
            return Preflight(
                subject.id,
                PreflightDecision.REFUSE,
                state.status,
                "maintenance",
                True,
            )
        if state.status is HealthStatus.DOWN or state.status is HealthStatus.UNKNOWN:
            return Preflight(
                subject.id, PreflightDecision.REFUSE, state.status, state.reason, False
            )
        if state.observed_status is HealthStatus.DOWN and state.status is not HealthStatus.DOWN:
            warnings.append(state.observed_reason)
        if state.status is HealthStatus.DEGRADED:
            warnings.insert(0, state.reason)
            return Preflight(
                subject.id,
                PreflightDecision.WARN,
                state.status,
                state.reason,
                False,
                tuple(dict.fromkeys(warnings)),
            )
        decision = PreflightDecision.WARN if warnings else PreflightDecision.ALLOW
        return Preflight(subject.id, decision, state.status, state.reason, False, tuple(warnings))

    def require_launch(self, tenant: str, integration_id: str) -> Preflight:
        """:meth:`preflight`, raising :class:`IntegrationUnavailableError` on ``refuse``."""
        result = self.preflight(tenant, integration_id)
        if result.decision is PreflightDecision.REFUSE:
            raise IntegrationUnavailableError(
                "the integration is not available for a new launch",
                details={
                    "integration_id": result.integration_id,
                    "status": "maintenance" if result.maintenance else result.status.value,
                    "reason": result.reason,
                },
            )
        return result
