"""Tamper detection and the absence of any update/delete API (acceptance 2).

The sqlite store carries triggers that abort any UPDATE or DELETE, so tampering is only
possible by dropping those triggers and editing the file directly (the harness does this
to simulate an attacker with file access). ``verify_chain`` must then fail and name the
first bad sequence number for a modified field, a removed row, or two swapped rows.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pytest
from tests.audit.conftest import Harness

from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent


@pytest.fixture
def sqlite_harness(store_harness: Harness, events: Callable[..., AuditEvent]) -> Harness:
    if not store_harness.supports_durability:
        pytest.skip("tamper tests target the sqlite store")
    for _ in range(5):
        store_harness.store.append(events())
    assert store_harness.store.verify_chain().ok
    return store_harness


def test_no_update_or_delete_method_on_the_store(store: AuditStore) -> None:
    for forbidden in ("update", "delete", "remove", "set"):
        assert not hasattr(store, forbidden)


def test_triggers_block_update_and_delete(sqlite_harness: Harness) -> None:
    db = sqlite_harness.store._db  # type: ignore[attr-defined]
    with pytest.raises(sqlite3.IntegrityError, match="audit_append_only"):
        db.execute("UPDATE audit_records SET actor = 'x' WHERE sequence = 2")
    with pytest.raises(sqlite3.IntegrityError, match="audit_append_only"):
        db.execute("DELETE FROM audit_records WHERE sequence = 2")
    assert sqlite_harness.store.verify_chain().ok


def test_modifying_a_field_is_detected(sqlite_harness: Harness) -> None:
    sqlite_harness.raw_execute(
        "UPDATE audit_records SET document = replace(document, 'alice', 'mallory'), "
        "actor = 'mallory' WHERE sequence = 3"
    )
    result = sqlite_harness.store.verify_chain()
    assert not result.ok
    assert result.first_bad_sequence == 3
    assert result.code == "chain_hash_mismatch"


def test_modifying_only_the_hash_column_is_detected(sqlite_harness: Harness) -> None:
    sqlite_harness.raw_execute(
        "UPDATE audit_records SET record_hash = ? WHERE sequence = 2",
        ("sha256:" + "a" * 64,),
    )
    result = sqlite_harness.store.verify_chain()
    assert not result.ok
    assert result.first_bad_sequence == 2


def test_corrupting_an_indexed_column_is_detected(sqlite_harness: Harness) -> None:
    # Change the indexed tenant column without touching the event document: the load-time
    # cross-check catches the divergence and verify names that sequence.
    sqlite_harness.raw_execute("UPDATE audit_records SET tenant = 'evil' WHERE sequence = 4")
    result = sqlite_harness.store.verify_chain()
    assert not result.ok
    assert result.first_bad_sequence == 4
    assert result.code == "audit_record_corrupt"


def test_removing_a_row_is_detected(sqlite_harness: Harness) -> None:
    sqlite_harness.raw_execute("DELETE FROM audit_records WHERE sequence = 3")
    result = sqlite_harness.store.verify_chain()
    assert not result.ok
    assert result.first_bad_sequence == 4
    assert result.code == "chain_sequence_gap"


def test_swapping_two_rows_is_detected(sqlite_harness: Harness) -> None:
    rows = {r[0]: r for r in sqlite_harness.raw_rows()}
    doc2, sub2 = rows[2][1], rows[2][2]
    doc4, sub4 = rows[4][1], rows[4][2]
    sqlite_harness.raw_execute(
        "UPDATE audit_records SET document = ?, subject_id = ? WHERE sequence = 2",
        (doc4, sub4),
    )
    sqlite_harness.raw_execute(
        "UPDATE audit_records SET document = ?, subject_id = ? WHERE sequence = 4",
        (doc2, sub2),
    )
    result = sqlite_harness.store.verify_chain()
    assert not result.ok
    assert result.first_bad_sequence == 2
