"""JSON Lines export, re-import, and verification (acceptance 5)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from cyberrange.audit import (
    GENESIS_HASH,
    parse_jsonl,
    verify_export,
)
from cyberrange.audit.export import _DIGEST_MARKER, EXPORT_SCHEMA
from cyberrange.audit.store import AuditStore
from cyberrange.domain import AuditEvent, DomainValidationError


def _populated(store: AuditStore, events: Callable[..., AuditEvent], n: int = 6) -> None:
    for i in range(n):
        store.append(events(action="reservation.create" if i % 2 else "run.start"))


def test_export_has_one_line_per_record_plus_a_trailing_digest(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 4)
    text = store.export_jsonl()
    lines = text.strip().splitlines()
    assert len(lines) == 5  # 4 records + 1 digest
    digest = json.loads(lines[-1])
    assert digest["type"] == _DIGEST_MARKER
    assert digest["schema"] == EXPORT_SCHEMA
    assert digest["count"] == 4
    assert digest["first_sequence"] == 1
    assert digest["last_sequence"] == 4
    assert digest["genesis_hash"] == GENESIS_HASH
    assert digest["head_hash"] == store.head_hash()
    # Every record line is single-line JSON.
    for line in lines[:-1]:
        assert "\n" not in line
        json.loads(line)


def test_export_then_reimport_and_verify_succeeds(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 7)
    text = store.export_jsonl()

    result = verify_export(text)
    assert result.ok
    assert result.checked == 7
    assert result.head_hash == store.head_hash()

    records, digest = parse_jsonl(text)
    assert [r.event for r in records] == [r.event for r in store.records()]
    assert digest.head_hash == store.head_hash()
    # store.verify_export() convenience agrees.
    assert store.verify_export().ok


def test_empty_chain_exports_and_verifies(store: AuditStore) -> None:
    text = store.export_jsonl()
    assert verify_export(text).ok
    records, digest = parse_jsonl(text)
    assert records == ()
    assert digest.count == 0
    assert digest.head_hash == GENESIS_HASH


def test_editing_a_record_line_fails_verification(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 5)
    text = store.export_jsonl()
    tampered = text.replace("run.start", "run.hacked", 1)
    assert tampered != text
    result = verify_export(tampered)
    assert not result.ok
    assert result.first_bad_sequence is not None


def test_editing_the_digest_head_fails_verification(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 3)
    lines = store.export_jsonl().strip().splitlines()
    digest = json.loads(lines[-1])
    digest["head_hash"] = "sha256:" + "0" * 64
    lines[-1] = json.dumps(digest, separators=(",", ":"))
    result = verify_export("\n".join(lines) + "\n")
    assert not result.ok
    assert result.code in {"chain_head_mismatch", "chain_hash_mismatch"}


def test_editing_the_digest_count_fails_verification(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 3)
    lines = store.export_jsonl().strip().splitlines()
    digest = json.loads(lines[-1])
    digest["count"] = 99
    lines[-1] = json.dumps(digest, separators=(",", ":"))
    assert verify_export("\n".join(lines) + "\n").code == "chain_count_mismatch"


def test_dropping_a_record_line_fails_verification(
    store: AuditStore, events: Callable[..., AuditEvent]
) -> None:
    _populated(store, events, 5)
    lines = store.export_jsonl().strip().splitlines()
    del lines[2]  # remove a record, leave the digest claiming 5
    result = verify_export("\n".join(lines) + "\n")
    assert not result.ok


def test_malformed_export_raises(store: AuditStore, events: Callable[..., AuditEvent]) -> None:
    with pytest.raises(DomainValidationError) as excinfo:
        parse_jsonl("")
    assert excinfo.value.code == "audit_export_empty"

    _populated(store, events, 2)
    lines = store.export_jsonl().strip().splitlines()
    with pytest.raises(DomainValidationError) as excinfo:
        parse_jsonl("\n".join(lines[:-1]) + "\n")  # no digest line
    assert excinfo.value.code == "audit_export_no_digest"


def test_malformed_digest_line_is_a_domain_error_without_echoing_input() -> None:
    # Digest marker present but fields missing or wrongly typed -> the documented
    # DomainValidationError, never a raw pydantic error, and the offending value
    # ("leak-me") is not echoed into the message.
    bad = '{"type":"chain_digest","count":"x","head_hash":"leak-me","genesis_hash":1}\n'
    with pytest.raises(DomainValidationError) as excinfo:
        parse_jsonl(bad)
    assert excinfo.value.code == "audit_export_malformed"
    assert "leak-me" not in str(excinfo.value)
    assert "leak-me" not in str(excinfo.value.details)

    with pytest.raises(DomainValidationError) as excinfo:
        parse_jsonl('{"type":"chain_digest"}\n')  # all required fields missing
    assert excinfo.value.code == "audit_export_malformed"
