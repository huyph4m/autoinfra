from __future__ import annotations

import pytest

from cyberrange.access import (
    AccessService,
    AccessStore,
    InMemoryAccessStore,
    InMemoryTunnelBackend,
    SiteToSiteService,
    SqliteAccessStore,
)
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.domain import FixedClock, RecordingAuditSink, SequentialIdFactory

from .world import GATEWAY, World


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest) -> AccessStore:
    return InMemoryAccessStore() if request.param == "memory" else SqliteAccessStore()


@pytest.fixture
def world(store: AccessStore) -> World:
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    log: list[str] = []
    keys, backend = FakeKeyProvider(log), InMemoryTunnelBackend(log)
    return World(
        clock=clock,
        ids=ids,
        audit=audit,
        keys=keys,
        store=store,
        access=AccessService(
            store=store, keys=keys, gateway=GATEWAY, clock=clock, ids=ids, audit=audit
        ),
        backend=backend,
        s2s=SiteToSiteService(
            store=store, keys=keys, backend=backend, clock=clock, ids=ids, audit=audit
        ),
        scope=sample_scope(),
        log=log,
    )
