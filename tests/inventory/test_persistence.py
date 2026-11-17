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
            txn.put_allocation(clone)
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
        txn.put_reservation(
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
        txn.put_reservation(twin)
    assert err.value.code == "idempotency_key_taken"
