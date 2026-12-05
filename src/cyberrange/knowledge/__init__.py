"""Knowledge center (task T55): the library of published scenarios with demo scripts, videos
and attachments, and their sharing rules (decisions D12, D15).

Public surface (import from ``cyberrange.knowledge``):

* :class:`KnowledgeService` with :class:`Limits`, :class:`EntryRow`, :class:`EntryDetail`,
  :class:`AssetStream`, and :class:`KnowledgePermissions` (``holds(principal, permission)``);
  :meth:`KnowledgeService.snapshot` implements the scenario service's ``LibraryLookup``;
* the records - :class:`Entry`, :class:`EntryVersion`, :class:`EntryMetadata`,
  :class:`EntrySharing`, :class:`EntryAudience`, :class:`EntryStatus`, :class:`ScriptVersion`,
  :class:`Asset`, :class:`Upload`, :class:`VideoRef`;
* stores - :class:`KnowledgeStore` (:class:`InMemoryKnowledgeStore`,
  :class:`SqliteKnowledgeStore`) and :class:`BlobStore` (:class:`FilesystemBlobStore`);
* :func:`render_markdown` (escaping renderer, link allow-list) and :func:`sniff`;
* stable errors in :mod:`cyberrange.knowledge.errors`.
"""

from cyberrange.knowledge.blobs import BlobStore, FilesystemBlobStore, read_range
from cyberrange.knowledge.errors import (
    AssetCorruptError,
    AssetNotFoundError,
    ContentTooLargeError,
    EntryNotFoundError,
    EntryStateError,
    EntryVersionConflictError,
    KnowledgeQuotaError,
    UploadRejectedError,
)
from cyberrange.knowledge.markdown import ALLOWED_SCHEMES, render_markdown, safe_href
from cyberrange.knowledge.models import (
    Asset,
    AssetKind,
    Entry,
    EntryAudience,
    EntryMetadata,
    EntrySharing,
    EntryStatus,
    EntryVersion,
    EstimatedResources,
    ScriptVersion,
    Upload,
    VideoRef,
)
from cyberrange.knowledge.service import (
    AssetStream,
    EntryDetail,
    EntryRow,
    KnowledgePermissions,
    KnowledgeService,
    Limits,
)
from cyberrange.knowledge.sniff import sniff
from cyberrange.knowledge.store import (
    InMemoryKnowledgeStore,
    KnowledgeStore,
    SqliteKnowledgeStore,
)

__all__ = [
    "ALLOWED_SCHEMES",
    "Asset",
    "AssetCorruptError",
    "AssetKind",
    "AssetNotFoundError",
    "AssetStream",
    "BlobStore",
    "ContentTooLargeError",
    "Entry",
    "EntryAudience",
    "EntryDetail",
    "EntryMetadata",
    "EntryNotFoundError",
    "EntryRow",
    "EntrySharing",
    "EntryStateError",
    "EntryStatus",
    "EntryVersion",
    "EntryVersionConflictError",
    "EstimatedResources",
    "FilesystemBlobStore",
    "InMemoryKnowledgeStore",
    "KnowledgePermissions",
    "KnowledgeQuotaError",
    "KnowledgeService",
    "KnowledgeStore",
    "Limits",
    "ScriptVersion",
    "SqliteKnowledgeStore",
    "Upload",
    "UploadRejectedError",
    "VideoRef",
    "read_range",
    "render_markdown",
    "safe_href",
    "sniff",
]
