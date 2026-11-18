"""Append-only, hash-chained audit trail (task T02; plan §9, §3, §11).

The :class:`AuditStore` is a drop-in ``AuditSink``: services emit ``AuditEvent`` objects
through it as they do through the domain's ``RecordingAuditSink``, but it pins each event
into a tamper-evident chain that can be queried, verified and exported. There is no update
or delete API — the control plane keeps immutable audit events.

Public surface::

    from cyberrange.audit import InMemoryAuditStore, SqliteAuditStore

    store = InMemoryAuditStore()
    record = store.append(event)                     # or store.emit(event)
    store.query(correlation_id="cor_000001", tenant="acme")
    store.verify_chain().ok                           # tamper detection
    text = store.export_jsonl()                       # for the org audit platform
    verify_export(text).ok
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
