"""JSON Lines export of the audit chain for the organisation audit platform (plan §9).

The export is one JSON object per line: every :class:`AuditRecord` in sequence order,
then a single trailing :class:`ChainDigest` line summarising the chain (count, first and
last sequence, genesis and head hashes). The head hash transitively commits to every
record, so it is the chain's digest.

What verification catches, and what it does not: re-importing an export and verifying it
detects any edit to a record line, a reordering, and the removal of any record *except the
tail*. Dropping the last line(s) and recomputing the trailing digest, or a wholesale
re-chain, produces a shorter export that is internally consistent and so passes — the
trailing digest is computed from the same lines it summarises, so it cannot witness what
was removed. The defence is an **external anchor**: the audit platform keeps the head hash
and count from a previous export out of band, and passes them back as ``expected_head`` /
``expected_count`` to :func:`verify_export` (or :meth:`AuditStore.verify_chain`); a
truncated tail then no longer matches the anchored head and verification fails.

Export never emits an ``update`` or ``delete``; it is a faithful, verifiable copy.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

import pydantic

from cyberrange.audit.records import (
    GENESIS_HASH,
    AuditRecord,
    ChainVerification,
    verify_records,
)
from cyberrange.domain import (
    ContentHash,
    DomainModel,
    DomainValidationError,
    canonical_hash,
    load_json,
)

EXPORT_SCHEMA = "cyberrange.audit.export.v1"
_DIGEST_MARKER = "chain_digest"


class ChainDigest(DomainModel):
    """The trailing line of an export: a self-describing summary of the chain."""

    schema_: str = EXPORT_SCHEMA
    type: str = _DIGEST_MARKER
    count: int
    first_sequence: int | None
    last_sequence: int | None
    genesis_hash: ContentHash
    head_hash: ContentHash

    @property
    def digest(self) -> str:
        """A single hash over the digest's own fields, for a compact fingerprint."""
        return canonical_hash(self)


def build_digest(records: Iterable[AuditRecord], *, genesis: str = GENESIS_HASH) -> ChainDigest:
    """Summarise ``records`` (assumed already in sequence order) into a digest line."""
    items = tuple(records)
    head = items[-1].record_hash if items else genesis
    return ChainDigest(
        count=len(items),
        first_sequence=items[0].sequence if items else None,
        last_sequence=items[-1].sequence if items else None,
        genesis_hash=genesis,
        head_hash=head,
    )


def _record_line(record: AuditRecord) -> str:
    # model_dump_json is compact and single-line, and keeps every field including the
    # record hash (canonical_json would drop it via hash_exclude).
    return record.model_dump_json()


def _digest_line(digest: ChainDigest) -> str:
    # ``schema_`` -> ``schema`` on the wire; by_alias is irrelevant here, so map by hand
    # to a stable, compact object.
    return json.dumps(
        {
            "schema": digest.schema_,
            "type": digest.type,
            "count": digest.count,
            "first_sequence": digest.first_sequence,
            "last_sequence": digest.last_sequence,
            "genesis_hash": digest.genesis_hash,
            "head_hash": digest.head_hash,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def export_jsonl(records: Iterable[AuditRecord], *, genesis: str = GENESIS_HASH) -> str:
    """Render records plus a trailing digest as JSON Lines text."""
    items = tuple(records)
    lines = [_record_line(r) for r in items]
    lines.append(_digest_line(build_digest(items, genesis=genesis)))
    return "\n".join(lines) + "\n"


def parse_jsonl(text: str) -> tuple[tuple[AuditRecord, ...], ChainDigest]:
    """Parse export text into its records and trailing digest.

    Raises :class:`DomainValidationError` on malformed JSON, a missing or misplaced digest
    line, or a line that is neither a record nor the digest.
    """
    raw_lines = [line for line in text.splitlines() if line.strip()]
    if not raw_lines:
        raise DomainValidationError("empty audit export", code="audit_export_empty")

    *record_lines, digest_line = raw_lines
    try:
        digest_obj = load_json(digest_line)  # kernel loader: size cap, no duplicate keys
    except DomainValidationError as exc:
        if exc.code not in {"json_syntax", "json_duplicate_key", "json_non_finite"}:
            raise  # document_too_large, document_too_deep, document_invalid: kernel codes
        raise DomainValidationError(
            "audit export digest line is not valid JSON", code="audit_export_malformed"
        ) from exc
    if not (isinstance(digest_obj, dict) and digest_obj.get("type") == _DIGEST_MARKER):
        raise DomainValidationError(
            "audit export is missing its trailing chain digest",
            code="audit_export_no_digest",
        )
    try:
        digest = ChainDigest(
            count=digest_obj.get("count"),
            first_sequence=digest_obj.get("first_sequence"),
            last_sequence=digest_obj.get("last_sequence"),
            genesis_hash=digest_obj.get("genesis_hash"),
            head_hash=digest_obj.get("head_hash"),
            schema_=digest_obj.get("schema", EXPORT_SCHEMA),
            type=_DIGEST_MARKER,
        )
    except pydantic.ValidationError as exc:
        # Do not echo the offending values; the pydantic message would include them.
        raise DomainValidationError(
            "audit export chain digest line is malformed",
            code="audit_export_malformed",
        ) from exc

    records: list[AuditRecord] = []
    for line in record_lines:
        if _DIGEST_MARKER in line and '"type"' in line:
            raise DomainValidationError(
                "audit export has a digest line before the end",
                code="audit_export_malformed",
            )
        records.append(AuditRecord.from_json(line))
    return tuple(records), digest


def verify_export(
    text: str,
    *,
    genesis: str = GENESIS_HASH,
    expected_head: str | None = None,
    expected_count: int | None = None,
) -> ChainVerification:
    """Parse and verify an export: chain intact and matching the trailing digest.

    A tampered record line, a mid-chain removal, a reordering, or an edited digest line all
    produce ``ok=False`` with the first bad sequence number. A **tail** truncation
    (dropping the last line(s) and recomputing the digest) passes unless an external anchor
    is supplied: pass ``expected_head``/``expected_count`` (recorded out of band by a prior
    export) and they are compared against the chain's actual head and length. Malformed
    structure raises :class:`DomainValidationError`.
    """
    records, digest = parse_jsonl(text)
    against_digest = verify_records(
        records,
        genesis=genesis,
        expected_head=digest.head_hash,
        expected_count=digest.count,
    )
    if not against_digest.ok or (expected_head is None and expected_count is None):
        return against_digest
    return verify_records(
        records,
        genesis=genesis,
        expected_head=expected_head,
        expected_count=expected_count,
    )
