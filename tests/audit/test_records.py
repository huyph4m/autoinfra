"""The record model, chain-hash function, and the pure chain verifier."""

from __future__ import annotations

import pydantic
import pytest
from tests.audit.conftest import make_event

from cyberrange.audit import (
    GENESIS_HASH,
    AuditRecord,
    compute_record_hash,
    verify_records,
)
from cyberrange.domain import FixedClock, ImmutableError, SequentialIdFactory


def _chain(n: int) -> list[AuditRecord]:
    clock, ids = FixedClock(), SequentialIdFactory()
    records: list[AuditRecord] = []
    previous = GENESIS_HASH
    for i in range(1, n + 1):
        event = make_event(clock, ids)
        record = AuditRecord.create(sequence=i, previous_hash=previous, event=event)
        records.append(record)
        previous = record.record_hash
    return records


def test_compute_record_hash_is_deterministic_and_content_bound() -> None:
    clock, ids = FixedClock(), SequentialIdFactory()
    event = make_event(clock, ids)
    h1 = compute_record_hash(1, GENESIS_HASH, event)
    assert h1 == compute_record_hash(1, GENESIS_HASH, event)
    assert h1.startswith("sha256:")
    # Any change to sequence, previous hash, or event changes the record hash.
    assert compute_record_hash(2, GENESIS_HASH, event) != h1
    assert compute_record_hash(1, "sha256:" + "1" * 64, event) != h1
    other = make_event(clock, ids, actor="mallory")
    assert compute_record_hash(1, GENESIS_HASH, other) != h1


def test_record_is_immutable() -> None:
    record = _chain(1)[0]
    with pytest.raises(pydantic.ValidationError):
        record.sequence = 99  # type: ignore[misc]
    with pytest.raises(pydantic.ValidationError):
        record.event.actor = "x"  # type: ignore[misc]
    with pytest.raises(ImmutableError):
        record.event.details["extra"] = 1  # type: ignore[index]


def test_record_expected_hash_matches_created_hash() -> None:
    record = _chain(1)[0]
    assert record.record_hash == record.expected_hash


def test_verify_records_accepts_a_valid_chain() -> None:
    result = verify_records(_chain(6))
    assert result.ok
    assert result.first_bad_sequence is None
    assert result.checked == 6
    assert result.head_hash == _chain_head(6)


def _chain_head(n: int) -> str:
    return _chain(n)[-1].record_hash


def test_empty_chain_verifies_to_genesis() -> None:
    result = verify_records([])
    assert result.ok
    assert result.checked == 0
    assert result.head_hash == GENESIS_HASH


def test_verify_detects_a_modified_record() -> None:
    records = _chain(5)
    clock, ids = FixedClock(), SequentialIdFactory()
    tampered = records[2].evolve(event=make_event(clock, ids, actor="mallory"))
    records[2] = tampered  # record_hash now disagrees with the new content
    result = verify_records(records)
    assert not result.ok
    assert result.first_bad_sequence == 3
    assert result.code == "chain_hash_mismatch"


def test_verify_detects_a_broken_link() -> None:
    records = _chain(4)
    # Re-create record 3 with a correct self-hash but a wrong previous_hash.
    bad = AuditRecord.create(sequence=3, previous_hash="sha256:" + "a" * 64, event=records[2].event)
    records[2] = bad
    result = verify_records(records)
    assert not result.ok
    assert result.first_bad_sequence == 3
    assert result.code == "chain_link_broken"


def test_verify_detects_a_gap_from_deletion() -> None:
    records = _chain(5)
    del records[2]  # drop sequence 3
    result = verify_records(records)
    assert not result.ok
    assert result.first_bad_sequence == 4
    assert result.code == "chain_sequence_gap"


def test_verify_detects_reordering() -> None:
    records = _chain(5)
    records[1], records[3] = records[3], records[1]  # swap sequences 2 and 4
    result = verify_records(records)
    assert not result.ok
    assert result.code == "chain_sequence_gap"
    assert result.first_bad_sequence == 4


def test_verify_honours_expected_head_and_count() -> None:
    records = _chain(3)
    good = verify_records(records, expected_head=records[-1].record_hash, expected_count=3)
    assert good.ok
    assert verify_records(records, expected_count=99).code == "chain_count_mismatch"
    assert verify_records(records, expected_head="sha256:" + "b" * 64).code == "chain_head_mismatch"
