"""Append-only, hash-chained audit trail (task T02; plan §9, §3, §11).

The :class:`AuditStore` is a drop-in ``AuditSink``: services emit ``AuditEvent`` objects
through it as they do through the domain's ``RecordingAuditSink``, but it pins each event
into a tamper-evident chain that can be queried, verified and exported. There is no update
or delete API — the control plane keeps immutable audit events.

``verify_chain`` / :func:`verify_export` catch any field change, reordering, or mid-chain
removal. They cannot, on their own, detect a truncated tail (or a wholesale re-chain),
which looks like a shorter chain; for that the caller supplies an external anchor —
the ``expected_head`` and ``expected_count`` the org audit platform recorded out of band
from a prior export — which is then compared against the chain's actual head and length.

Public surface::

    from cyberrange.audit import InMemoryAuditStore, SqliteAuditStore

    store = InMemoryAuditStore()
    record = store.append(event)                     # or store.emit(event)
    store.query(correlation_id="cor_000001", tenant="acme")
    store.verify_chain().ok                           # internal consistency
    text = store.export_jsonl()                       # for the org audit platform
    verify_export(text).ok
    # detect tail truncation against a previously recorded anchor:
    store.verify_chain(expected_head=anchored_head, expected_count=anchored_count).ok
"""

from __future__ import annotations

from cyberrange.audit.export import (
    EXPORT_SCHEMA,
    ChainDigest,
    build_digest,
    export_jsonl,
    parse_jsonl,
    verify_export,
)
from cyberrange.audit.records import (
    GENESIS_HASH,
    AuditRecord,
    ChainVerification,
    compute_record_hash,
    verify_records,
)
from cyberrange.audit.store import (
    AuditStore,
    InMemoryAuditStore,
    SqliteAuditStore,
)

__all__ = [
    "EXPORT_SCHEMA",
    "GENESIS_HASH",
    "AuditRecord",
    "AuditStore",
    "ChainDigest",
    "ChainVerification",
    "InMemoryAuditStore",
    "SqliteAuditStore",
    "build_digest",
    "compute_record_hash",
    "export_jsonl",
    "parse_jsonl",
    "verify_export",
    "verify_records",
]
