"""Query filters and tenant scoping (acceptance 4)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent, AuditOutcome, FixedClock, SequentialIdFactory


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


# Times within one second, deliberately mixing zero-microsecond and sub-second values:
# the fixed-width stored timestamp must compare lexically the same way real datetimes do,
# so both stores agree and no whole-second event is dropped.
_SUBSECOND_TIMES = [
    datetime(2026, 3, 1, 12, 0, 0, 0, tzinfo=UTC),  # seq 1, microseconds == 0
    datetime(2026, 3, 1, 12, 0, 0, 123456, tzinfo=UTC),  # seq 2
    datetime(2026, 3, 1, 12, 0, 0, 500000, tzinfo=UTC),  # seq 3
    datetime(2026, 3, 1, 12, 0, 1, 0, tzinfo=UTC),  # seq 4, next second, micro == 0
    datetime(2026, 3, 1, 12, 0, 1, 250000, tzinfo=UTC),  # seq 5
]


def _append_at(store: AuditStore, when: datetime, ids: SequentialIdFactory) -> None:
    clock = FixedClock()
    clock.set(when)
    store.append(
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="a",
            action="x.y",
            subject_type="s",
            subject_id=ids.new_id("res"),
            tenant="acme",
            correlation_id="cor_000001",
            outcome=AuditOutcome.SUCCESS,
            details={},
        )
    )


def test_time_range_filter_handles_subsecond_and_zero_microsecond_events(
    store: AuditStore,
) -> None:
    ids = SequentialIdFactory()
    for when in _SUBSECOND_TIMES:
        _append_at(store, when, ids)

    # A bound that falls inside the first second must keep the zero-microsecond seq 1.
    end_mid_first = datetime(2026, 3, 1, 12, 0, 0, 500000, tzinfo=UTC)
    assert [r.sequence for r in store.query(end=end_mid_first)] == [1, 2]

    # Half-open [start, end): start inclusive, end exclusive, both sub-second.
    got = store.query(
        start=datetime(2026, 3, 1, 12, 0, 0, 123456, tzinfo=UTC),
        end=datetime(2026, 3, 1, 12, 0, 1, 250000, tzinfo=UTC),
    )
    assert [r.sequence for r in got] == [2, 3, 4]

    # The whole-second boundary must include the next-second zero-microsecond seq 4.
    assert [r.sequence for r in store.query(start=_SUBSECOND_TIMES[3])] == [4, 5]

    # A bound given in another timezone is converted, not compared as text.
    tz5 = timezone(timedelta(hours=5))
    assert [r.sequence for r in store.query(start=_SUBSECOND_TIMES[2].astimezone(tz5))] == [3, 4, 5]
