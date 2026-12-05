"""Integration health (task T50): scheduled and on-demand checks of connections and the
platform's own parts, damped status, history, one event per change, maintenance mode and the
launch pre-flight gate. See ``service`` for rights, visibility and damping."""

from cyberrange.integrations.checks import SignalSource, StaticSignalSource
from cyberrange.integrations.defaults import build_integration_health, platform_checks
from cyberrange.integrations.models import (
    HEALTH_REASONS,
    PLATFORM_PARTS,
    CheckReason,
    HealthChange,
    HealthPolicy,
    HealthSample,
    IntegrationHealth,
    IntegrationKind,
    Signals,
    is_integration_id,
    platform_id,
)
from cyberrange.integrations.scheduler import HealthScheduler, SchedulerThread
from cyberrange.integrations.service import (
    HealthEventSink,
    InMemoryHealthEvents,
    IntegrationHealthService,
    IntegrationPermissionError,
    IntegrationSummary,
    IntegrationUnavailableError,
    PlatformCheck,
    Preflight,
    PreflightDecision,
    Subject,
    TickReport,
    screen_maintenance_note,
)
from cyberrange.integrations.store import HealthStore, InMemoryHealthStore, SqliteHealthStore

__all__ = [
    "HEALTH_REASONS",
    "PLATFORM_PARTS",
    "CheckReason",
    "HealthChange",
    "HealthEventSink",
    "HealthPolicy",
    "HealthSample",
    "HealthScheduler",
    "HealthStore",
    "InMemoryHealthEvents",
    "InMemoryHealthStore",
    "IntegrationHealth",
    "IntegrationHealthService",
    "IntegrationKind",
    "IntegrationPermissionError",
    "IntegrationSummary",
    "IntegrationUnavailableError",
    "PlatformCheck",
    "Preflight",
    "PreflightDecision",
    "SchedulerThread",
    "SignalSource",
    "Signals",
    "SqliteHealthStore",
    "StaticSignalSource",
    "Subject",
    "TickReport",
    "build_integration_health",
    "is_integration_id",
    "platform_checks",
    "platform_id",
    "screen_maintenance_note",
]
