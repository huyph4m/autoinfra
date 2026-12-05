"""The instance store contract, on both backends (in memory and sqlite)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from cyberrange.domain import DEFAULT_EPOCH, ConflictError
from cyberrange.instances import (
    EventKind,
    InMemoryInstanceStore,
    Instance,
    InstanceNotFoundError,
    InstanceStore,
    SqliteInstanceStore,
)

HASH = "sha256:" + "a" * 64


def make(n: int = 1, **over: object) -> Instance:
    data: dict[str, object] = {
        "id": f"ins_{n:06d}",
        "tenant": "tenant-a",
        "owner": "owner-1",
        "created_by": "owner-1",
        "created_at": DEFAULT_EPOCH,
        "updated_at": DEFAULT_EPOCH,
        "scenario_id": "scn_000001",
        "revision_id": "rev_000001",
        "topology_hash": HASH,
        "title": f"Lab {n}",
        "nodes": ["b", "a"],
        "reservation_id": f"res_{n:06d}",
        "request_hash": HASH,
    }
    data.update(over)
    return Instance.parse(data)


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[InstanceStore]:
    made: InstanceStore = (
        InMemoryInstanceStore()
        if request.param == "memory"
        else SqliteInstanceStore(tmp_path / "instances.db")
    )
    yield made
    made.close()


def test_add_get_list_round_trip(store: InstanceStore) -> None:
    first, second = make(1), make(2, scenario_id="scn_000002", tenant="tenant-b")
    assert store.add(first) == first and store.add(second) == second
    assert store.get(first.id) == first and first.nodes == ("a", "b")
    assert store.list(tenant="tenant-a") == (first,)
    assert store.list(tenant="tenant-a", scenario_id="scn_000002") == ()
    assert store.list(tenant="tenant-b", scenario_id="scn_000002") == (second,)
    assert store.all() == (first, second)
    assert store.find_by_reservation("res_000002") == second
    assert store.find_by_reservation("res_999999") is None


def test_a_missing_instance_is_the_one_not_found(store: InstanceStore) -> None:
    with pytest.raises(InstanceNotFoundError) as raised:
        store.get("ins_000099")
    assert raised.value.code == "instance_not_found" and raised.value.details == {}
    with pytest.raises(InstanceNotFoundError):
        store.update(make(99))


def test_an_existing_id_is_refused(store: InstanceStore) -> None:
    store.add(make(1))
    with pytest.raises(ConflictError) as raised:
        store.add(make(1, reservation_id="res_000009"))
    assert raised.value.code == "instance_exists"


def test_the_same_launch_key_returns_the_first_instance(store: InstanceStore) -> None:
    first = store.add(make(1, idempotency_key="k"))
    again = store.add(make(2, idempotency_key="k"))
    assert again == first and len(store.all()) == 1
    # another owner or tenant may use the same key
    assert store.add(make(3, idempotency_key="k", owner="owner-2")).id == "ins_000003"
    assert store.find_by_key(tenant="tenant-a", owner="owner-1", key="k") == first
    assert store.find_by_key(tenant="tenant-a", owner="nobody", key="k") is None


def test_update_keeps_identity_and_changes_the_rest(store: InstanceStore) -> None:
    original = store.add(make(1))
    changed = original.evolve(range_id="rng_000001", shared_with=("zed", "amy"))
    store.update(changed)
    assert store.get(original.id).shared_with == ("amy", "zed")
    for field, value in (("tenant", "tenant-z"), ("owner", "x"), ("reservation_id", "res_000077")):
        with pytest.raises(ConflictError) as raised:
            store.update(original.evolve(**{field: value}))
        assert raised.value.code == "instance_identity_changed"


def test_events_are_sequenced_per_instance_and_resumable(store: InstanceStore) -> None:
    store.add(make(1))
    store.add(make(2))
    for n in range(5):
        event = store.append_event(
            "ins_000001", at=DEFAULT_EPOCH, kind=EventKind.STEP, name="step", data={"n": n}
        )
        assert event.seq == n + 1
    other = store.append_event("ins_000002", at=DEFAULT_EPOCH, kind=EventKind.STATE, name="s")
    assert other.seq == 1
    assert [e.seq for e in store.events("ins_000001")] == [1, 2, 3, 4, 5]
    assert [e.seq for e in store.events("ins_000001", after=3)] == [4, 5]
    assert [e.seq for e in store.events("ins_000001", after=1, limit=2)] == [2, 3]
    assert store.events("ins_000001", after=5) == ()
    assert store.events("ins_000099") == ()


def test_sqlite_survives_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "again.db"
    one = SqliteInstanceStore(path)
    one.add(make(1))
    one.append_event("ins_000001", at=DEFAULT_EPOCH, kind=EventKind.LAUNCH, name="accepted")
    one.close()
    two = SqliteInstanceStore(path)
    assert two.get("ins_000001").title == "Lab 1"
    assert [e.name for e in two.events("ins_000001")] == ["accepted"]
    assert (
        two.append_event("ins_000001", at=DEFAULT_EPOCH, kind=EventKind.LAUNCH, name="n").seq == 2
    )
    two.close()


def test_a_tampered_sqlite_row_is_refused_not_trusted(tmp_path: Path) -> None:
    import sqlite3

    from cyberrange.domain import InvariantViolationError

    path = tmp_path / "tamper.db"
    db = SqliteInstanceStore(path)
    db.add(make(1))
    db.close()
    raw = sqlite3.connect(path)
    raw.execute("UPDATE instances SET tenant = 'tenant-z'")
    raw.commit()
    raw.close()
    reopened = SqliteInstanceStore(path)
    with pytest.raises(InvariantViolationError) as raised:
        reopened.get("ins_000001")
    assert raised.value.code == "instance_corrupt"
    reopened.close()


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_event_log_retention_is_bounded_per_instance_and_keeps_monotonic_seq(
    backend: str, tmp_path: Path
) -> None:
    from cyberrange.domain import DomainValidationError

    for invalid in (0, -5):
        with pytest.raises(DomainValidationError) as bad:
            if backend == "memory":
                InMemoryInstanceStore(max_events=invalid)
            else:
                SqliteInstanceStore(tmp_path / f"bad-{invalid}.db", max_events=invalid)
        assert bad.value.code == "invalid_max_events"

    capped: InstanceStore = (
        InMemoryInstanceStore(max_events=4)
        if backend == "memory"
        else SqliteInstanceStore(tmp_path / "bounded.db", max_events=4)
    )
    try:
        capped.add(make(1))
        capped.add(make(2))
        for n in range(1, 4):
            capped.append_event(
                "ins_000002", at=DEFAULT_EPOCH, kind=EventKind.STEP, name=f"other-{n}"
            )
        for n in range(1, 10):
            ev = capped.append_event(
                "ins_000001", at=DEFAULT_EPOCH, kind=EventKind.STEP, name=f"step-{n}"
            )
            assert ev.seq == n

        kept = capped.events("ins_000001", limit=100)
        assert [e.seq for e in kept] == [6, 7, 8, 9]
        assert [e.name for e in kept] == ["step-6", "step-7", "step-8", "step-9"]
        assert [e.seq for e in capped.events("ins_000001", after=7)] == [8, 9]
        assert capped.events("ins_000001", after=9) == ()
        # Evicting on ins_000001 never drops another instance's event log.
        assert [e.seq for e in capped.events("ins_000002")] == [1, 2, 3]
    finally:
        capped.close()

    if backend == "sqlite":
        reopened = SqliteInstanceStore(tmp_path / "bounded.db", max_events=4)
        try:
            nxt = reopened.append_event(
                "ins_000001", at=DEFAULT_EPOCH, kind=EventKind.STEP, name="step-10"
            )
            assert nxt.seq == 10
            assert [e.seq for e in reopened.events("ins_000001", limit=100)] == [7, 8, 9, 10]
        finally:
            reopened.close()
