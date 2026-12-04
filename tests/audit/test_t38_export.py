"""T38: verify_export input (external text) goes through the kernel JSON loader."""

from __future__ import annotations

import pytest

from cyberrange.audit.export import parse_jsonl
from cyberrange.domain import DEFAULT_MAX_DOCUMENT_BYTES, DomainValidationError


def test_oversize_digest_line_rejected_with_kernel_code() -> None:
    text = '{"type": "chain_digest", "pad": "' + "x" * DEFAULT_MAX_DOCUMENT_BYTES + '"}\n'
    with pytest.raises(DomainValidationError) as err:
        parse_jsonl(text)
    assert err.value.code == "document_too_large"


def test_malformed_digest_line_keeps_export_code() -> None:
    with pytest.raises(DomainValidationError) as err:
        parse_jsonl("{not json\n")
    assert err.value.code == "audit_export_malformed"
