"""The stored, hash-chained audit record and chain verification (plan §9, §3, §11).

Every event appended to an :class:`~cyberrange.audit.store.AuditStore` is wrapped in an
:class:`AuditRecord` carrying a monotonically increasing ``sequence`` (starting at 1), the
``previous_hash`` of the record before it (the fixed :data:`GENESIS_HASH` for the first),
and its own ``record_hash``. The record hash commits to the sequence, the previous hash
and the whole event, so the records form a tamper-evident chain: changing any field,
reordering two records, or removing a record from the middle breaks the chain and
:func:`verify_records` reports the first bad sequence number.

One thing a self-contained chain cannot catch is truncation of its **tail**: dropping the
last record (or several) leaves a shorter chain that is still internally consistent, as
does a wholesale re-chain by someone who can rewrite every record. To detect that, pass an
external anchor — the ``expected_head`` and ``expected_count`` recorded out of band (e.g.
from a prior export) — to :func:`verify_records`; it then also checks the chain's actual
head and length against the anchor.

There is deliberately no API to update or delete a record; the chain is append-only.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, ClassVar

from pydantic import Field

from cyberrange.domain import (
    MAX_SAFE_INTEGER,
    AuditEvent,
    ContentHash,
    DomainModel,
    canonical_hash,
)

GENESIS_HASH: ContentHash = "sha256:" + "0" * 64
"""The ``previous_hash`` of the first record: a well-formed digest of all zeros."""

Sequence1 = Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
"""A 1-based, JavaScript-safe sequence number."""


def compute_record_hash(sequence: int, previous_hash: str, event: AuditEvent) -> str:
    """The canonical chain hash of a record's content.

    Computed over exactly ``sequence``, ``previous_hash`` and ``event`` (never the record
    hash itself), so creation and verification agree byte for byte regardless of how the
    record is serialised.
    """
    return canonical_hash({"event": event, "previous_hash": previous_hash, "sequence": sequence})


class AuditRecord(DomainModel):
    """An :class:`AuditEvent` pinned into the hash chain at a sequence number."""

    # ``record_hash`` is derived from the other fields, so it is not part of the content
    # hash of the record (otherwise hashing would be self-referential).
    hash_exclude: ClassVar[frozenset[str]] = frozenset({"record_hash"})

    sequence: Sequence1
    previous_hash: ContentHash
    record_hash: ContentHash
    event: AuditEvent

    @classmethod
    def create(cls, *, sequence: int, previous_hash: str, event: AuditEvent) -> AuditRecord:
        """Build a record, computing its ``record_hash`` from the content."""
        return cls(
            sequence=sequence,
            previous_hash=previous_hash,
            record_hash=compute_record_hash(sequence, previous_hash, event),
            event=event,
        )

    @property
    def expected_hash(self) -> str:
        """What ``record_hash`` should be, recomputed from the content."""
        return compute_record_hash(self.sequence, self.previous_hash, self.event)


class ChainVerification(DomainModel):
    """The outcome of verifying a chain of records.

    ``ok`` is true only for a gap-free, correctly linked chain. Otherwise
    ``first_bad_sequence`` names the first record that fails a check, with a stable
    ``code`` and a human ``reason``.
    """

    ok: bool
    checked: int
    head_hash: ContentHash
    first_bad_sequence: int | None = None
    code: str | None = None
    reason: str | None = None


def _failure(
    *, checked: int, head_hash: str, sequence: int, code: str, reason: str
) -> ChainVerification:
    return ChainVerification(
        ok=False,
        checked=checked,
        head_hash=head_hash,
        first_bad_sequence=sequence,
        code=code,
        reason=reason,
    )


def verify_records(
    records: Sequence[AuditRecord],
    *,
    genesis: str = GENESIS_HASH,
    start_sequence: int = 1,
    expected_head: str | None = None,
    expected_count: int | None = None,
) -> ChainVerification:
    """Verify an ordered sequence of records forms an intact chain.

    Checks, in order, for each record: the sequence is exactly one more than the previous
    (gap-free, no reordering), the ``previous_hash`` links to the prior record's
    ``record_hash`` (``genesis`` for the first), and the ``record_hash`` matches the
    content. When given, ``expected_head`` must equal the last record's hash and
    ``expected_count`` the number of records (used when verifying an export).
    """
    previous = genesis
    expected_sequence = start_sequence
    checked = 0
    for record in records:
        if record.sequence != expected_sequence:
            return _failure(
                checked=checked,
                head_hash=previous,
                sequence=record.sequence,
                code="chain_sequence_gap",
                reason=(
                    f"expected sequence {expected_sequence}, found {record.sequence}: "
                    "a record was removed, reordered, or inserted"
                ),
            )
        if record.previous_hash != previous:
            return _failure(
                checked=checked,
                head_hash=previous,
                sequence=record.sequence,
                code="chain_link_broken",
                reason=(f"record {record.sequence} does not link to the previous record's hash"),
            )
        if record.record_hash != record.expected_hash:
            return _failure(
                checked=checked,
                head_hash=previous,
                sequence=record.sequence,
                code="chain_hash_mismatch",
                reason=f"record {record.sequence} content does not match its stored hash",
            )
        previous = record.record_hash
        expected_sequence += 1
        checked += 1

    if expected_count is not None and checked != expected_count:
        return _failure(
            checked=checked,
            head_hash=previous,
            sequence=start_sequence + checked,
            code="chain_count_mismatch",
            reason=f"expected {expected_count} records, verified {checked}",
        )
    if expected_head is not None and previous != expected_head:
        return _failure(
            checked=checked,
            head_hash=previous,
            sequence=start_sequence + max(checked - 1, 0),
            code="chain_head_mismatch",
            reason="the chain head does not match the recorded digest",
        )
    return ChainVerification(ok=True, checked=checked, head_hash=previous)
