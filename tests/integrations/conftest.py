"""Fixtures for integration health: one harness over in-memory and sqlite stores, a scripted
adapter for the ``simulated`` connection type and a marker secret in the secret store."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import ProbeReason, ProbeResult, ProbeTarget
from cyberrange.connections import (
    ConnectionService,
    ConnectionTypeRegistry,
    InMemoryConnectionStore,
    InMemorySecretStore,
)
from cyberrange.domain import (
    FixedClock,
    HealthStatus,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
)
from cyberrange.integrations import (
    HealthPolicy,
    HealthScheduler,
    HealthStore,
    InMemoryHealthEvents,
    InMemoryHealthStore,
    IntegrationHealthService,
    SqliteHealthStore,
    StaticSignalSource,
)

MARKER = "hunter2-MARKER-9f3a"
TENANT = "acme"
OTHER = "globex"


def person(login: str, tenant: str, *roles: str) -> Principal:
    return Principal(id=login, tenant=tenant, roles=roles)


ADMIN = person("admin-a", TENANT, Role.TENANT_ADMIN.value)
ADMIN_B = person("admin-b", OTHER, Role.TENANT_ADMIN.value)
USER = person("trainer-a", TENANT, Role.TRAINER.value)
VIEWER = person("viewer-a", TENANT, PlatformRole.VIEWER.value)
USER_B = person("trainer-b", OTHER, Role.TRAINER.value)
ROOT = person("root", TENANT, PlatformRole.PLATFORM_ADMIN.value)

OK = ProbeReason.OK
DEGRADED = ProbeReason.DEGRADED
UNHEALTHY = ProbeReason.UNHEALTHY


class ScriptedAdapter:
    """Stands in for the simulated type's adapter: answers a script per connection."""

    def __init__(self, clock: FixedClock) -> None:
        self.clock = clock
        self.script: dict[str, deque[Any]] = {}
        self.default = (HealthStatus.HEALTHY, OK)
        self.hang = threading.Event()
        self.calls: list[str] = []

    def push(self, connection_id: str, *outcomes: Any) -> None:
        self.script.setdefault(connection_id, deque()).extend(outcomes)

    def probe(self, target: ProbeTarget, *, timeout_seconds: float) -> ProbeResult:
        cid = target.ref.connection_id
        self.calls.append(cid)
        queue = self.script.get(cid)
        outcome = queue.popleft() if queue else self.default
        if outcome == "hang":
            self.hang.wait(30)
            outcome = self.default
        if outcome == "raise":
            raise RuntimeError(f"boom endpoint=https://u:{MARKER}@vc.example")
        status, reason = outcome
        return ProbeResult(
            status=status, reason=reason.value, latency_ms=7, observed_at=self.clock.now()
        )


@dataclass
class Harness:
    health: IntegrationHealthService
    connections: ConnectionService
    scheduler: HealthScheduler
    adapter: ScriptedAdapter
    signals: StaticSignalSource
    events: InMemoryHealthEvents
    audit: RecordingAuditSink
    clock: FixedClock
    store: HealthStore
    secrets: InMemorySecretStore
    path: Path | None
    checks: dict[str, Any] = field(default_factory=dict)

    def sim(self, principal: Principal = ADMIN, name: str = "sim", **kw: object) -> str:
        return self.connections.create(principal, name=name, connection_type="simulated", **kw).id  # type: ignore[arg-type]

    def check(self, cid: str, n: int = 1) -> Any:
        """Run ``n`` system checks (one clock step apart) and return the record."""
        subject = next(s for s in self.health.subjects() if s.id == cid)
        health = None
        for _ in range(n):
            health = self.health.run_check(subject)
            self.clock.advance(1)
        return health

    def reopen(self) -> HealthStore:
        assert self.path is not None
        return SqliteHealthStore(self.path)


def build(
    tmp_path: Path, kind: str, policy: HealthPolicy | None = None, **service_kw: Any
) -> Harness:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    secrets = InMemorySecretStore()
    secrets.put("secret://tenants/acme/vc1", MARKER)
    adapter = ScriptedAdapter(clock)
    connections = ConnectionService(
        store=InMemoryConnectionStore(),
        types=ConnectionTypeRegistry.default(),
        secrets=secrets,
        clock=clock,
        ids=ids,
        audit=audit,
        adapters={"simulated": adapter, "vcenter": adapter},  # type: ignore[dict-item]
    )
    store: HealthStore
    path: Path | None = None
    if kind == "sqlite":
        path = tmp_path / "health.db"
        store = SqliteHealthStore(path)
    else:
        store = InMemoryHealthStore()
    events = InMemoryHealthEvents()
    signals = StaticSignalSource()
    health = IntegrationHealthService(
        store=store,
        connections=connections,
        clock=clock,
        ids=ids,
        audit=audit,
        events=events,
        policy=policy or HealthPolicy(probe_timeout_seconds=0.2),
        signals=signals,
        **service_kw,
    )
    return Harness(
        health, connections, HealthScheduler(health), adapter, signals, events, audit, clock,
        store, secrets, path,
    )  # fmt: skip


@pytest.fixture(params=["memory", "sqlite"])
def h(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Harness]:
    harness = build(tmp_path, request.param)
    yield harness
    harness.adapter.hang.set()
    harness.store.close()
