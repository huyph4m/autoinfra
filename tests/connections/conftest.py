"""Fixtures for the connection service: one harness over in-memory and sqlite stores."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from cyberrange.connections import (
    CompositeUsageIndex,
    ConnectionService,
    ConnectionStore,
    ConnectionTypeRegistry,
    ConnectionUsage,
    InMemoryConnectionStore,
    InMemorySecretStore,
    SqliteConnectionStore,
    simulated_adapters,
)
from cyberrange.domain import (
    FixedClock,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
)

MARKER = "hunter2-MARKER-9f3a"
REF = "secret://tenants/acme/vc1"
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


@dataclass
class Harness:
    service: ConnectionService
    secrets: InMemorySecretStore
    audit: RecordingAuditSink
    clock: FixedClock
    usage: CompositeUsageIndex
    store: ConnectionStore
    path: Path | None

    def use(self, *items: ConnectionUsage) -> None:
        self.usage.register(lambda _cid: items)

    def simulated(self, principal: Principal = ADMIN, **kw: object) -> str:
        """A simulated connection; returns its ID."""
        body = {"name": "sim", "connection_type": "simulated", **kw}
        return self.service.create(principal, **body).id  # type: ignore[arg-type]

    def vcenter(self, principal: Principal = ADMIN, **kw: object) -> str:
        body = {
            "name": "vc1",
            "connection_type": "vcenter",
            "endpoint": "vc1.lab.example:443",
            "settings": {"username": "svc-cyberrange"},
            "credential": REF,
            **kw,
        }
        return self.service.create(principal, **body).id  # type: ignore[arg-type]


@pytest.fixture(params=["memory", "sqlite"])
def h(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Harness]:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    secrets = InMemorySecretStore()
    secrets.put(REF, MARKER)
    store: ConnectionStore
    path: Path | None = None
    if request.param == "sqlite":
        path = tmp_path / "connections.db"
        store = SqliteConnectionStore(path)
    else:
        store = InMemoryConnectionStore()
    usage = CompositeUsageIndex()
    service = ConnectionService(
        store=store,
        types=ConnectionTypeRegistry.default(),
        secrets=secrets,
        clock=clock,
        ids=ids,
        audit=audit,
        usage=usage,
        adapters=simulated_adapters(clock, ids, audit),
    )
    yield Harness(service, secrets, audit, clock, usage, store, path)
    store.close()
