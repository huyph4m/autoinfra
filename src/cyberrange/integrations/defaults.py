"""Default composition of integration health (task T50).

Nothing real is reached by default: connections are probed through the connection service's
adapters (the mock for ``simulated``), and the platform's own parts are checked with cheap
read-only calls on the stores the application already holds.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from cyberrange.connections import ConnectionService, SecretUnresolvedError
from cyberrange.domain import AuditSink, Clock, IdFactory, NotFoundError, SecretRef
from cyberrange.integrations.checks import SignalSource
from cyberrange.integrations.models import HealthPolicy
from cyberrange.integrations.service import (
    HealthEventSink,
    InMemoryHealthEvents,
    IntegrationHealthService,
    PlatformCheck,
)
from cyberrange.integrations.store import HealthStore, InMemoryHealthStore, SqliteHealthStore

_SENTINEL = SecretRef.parse({"ref": "secret://cyberrange-health-check/none"})


def platform_checks(
    *,
    connections: ConnectionService,
    workflow_store: Any,
    artifacts: Any,
    extra: Mapping[str, PlatformCheck] | None = None,
) -> dict[str, PlatformCheck]:
    """Read-only checks of the database, blob store, workflow engine and secret store.

    A check passes when the call answers (a *not found* answer counts: the store is up) and
    fails when it raises anything else."""

    def database() -> None:
        connections.store.list_all()

    def workflow_engine() -> None:
        workflow_store.get_workflow("wfl_healthcheck")

    def blob_store() -> None:
        try:
            artifacts.get("health-check", "art_healthcheck")
        except NotFoundError:
            return

    def secret_store() -> None:
        try:
            connections.secrets.resolve(_SENTINEL, 1)
        except SecretUnresolvedError:
            return

    checks: dict[str, PlatformCheck] = {
        "blob_store": blob_store,
        "database": database,
        "secret_store": secret_store,
        "workflow_engine": workflow_engine,
    }
    checks.update(extra or {})
    return checks


def build_integration_health(
    *,
    connections: ConnectionService,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    data_dir: Path | None = None,
    policy: HealthPolicy | None = None,
    signals: SignalSource | None = None,
    events: HealthEventSink | None = None,
    checks: Mapping[str, Callable[[], int | None]] | None = None,
    store: HealthStore | None = None,
) -> IntegrationHealthService:
    """sqlite under ``data_dir`` when given, else in memory."""
    if store is None:
        store = (
            SqliteHealthStore(data_dir / "integration_health.db")
            if data_dir is not None
            else InMemoryHealthStore()
        )
    return IntegrationHealthService(
        store=store,
        connections=connections,
        clock=clock,
        ids=ids,
        audit=audit,
        events=events or InMemoryHealthEvents(),
        policy=policy,
        signals=signals,
        platform_checks=checks,
    )
