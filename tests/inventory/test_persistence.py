"""AC7: reservations and allocations survive a sqlite reopen; store integrity guards."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import (
    ConflictError,
    FixedClock,
    IdempotencyConflictError,
    InvariantViolationError,
    SequentialIdFactory,
)
from cyberrange.inventory import (
    InMemoryInventoryStore,
    InventoryStore,
    InventoryTransaction,
    ReservationState,
    SqliteInventoryStore,
)

from .conftest import BASE, StoreFactory, build_env, request, window

LAB_24 = {"kind": "subnet", "purpose": "lan", "plane": "lab_data", "prefix_length": 24}
DUT_1 = {"kind": "physical_dut", "resource_id": "dut-1"}


def test_reservations_and_allocations_survive_reopen(tmp_path: Path) -> None:
    path = tmp_path / "inventory.db"
    clock = FixedClock()
    ids = SequentialIdFactory()
    store = SqliteInventoryStore(path)
    env = build_env(store, clock=clock, ids=ids)
    req = request(
        resources=[DUT_1],
        compute={"vcpu": 10},
        allocations=[LAB_24, {"kind": "vlan", "purpose": "seg"}],
        idempotency_key="persist-1",
    )
    first = env.reservations.reserve(req, actor="a")
    released = env.reservations.reserve(request(window=window(10, 12)), actor="a").record
    env.reservations.release(released.id, actor="a")
    store.close()

    reopened = SqliteInventoryStore(path)
    try:
        env2 = build_env(reopened, clock=clock, ids=ids)
        assert env2.reservations.get(first.record.id) == first.record
        assert env2.reservations.allocations(first.record.id) == first.allocations
        assert env2.reservations.get(released.id).state is ReservationState.RELEASED
        # the idempotent replay still finds it, and a changed payload is still refused
        replay = env2.reservations.reserve(req, actor="a")
        assert replay.created is False and replay.record == first.record
        with pytest.raises(IdempotencyConflictError):
            env2.reservations.reserve(req.evolve(compute={"vcpu": 1}), actor="a")
        # locks, capacity and allocations are still enforced after reopen
        with pytest.raises(ConflictError) as err:
            env2.reservations.reserve(request(resources=[DUT_1]), actor="b")
        assert err.value.details["holder"] == first.record.id
        with pytest.raises(ConflictError) as err:
            env2.reservations.reserve(request(compute={"vcpu": 7}), actor="b")
        assert err.value.code == "capacity_exceeded"
        other = env2.reservations.reserve(
            request(tenant="tenant-b", allocations=[LAB_24]), actor="b"
        )
        assert other.allocations[0].value == "10.0.1.0/24"
        # release after reopen frees what was recorded before it
        env2.reservations.release(first.record.id, actor="a")
        assert env2.reservations.allocations(first.record.id) == ()
    finally:
        reopened.close()

    third = SqliteInventoryStore(path)
    try:
        env3 = build_env(third, clock=clock, ids=ids)
        assert env3.reservations.get(first.record.id).state is ReservationState.RELEASED
        assert len(env3.allocations.list(include_released=True)) == 3
        env3.clock.set(BASE + timedelta(hours=5))
        assert [r.tenant for r in env3.reservations.expire_due()] == ["tenant-b"]
    finally:
        third.close()


def test_tampered_rows_are_reported_not_trusted(tmp_path: Path) -> None:
    path = tmp_path / "inventory.db"
    store = SqliteInventoryStore(path)
    env = build_env(store)
    rec = env.reservations.reserve(request(allocations=[LAB_24]), actor="a").record
    store.close()
    raw = sqlite3.connect(path)
    raw.execute("UPDATE inventory_reservations SET state = 'released' WHERE id = ?", (rec.id,))
    raw.execute("UPDATE inventory_allocations SET value = '10.0.9.0/24'")
    raw.commit()
    raw.close()
    reopened = SqliteInventoryStore(path)
    try:
        env2 = build_env(reopened)
        with pytest.raises(InvariantViolationError) as err:
            env2.reservations.get(rec.id)
        assert err.value.code == "reservation_corrupt"
        with pytest.raises(InvariantViolationError) as err:
            env2.allocations.list()
        assert err.value.code == "allocation_corrupt"
    finally:
        reopened.close()


def test_schema_rejects_duplicate_live_values(tmp_path: Path) -> None:
    store = SqliteInventoryStore(tmp_path / "inventory.db")
    try:
        env = build_env(store)
        rid = env.reservations.reserve(request(allocations=[LAB_24]), actor="a").record.id
        (alloc,) = env.allocations.list(reservation_id=rid)
        clone = alloc.evolve(id="alc_clone1", purpose="other")
        with pytest.raises(ConflictError) as err, store.transaction() as txn:
            txn.insert_allocation(clone)
        assert err.value.code == "allocation_value_taken"
    finally:
        store.close()


def test_transaction_rolls_back_on_error(store_factory: StoreFactory) -> None:
    store = store_factory()
    env = build_env(store)
    rec = env.reservations.reserve(request(), actor="a").record

    class Boom(Exception):
        pass

    with pytest.raises(Boom), store.transaction() as txn:
        txn.update_reservation(
            rec.evolve(
                state=ReservationState.RELEASED,
                closed_at=env.clock.now(),
                close_reason="x",
            )
        )
        raise Boom
    assert env.reservations.get(rec.id).is_held


def test_stores_satisfy_protocols(tmp_path: Path) -> None:
    sqlite_store = SqliteInventoryStore(tmp_path / "inventory.db")
    try:
        for store in (InMemoryInventoryStore(), sqlite_store):
            assert isinstance(store, InventoryStore)
            with store.transaction() as txn:
                assert isinstance(txn, InventoryTransaction)
    finally:
        sqlite_store.close()


def test_in_memory_store_enforces_unique_idempotency_key(store_factory: StoreFactory) -> None:
    store = store_factory()
    env = build_env(store)
    rec = env.reservations.reserve(request(idempotency_key="k1"), actor="a").record
    twin = rec.evolve(reservation=rec.reservation.evolve(id="res_twin1"))
    with pytest.raises(ConflictError) as err, store.transaction() as txn:
        txn.insert_reservation(twin)
    assert err.value.code == "idempotency_key_taken"


def test_create_with_colliding_id_is_refused_and_leaves_the_first_intact(tmp_path: Path) -> None:
    # Finding 1: two stores on one file, each with its own SequentialIdFactory, both mint
    # res_000001. The second create must fail cleanly rather than overwrite the first.
    path = tmp_path / "inventory.db"
    s1 = SqliteInventoryStore(path)
    s2 = SqliteInventoryStore(path)
    try:
        e1 = build_env(s1, ids=SequentialIdFactory())
        e2 = build_env(s2, ids=SequentialIdFactory())
        first = e1.reservations.reserve(
            request(
                resources=[DUT_1],
                allocations=[LAB_24, {"kind": "vlan", "purpose": "seg"}],
            ),
            actor="a",
        ).record
        assert first.id == "res_000001"

        dut_2 = {"kind": "physical_dut", "resource_id": "dut-2"}
        with pytest.raises(ConflictError) as err:
            e2.reservations.reserve(
                request(tenant="tenant-b", owner="bob", window=window(10, 12), resources=[dut_2]),
                actor="b",
            )
        assert err.value.code == "id_collision"

        # the first reservation, its lock and both allocations are untouched
        reread = e1.reservations.get(first.id)
        assert reread == first
        assert reread.tenant == "tenant-a"
        assert [lock.resource_id for lock in reread.reservation.locks] == ["dut-1"]
        allocs = e1.reservations.allocations(first.id)
        assert len(allocs) == 2 and {a.reservation_id for a in allocs} == {first.id}
        # dut-2 was never locked by the failed create, so it is still reservable
        e1.reservations.reserve(request(window=window(10, 12), resources=[dut_2]), actor="c")
    finally:
        s1.close()
        s2.close()


def test_insert_refuses_existing_id_and_update_requires_a_matching_row(
    store_factory: StoreFactory,
) -> None:
    store = store_factory()
    env = build_env(store)
    rec = env.reservations.reserve(request(allocations=[LAB_24]), actor="a").record
    (alloc,) = env.allocations.list(reservation_id=rec.id)

    # re-inserting an existing id is a conflict, never an upsert
    with pytest.raises(ConflictError) as err, store.transaction() as txn:
        txn.insert_reservation(rec)
    assert err.value.code == "id_collision"
    with pytest.raises(ConflictError) as err, store.transaction() as txn:
        txn.insert_allocation(alloc)
    assert err.value.code == "id_collision"

    # updating a row that does not exist fails closed
    ghost = rec.evolve(reservation=rec.reservation.evolve(id="res_ghost1"))
    with pytest.raises(InvariantViolationError) as err, store.transaction() as txn:
        txn.update_reservation(ghost)
    assert err.value.code == "update_missing"

    # an update may not change the tenant or site of a recorded reservation
    moved = rec.evolve(reservation=rec.reservation.evolve(tenant="tenant-b"))
    with pytest.raises(InvariantViolationError) as err, store.transaction() as txn:
        txn.update_reservation(moved)
    assert err.value.code == "immutable_identity"

    # nothing above changed the stored record
    assert env.reservations.get(rec.id) == rec
