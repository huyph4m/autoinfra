"""JSON Lines export of the audit chain for the organisation audit platform (plan §9).

The export is one JSON object per line: every :class:`AuditRecord` in sequence order,
then a single trailing :class:`ChainDigest` line summarising the chain (count, first and
last sequence, genesis and head hashes). The head hash transitively commits to every
record, so it is the chain's digest: re-importing the export and verifying it reproduces
the same head, and any edit — to a record line or the digest line — fails verification.

Export never emits an ``update`` or ``delete``; it is a faithful, verifiable copy.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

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
        digest_obj = json.loads(digest_line)
    except json.JSONDecodeError as exc:
        raise DomainValidationError(
            "audit export digest line is not valid JSON", code="audit_export_malformed"
        ) from exc
    if not (isinstance(digest_obj, dict) and digest_obj.get("type") == _DIGEST_MARKER):
        raise DomainValidationError(
            "audit export is missing its trailing chain digest",
            code="audit_export_no_digest",
        )
    digest = ChainDigest(
        count=digest_obj.get("count"),
        first_sequence=digest_obj.get("first_sequence"),
        last_sequence=digest_obj.get("last_sequence"),
        genesis_hash=digest_obj.get("genesis_hash"),
        head_hash=digest_obj.get("head_hash"),
        schema_=digest_obj.get("schema", EXPORT_SCHEMA),
        type=_DIGEST_MARKER,
    )

    records: list[AuditRecord] = []
    for line in record_lines:
        if _DIGEST_MARKER in line and '"type"' in line:
            raise DomainValidationError(
                "audit export has a digest line before the end",
                code="audit_export_malformed",
            )
        records.append(AuditRecord.from_json(line))
    return tuple(records), digest


def verify_export(text: str, *, genesis: str = GENESIS_HASH) -> ChainVerification:
    """Parse and verify an export: chain intact, and matching the trailing digest.

    A tampered record line, a removed or reordered line, or an edited digest line all
    produce ``ok=False`` with the first bad sequence number. Malformed structure raises
    :class:`DomainValidationError`.
    """
    records, digest = parse_jsonl(text)
    return verify_records(
        records,
        genesis=genesis,
        expected_head=digest.head_hash,
        expected_count=digest.count,
    )
