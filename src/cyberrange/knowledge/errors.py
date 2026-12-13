"""Stable error codes of the knowledge center (task T55).

Every error is a ``CyberRangeError`` with a machine-readable ``code``. Messages never carry
uploaded content, URLs or secret values, and an entry the caller may not view is always
:class:`EntryNotFoundError` with no details (invariant 16).
"""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    NotFoundError,
)


class EntryNotFoundError(NotFoundError):
    """Missing, another tenant's, unpublished, or not shared with the caller: one answer."""

    default_code = "library_entry_not_found"


class AssetNotFoundError(NotFoundError):
    """No such asset on a visible entry."""

    default_code = "asset_not_found"


class EntryStateError(ConflictError):
    """The operation is not allowed in the entry's current state."""

    default_code = "entry_state"


class EntryVersionConflictError(ConflictError):
    """The caller saved against a stale entry or script; the live version is named."""

    default_code = "version_conflict"


class KnowledgeQuotaError(ConflictError):
    """The tenant's asset storage quota would be exceeded."""

    default_code = "knowledge_quota_exceeded"


class UploadRejectedError(DomainValidationError):
    """An upload is over its limit, outside the allow-list, or not what it claims to be."""

    default_code = "upload_rejected"


class ContentTooLargeError(DomainValidationError):
    """A document (script, metadata) exceeds a size limit; checked before it is parsed."""

    default_code = "content_too_large"


class AssetCorruptError(ConflictError):
    """A stored blob no longer matches its checksum (tampering or disk damage). The blob is
    never served."""

    default_code = "asset_corrupt"


class DownloadRateLimitedError(CyberRangeError):
    """A user exceeded their asset download allowance for the current window. Nothing is
    opened; ``details["retry_after_seconds"]`` says when the oldest counted request expires."""

    default_code = "download_rate_limited"
