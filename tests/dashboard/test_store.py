"""Dashboard store contract on both in-memory and sqlite backends (task T59)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.dashboard import (
    DashboardStore,
    InMemoryDashboardStore,
    OrphanedResourceItem,
    ReconciliationSnapshot,
    SqliteDashboardStore,
)
from cyberrange.domain import DEFAULT_EPOCH, DomainValidationError, InvariantViolationError


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[DashboardStore]:
    built: DashboardStore = (
        InMemoryDashboardStore()
        if request.param == "memory"
        else SqliteDashboardStore(tmp_path / "dashboard.db")
    )
    yield built
    built.close()


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_events_are_monotonic_resumable_and_bounded(backend: str, tmp_path: Path) -> None:
    for invalid in (0, -2):
        with pytest.raises(DomainValidationError) as raised:
            if backend == "memory":
                InMemoryDashboardStore(max_events=invalid)
            else:
                SqliteDashboardStore(tmp_path / f"invalid-{invalid}.db", max_events=invalid)
        assert raised.value.code == "invalid_max_events"

    capped: DashboardStore = (
        InMemoryDashboardStore(max_events=4)
        if backend == "memory"
        else SqliteDashboardStore(tmp_path / "capped.db", max_events=4)
    )
    try:
        assert capped.last_seq() == 0
        for idx in range(1, 8):
            ev = capped.append_event(
                at=DEFAULT_EPOCH + timedelta(seconds=idx),
                kind="instance",
                action="instance.provision",
                subject_type="instance",
                subject_id=f"ins_{idx:06d}",
                tenant="acme" if idx % 2 else "globex",
                actor="alice",
                correlation_id=f"cor_{idx:06d}",
            )
            assert ev.seq == idx

        assert capped.last_seq() == 7
        assert [e.seq for e in capped.events(limit=100)] == [4, 5, 6, 7]
        assert [e.seq for e in capped.events(after=5)] == [6, 7]
        assert [e.seq for e in capped.events(after=0, limit=2)] == [4, 5]
        assert capped.events(after=7) == ()
    finally:
        capped.close()


def test_reconciliations_round_trip_overwrite_and_scope(store: DashboardStore) -> None:
    t1 = DEFAULT_EPOCH + timedelta(minutes=5)
    t2 = DEFAULT_EPOCH + timedelta(minutes=10)

    snap_a = ReconciliationSnapshot(
        scope_key="range:rng_000001",
        site="site-a",
        range_id="rng_000001",
        reservation_id="res_000001",
        tenant="acme",
        reconciled_at=t1,
        orphans=(
            OrphanedResourceItem(
                site="site-a",
                resource_id="vm-orphan-1",
                kind="vm",
                name="vm-orphan-1",
                reservation_id="res_000001",
                range_id="rng_000001",
                tenant="acme",
                reconciled_at=t1,
            ),
        ),
    )
    snap_b = ReconciliationSnapshot(
        scope_key="range:rng_000002",
        site="site-a",
        range_id="rng_000002",
        reservation_id="res_000002",
        tenant="globex",
        reconciled_at=t2,
        orphans=(),
    )
    snap_platform = ReconciliationSnapshot(
        scope_key="site:site-a:_platform",
        site="site-a",
        tenant=None,
        reconciled_at=t2,
        orphans=(
            OrphanedResourceItem(
                site="site-a",
                resource_id="vlan-orphan-9",
                kind="vlan",
                name="vlan-orphan-9",
                tenant=None,
                reconciled_at=t2,
            ),
        ),
    )

    store.put_reconciliation(snap_a)
    store.put_reconciliation(snap_b)
    store.put_reconciliation(snap_platform)

    assert [s.scope_key for s in store.list_reconciliations(tenant="acme")] == ["range:rng_000001"]
    assert [s.scope_key for s in store.list_reconciliations(tenant="globex")] == [
        "range:rng_000002"
    ]
    assert {s.scope_key for s in store.list_reconciliations(include_unscoped=False)} == {
        "range:rng_000001",
        "range:rng_000002",
    }
    assert {s.scope_key for s in store.list_reconciliations(include_unscoped=True)} == {
        "range:rng_000001",
        "range:rng_000002",
        "site:site-a:_platform",
    }

    # Overwriting a scope_key replaces its snapshot cleanly.
    cleared = snap_a.evolve(reconciled_at=t2 + timedelta(minutes=1), orphans=())
    store.put_reconciliation(cleared)
    assert store.list_reconciliations(tenant="acme") == (cleared,)


def test_sqlite_survives_reopen_and_refuses_tampered_rows(tmp_path: Path) -> None:
    path = tmp_path / "durable.db"
    first = SqliteDashboardStore(path, max_events=10)
    first.append_event(
        at=DEFAULT_EPOCH,
        kind="scenario",
        action="scenario.approve",
        subject_type="scenario",
        subject_id="scn_000001",
        tenant="acme",
        actor="alice",
    )
    first.put_reconciliation(
        ReconciliationSnapshot(
            scope_key="range:rng_000001",
            site="site-a",
            range_id="rng_000001",
            tenant="acme",
            reconciled_at=DEFAULT_EPOCH,
            orphans=(),
        )
    )
    first.close()

    reopened = SqliteDashboardStore(path, max_events=10)
    assert reopened.last_seq() == 1
    assert len(reopened.events()) == 1
    assert len(reopened.list_reconciliations(tenant="acme")) == 1
    second_event = reopened.append_event(
        at=DEFAULT_EPOCH + timedelta(seconds=5),
        kind="instance",
        action="instance.launch",
        subject_type="instance",
        subject_id="ins_000001",
        tenant="acme",
        actor="alice",
    )
    assert second_event.seq == 2
    reopened.close()

    raw = sqlite3.connect(path)
    raw.execute("UPDATE dashboard_events SET tenant = 'tampered' WHERE seq = 1")
    raw.commit()
    raw.close()

    tampered_events = SqliteDashboardStore(path)
    with pytest.raises(InvariantViolationError) as bad_ev:
        tampered_events.events()
    assert bad_ev.value.code == "dashboard_event_corrupt"
    tampered_events.close()

    raw = sqlite3.connect(path)
    raw.execute("UPDATE dashboard_events SET tenant = 'acme' WHERE seq = 1")
    raw.execute("UPDATE dashboard_reconciliations SET tenant = 'tampered'")
    raw.commit()
    raw.close()

    tampered_rec = SqliteDashboardStore(path)
    with pytest.raises(InvariantViolationError) as bad_rec:
        tampered_rec.list_reconciliations()
    assert bad_rec.value.code == "dashboard_reconciliation_corrupt"
    tampered_rec.close()
