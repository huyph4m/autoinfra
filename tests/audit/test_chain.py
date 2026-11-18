"""Append semantics, ordering, lookups, and durability across reopen.

Covers acceptance 1 (events returned in order with a valid chain; both stores pass the
same suite) and acceptance 3 (sqlite survives close/reopen and continues the sequence).
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import pairwise

import pytest
from tests.audit.conftest import Harness

from cyberrange.audit import GENESIS_HASH
from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent, AuditSink, NotFoundError


def test_store_is_a_drop_in_audit_sink(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    # It satisfies the domain AuditSink protocol and emit() accepts events like any sink.
    assert isinstance(store, AuditSink)
    store.emit(events())
    store.emit(events())
    assert store.count() == 2
    assert store.verify_chain().ok


def test_appended_events_returned_in_order_with_valid_chain(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    emitted = [store.append(events()).event for _ in range(8)]
    records = store.records()
    assert [r.sequence for r in records] == list(range(1, 9))
    assert [r.event for r in records] == emitted  # emission order preserved
    assert records[0].previous_hash == GENESIS_HASH
    for earlier, later in pairwise(records):
        assert later.previous_hash == earlier.record_hash
    result = store.verify_chain()
    assert result.ok
    assert result.checked == 8
    assert store.head_hash() == records[-1].record_hash


def test_append_returns_the_stored_record(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    record = store.append(events())
    assert record.sequence == 1
    assert store.get(1) == record


def test_get_unknown_sequence_raises(store: AuditStore, events: Callable[..., AuditEvent]) -> None:
    store.append(events())
    with pytest.raises(NotFoundError) as excinfo:
        store.get(99)
    assert excinfo.value.code == "audit_record_not_found"
    with pytest.raises(NotFoundError):
        store.get(0)


def test_head_hash_of_empty_store_is_genesis(store: AuditStore) -> None:
    assert store.count() == 0
    assert store.head_hash() == GENESIS_HASH
    assert store.verify_chain().ok


def test_sqlite_survives_reopen_and_continues_sequence(
    store_harness: Harness, events: Callable[..., AuditEvent]
) -> None:
    if not store_harness.supports_durability:
        pytest.skip("in-memory store has no durable form")
    for _ in range(4):
        store_harness.store.append(events())
    head_before = store_harness.store.head_hash()

    reopened = store_harness.reopen()
    assert reopened.count() == 4
    assert reopened.head_hash() == head_before
    assert reopened.verify_chain().ok

    nxt = reopened.append(events())
    assert nxt.sequence == 5
    assert nxt.previous_hash == head_before
    assert reopened.verify_chain().ok
