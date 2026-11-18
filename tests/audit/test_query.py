"""Query filters and tenant scoping (acceptance 4)."""

from __future__ import annotations

from collections.abc import Callable

from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent


def test_filters_combine_and_results_stay_in_sequence_order(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    store.append(events(action="reservation.create", correlation_id="cor_000001"))
    store.append(events(action="reservation.release", correlation_id="cor_000001"))
    store.append(events(action="reservation.create", correlation_id="cor_000002"))
    store.append(events(action="run.start", correlation_id="cor_000001", actor="bob"))

    by_corr = store.query(correlation_id="cor_000001")
    assert [r.sequence for r in by_corr] == [1, 2, 4]

    by_action = store.query(action="reservation.create")
    assert [r.event.action for r in by_action] == ["reservation.create", "reservation.create"]

    combined = store.query(correlation_id="cor_000001", action="reservation.create")
    assert [r.sequence for r in combined] == [1]

    by_actor = store.query(actor="bob")
    assert [r.sequence for r in by_actor] == [4]


def test_subject_filter(store: AuditStore, events: Callable[..., AuditEvent]) -> None:
    store.append(events(subject_type="range", subject_id="rng_1"))
    store.append(events(subject_type="range", subject_id="rng_2"))
    store.append(events(subject_type="reservation", subject_id="rng_1"))

    assert len(store.query(subject_type="range")) == 2
    assert len(store.query(subject_id="rng_1")) == 2
    got = store.query(subject_type="range", subject_id="rng_1")
    assert [r.sequence for r in got] == [1]


def test_query_is_tenant_scoped_and_never_leaks_another_tenant(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    store.append(events(tenant="acme", action="reservation.create"))
    store.append(events(tenant="globex", action="reservation.create"))
    store.append(events(tenant="acme", action="run.start"))
    store.append(events(tenant=None, action="adapter.register"))  # platform-scoped

    acme = store.query(tenant="acme")
    assert {r.event.tenant for r in acme} == {"acme"}
    assert [r.sequence for r in acme] == [1, 3]

    globex = store.query(tenant="globex")
    assert all(r.event.tenant == "globex" for r in globex)
    assert [r.sequence for r in globex] == [2]

    # A tenant filter never returns platform-scoped (tenant=None) events either.
    assert all(r.event.tenant is not None for r in acme)
    # Narrowing by action stays within the tenant.
    assert [r.sequence for r in store.query(tenant="acme", action="reservation.create")] == [1]


def test_time_range_filter(store: AuditStore, events: Callable[..., AuditEvent]) -> None:
    recs = [store.append(events(advance=10)) for _ in range(5)]
    times = [r.event.timestamp for r in recs]

    within = store.query(start=times[1], end=times[4])  # [t1, t4): seq 2,3,4
    assert [r.sequence for r in within] == [2, 3, 4]

    assert [r.sequence for r in store.query(start=times[3])] == [4, 5]
    assert [r.sequence for r in store.query(end=times[1])] == [1]


def test_empty_query_returns_everything(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    for _ in range(3):
        store.append(events())
    assert len(store.query()) == 3
