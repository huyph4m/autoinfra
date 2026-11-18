"""Tail truncation and the external anchor (finding 2).

A self-contained hash chain cannot distinguish a truncated tail from a chain that simply
ended earlier, so ``verify_chain``/``verify_export`` pass after the last record(s) are
dropped — unless the caller supplies an external anchor (a head hash and count recorded
out of band from a prior export). These tests pin both the limit and the defence.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from tests.audit.conftest import Harness

from cyberrange.audit import InMemoryAuditStore, build_digest, parse_jsonl, verify_export
from cyberrange.audit.export import _digest_line
from cyberrange.audit.records import AuditRecord
from cyberrange.domain import AuditEvent


def _fill(store: object, events: Callable[..., AuditEvent], n: int = 5) -> None:
    for _ in range(n):
        store.append(events())  # type: ignore[attr-defined]


def test_tail_truncation_passes_without_anchor_but_fails_with_one(
    store_harness: Harness, events: Callable[..., AuditEvent]
) -> None:
    if not store_harness.supports_durability:
        pytest.skip("tail truncation is simulated against the sqlite table")
    store = store_harness.store
    _fill(store, events, 5)
    anchored_head = store.head_hash()
    anchored_count = store.count()
    # The anchor matches the whole chain before any tampering.
    assert store.verify_chain(expected_head=anchored_head, expected_count=anchored_count).ok

    store_harness.raw_execute("DELETE FROM audit_records WHERE sequence = 5")

    # Without the anchor, a truncated tail still looks like a valid, shorter chain.
    assert store_harness.store.verify_chain().ok
    assert store_harness.store.count() == 4

    # With the anchor, the missing tail is caught.
    anchored = store_harness.store.verify_chain(
        expected_head=anchored_head, expected_count=anchored_count
    )
    assert not anchored.ok
    assert anchored.code in {"chain_count_mismatch", "chain_head_mismatch"}

    # Count alone, or head alone, each catch it.
    assert not store_harness.store.verify_chain(expected_count=anchored_count).ok
    assert not store_harness.store.verify_chain(expected_head=anchored_head).ok


def test_export_tail_truncation_with_redigest_needs_the_anchor() -> None:
    store = InMemoryAuditStore()
    clock_events = _StubEvents()
    _fill(store, clock_events.make, 5)
    anchored_head = store.head_hash()
    anchored_count = store.count()

    lines = store.export_jsonl().strip().splitlines()
    kept = lines[:-1][:-1]  # drop the digest line, then drop the last record line
    kept_records = [AuditRecord.from_json(line) for line in kept]
    forged = "\n".join(kept) + "\n" + _digest_line(build_digest(kept_records)) + "\n"

    # Re-digested truncation is internally consistent: it passes on its own.
    assert verify_export(forged).ok
    # The external anchor exposes it.
    anchored = verify_export(forged, expected_head=anchored_head, expected_count=anchored_count)
    assert not anchored.ok
    assert anchored.code in {"chain_count_mismatch", "chain_head_mismatch"}

    # A faithful export still verifies against the same anchor.
    good = store.export_jsonl()
    assert verify_export(good, expected_head=anchored_head, expected_count=anchored_count).ok


def test_anchor_mismatch_on_an_intact_chain_is_reported() -> None:
    store = InMemoryAuditStore()
    stub = _StubEvents()
    _fill(store, stub.make, 3)
    # A wrong anchor head (e.g. from a different chain) fails even though the chain is fine.
    result = store.verify_chain(expected_head="sha256:" + "c" * 64, expected_count=3)
    assert not result.ok
    assert result.code == "chain_head_mismatch"


def test_mid_chain_deletion_still_fails_without_an_anchor(
    store_harness: Harness, events: Callable[..., AuditEvent]
) -> None:
    # The anchor is only needed for the tail; mid-chain removal is caught regardless.
    if not store_harness.supports_durability:
        pytest.skip("simulated against the sqlite table")
    _fill(store_harness.store, events, 5)
    store_harness.raw_execute("DELETE FROM audit_records WHERE sequence = 3")
    result = store_harness.store.verify_chain()
    assert not result.ok
    assert result.code == "chain_sequence_gap"


class _StubEvents:
    """A tiny deterministic event source for the in-memory export tests."""

    def __init__(self) -> None:
        from cyberrange.domain import FixedClock, SequentialIdFactory

        self._clock = FixedClock()
        self._ids = SequentialIdFactory()

    def make(self) -> AuditEvent:
        from cyberrange.domain import AuditOutcome

        self._clock.advance(1)
        return AuditEvent.new(
            clock=self._clock,
            ids=self._ids,
            actor="alice",
            action="reservation.create",
            subject_type="reservation",
            subject_id=self._ids.new_id("res"),
            tenant="acme",
            correlation_id="cor_000001",
            outcome=AuditOutcome.SUCCESS,
            details={},
        )


def test_parse_then_verify_export_anchor_roundtrip() -> None:
    store = InMemoryAuditStore()
    stub = _StubEvents()
    _fill(store, stub.make, 4)
    text = store.export_jsonl()
    records, digest = parse_jsonl(text)
    assert digest.head_hash == store.head_hash()
    assert len(records) == store.count()
