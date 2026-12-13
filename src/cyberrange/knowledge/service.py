"""The knowledge center service (tasks T55, T81, T82; decisions D12, D15, D24; amendment A4.6).

Supports all four :class:`~cyberrange.domain.KnowledgeKind` entry kinds: ``scenario``, ``blog``,
``presentation`` and ``video_demo``. See :mod:`cyberrange.knowledge.models` and
:mod:`cyberrange.knowledge.office`.

Safety properties
    * **Tenant and audience scope on every read path** (invariant 16): list, counts, search,
      detail, versions, related entries, script, assets and downloads all go through one
      visibility rule. An entry the caller may not view, another tenant's, a draft or an
      unpublished one of someone else is the same ``library_entry_not_found`` as one that does
      not exist, with no details. Related entries invisible to the reader are omitted silently.
    * **Kind-specific rights** (D15, A4.6): ``use`` (and ``/use``, ``/launch``, ``snapshot``) is
      offered only for ``scenario`` entries and refused with ``use_not_supported_for_kind`` on
      other kinds. The ``platform`` audience never grants ``edit``.
    * **Only approved content is published for scenarios, pinned by digest**: publishing a
      scenario needs ``knowledge.publish``, ownership of the source scenario and an approved
      revision. Blog, presentation and video-demo entries start as ``draft`` (visible only to
      owner and tenant curators) and publish immutable numbered versions.
    * **Untrusted content** (invariant 14): block counts and text/script/metadata byte sizes are
      checked before parsing; uploads are size-checked against declared and per-kind limits,
      content-sniffed against a closed allow-list and matched to declared types; external video
      links are validated and stored as text, never fetched; Markdown is rendered by an escaping
      renderer with a closed scheme allow-list.
    * **Asset integrity & ownership**: blocks, covers, posters and decks may reference only
      assets belonging to the same entry; blobs are content-addressed and verified on read;
      deleting a draft removes its assets and frees tenant quota.
    * Every state change emits an audit event carrying the actor and the entry ID, and a
      refused attempt emits a failure/denied event with the stable reason code. Events never
      carry script/body text, URLs or secret values.
"""

from __future__ import annotations

import contextlib
import hashlib
import threading
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, BinaryIO, Never, Protocol, runtime_checkable
from urllib.parse import urlsplit

from pydantic import ValidationError

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    CanvasLayout,
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    KnowledgeKind,
    PolicyDeniedError,
    Principal,
    UtcDatetime,
    canonical_hash,
    is_entity_id,
)
from cyberrange.knowledge.blobs import BlobStore
from cyberrange.knowledge.errors import (
    AssetCorruptError,
    AssetNotFoundError,
    ContentTooLargeError,
    DownloadRateLimitedError,
    EntryNotFoundError,
    EntryStateError,
    EntryVersionConflictError,
    KnowledgeQuotaError,
    UploadRejectedError,
)
from cyberrange.knowledge.markdown import MAX_SCRIPT_BYTES, render_markdown
from cyberrange.knowledge.models import (
    MAX_BLOCK_TEXT_BYTES,
    MAX_BLOG_BLOCKS,
    MAX_BLOG_TEXT_BYTES,
    MAX_RELATED_ENTRIES,
    MAX_URL_LENGTH,
    MAX_VIDEO_CHAPTERS,
    Asset,
    AssetKind,
    BlogContent,
    BlogDocumentBlock,
    BlogImageBlock,
    BlogTextBlock,
    BlogVideoBlock,
    Entry,
    EntryAudience,
    EntryDraft,
    EntryMetadata,
    EntrySharing,
    EntryStatus,
    EntryVersion,
    KindCounts,
    PresentationContent,
    PresentationOutline,
    RelatedEntry,
    ScriptVersion,
    Upload,
    VideoDemoContent,
    VideoRef,
    clean_text,
    safe_filename,
)
from cyberrange.knowledge.office import (
    MAX_OOXML_COMPRESSION_RATIO,
    MAX_OOXML_ENTRIES,
    MAX_OOXML_UNCOMPRESSED_BYTES,
    OOXML_DOCX_TYPE,
    OOXML_TYPES,
    OoxmlLimits,
    inspect_ooxml,
)
from cyberrange.knowledge.sniff import (
    ATTACHMENT_TYPES,
    DOCUMENT_TYPES,
    HEAD_BYTES,
    IMAGE_TYPES,
    PRESENTATION_TYPES,
    TEXT_DECLARATIONS,
    VIDEO_TYPES,
    check_declared,
    sniff,
)
from cyberrange.knowledge.store import KnowledgeStore
from cyberrange.policy.catalog import KNOWLEDGE_MANAGE, KNOWLEDGE_PUBLISH, KNOWLEDGE_VIEW
from cyberrange.scenarios import Caller, LibrarySnapshot, Right, ScenarioService

SUBJECT = "library_entry"
MAX_METADATA_BYTES = 64 * 1024
MAX_ASSETS_PER_ENTRY = 50

_SIZE_ERROR_CODES = frozenset(
    {
        "too_many_blocks",
        "block_text_too_large",
        "blog_text_too_large",
        "description_too_large",
        "too_many_chapters",
        "too_many_slides",
    }
)
_LIFTED_VALIDATION_CODES = frozenset(
    {
        "chapters_not_increasing",
        "chapter_title_blank",
        "duplicate_block_id",
        "video_ref",
        "platform_edit_forbidden",
        "use_not_supported_for_kind",
        "users_required",
        "users_not_allowed",
        "private_has_no_right",
        "too_many_users",
        "self_related_entry",
        "too_many_related_entries",
        "video_required",
        "presentation_deck_required",
        "outline_mismatch",
        "slide_numbers_invalid",
        "slide_count_mismatch",
        "control_characters",
        "secret_value_forbidden",
        "title_blank",
        "too_many_tags",
        "too_many_products",
    }
)


@runtime_checkable
class KnowledgePermissions(Protocol):
    """Answers whether a principal holds a knowledge permission (the catalog, T48)."""

    def holds(self, principal: Principal, permission: str) -> bool: ...


@dataclass(frozen=True)
class Limits:
    """Operator limits (``Settings``): D12's 500 MB video default, per-tenant storage quota."""

    max_video_bytes: int = 500 * 1024 * 1024
    max_attachment_bytes: int = 25 * 1024 * 1024
    max_document_bytes: int = 25 * 1024 * 1024
    max_presentation_bytes: int = 100 * 1024 * 1024
    tenant_quota_bytes: int = 5 * 1024 * 1024 * 1024
    max_chunk_bytes: int = 1024 * 1024
    max_assets_per_entry: int = MAX_ASSETS_PER_ENTRY
    upload_ttl_seconds: int = 24 * 60 * 60
    """An upload not completed within this time is abandoned: it is reaped (its declared bytes
    leave the quota and its staged file is deleted) and continuing it is not found."""
    max_uploads_per_tenant: int = 20
    """Uploads in progress at once per tenant."""
    max_downloads_per_user: int = 600
    """Asset download requests (each HTTP range request counts) one user may make per
    ``download_window_seconds``; over it the request fails closed with
    ``download_rate_limited``."""
    download_window_seconds: int = 60
    max_ooxml_entries: int = MAX_OOXML_ENTRIES
    max_ooxml_uncompressed_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES
    max_ooxml_compression_ratio: float = MAX_OOXML_COMPRESSION_RATIO


@dataclass(frozen=True)
class EntryRow:
    """One entry as listed: the caller's right, the active version (or ``None`` for a v0 draft)
    and the searchable text."""

    entry: Entry
    version: EntryVersion | None
    right: Right
    text: str
    """Title, summary, category, tags, products and body text, for search."""

    @property
    def metadata(self) -> EntryMetadata:
        if self.version is not None:
            return self.version.metadata
        assert self.entry.draft is not None
        return self.entry.draft.metadata

    @property
    def author(self) -> str:
        if self.version is not None:
            return self.version.author
        assert self.entry.draft is not None
        return self.entry.draft.author

    @property
    def published_at(self) -> UtcDatetime | None:
        return self.version.published_at if self.version is not None else None

    @property
    def version_number(self) -> int:
        return self.version.number if self.version is not None else 0

    @property
    def has_video(self) -> bool:
        if self.entry.kind is KnowledgeKind.SCENARIO:
            return self.entry.video is not None
        if self.entry.kind is KnowledgeKind.VIDEO_DEMO:
            vd = (
                self.version.video_demo
                if self.version is not None
                else (self.entry.draft.video_demo if self.entry.draft else None)
            )
            return vd is not None and vd.video is not None
        if self.entry.kind is KnowledgeKind.BLOG:
            blog = (
                self.version.blog
                if self.version is not None
                else (self.entry.draft.blog if self.entry.draft else None)
            )
            return blog is not None and any(isinstance(b, BlogVideoBlock) for b in blog.blocks)
        return False

    @property
    def slide_count(self) -> int | None:
        if self.entry.kind is not KnowledgeKind.PRESENTATION:
            return None
        pres = (
            self.version.presentation
            if self.version is not None
            else (self.entry.draft.presentation if self.entry.draft else None)
        )
        return pres.outline.slide_count if pres is not None else 0


@dataclass(frozen=True)
class EntryDetail:
    entry: Entry
    version: EntryVersion | None
    right: Right
    manage: bool
    script: ScriptVersion | None
    assets: tuple[Asset, ...]
    related_entries: tuple[RelatedEntry, ...] = ()
    draft: EntryDraft | None = None

    @property
    def metadata(self) -> EntryMetadata:
        if self.version is not None:
            return self.version.metadata
        assert self.entry.draft is not None
        return self.entry.draft.metadata

    @property
    def author(self) -> str:
        if self.version is not None:
            return self.version.author
        assert self.entry.draft is not None
        return self.entry.draft.author

    @property
    def published_at(self) -> UtcDatetime | None:
        return self.version.published_at if self.version is not None else None

    @property
    def version_number(self) -> int:
        return self.version.number if self.version is not None else 0

    @property
    def slide_count(self) -> int | None:
        if self.entry.kind is not KnowledgeKind.PRESENTATION:
            return None
        pres = (
            self.version.presentation
            if self.version is not None
            else (self.entry.draft.presentation if self.entry.draft else None)
        )
        return pres.outline.slide_count if pres is not None else 0


@dataclass(frozen=True)
class AssetStream:
    asset: Asset
    handle: BinaryIO
    """Open, positioned at the start, verified against the asset's checksum."""


def _lift_validation_error(exc: DomainValidationError, *, default_code: str | None = None) -> Never:
    errors = exc.details.get("errors", ())
    first = errors[0] if errors and isinstance(errors[0], Mapping) else {}
    err_type = str(first.get("type", ""))
    msg = str(first.get("msg") or exc.message)
    loc = str(first.get("loc", ""))
    if err_type in _SIZE_ERROR_CODES:
        raise ContentTooLargeError(msg, code=err_type, details=exc.details) from exc
    if err_type in _LIFTED_VALIDATION_CODES:
        raise DomainValidationError(msg, code=err_type, details=exc.details) from exc
    if "chapters" in loc:
        raise DomainValidationError(msg, code="chapters_invalid", details=exc.details) from exc
    if "blocks" in loc:
        raise DomainValidationError(msg, code="block_invalid", details=exc.details) from exc
    if default_code is not None:
        raise DomainValidationError(msg, code=default_code, details=exc.details) from exc
    raise exc


class KnowledgeService:
    def __init__(
        self,
        *,
        store: KnowledgeStore,
        blobs: BlobStore,
        scenarios: ScenarioService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: KnowledgePermissions,
        limits: Limits | Callable[[], Limits] | None = None,
    ) -> None:
        self._store = store
        self._blobs = blobs
        self._scenarios = scenarios
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._permissions = permissions
        if limits is None:
            default_limits = Limits()
            self._limits_provider: Callable[[], Limits] = lambda: default_limits
        elif callable(limits):
            self._limits_provider = limits
        else:
            fixed_limits = limits
            self._limits_provider = lambda: fixed_limits
        self._lock = threading.RLock()
        self._downloads: dict[tuple[str, str], deque[Any]] = {}

    def _charge_download(self, principal: Principal) -> None:
        """Count one download request for the user (sliding window on the injected clock)."""
        limits = self._limits
        now = self._clock.now()
        window = timedelta(seconds=limits.download_window_seconds)
        key = (principal.tenant, principal.id)
        with self._lock:
            hits = self._downloads.setdefault(key, deque())
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limits.max_downloads_per_user:
                wait = max(1, int((hits[0] + window - now).total_seconds()) + 1)
                raise DownloadRateLimitedError(
                    "too many downloads; try again later",
                    details={"retry_after_seconds": wait},
                )
            hits.append(now)
            if len(self._downloads) > 10_000:  # bound memory: drop idle users
                for k in [k for k, v in self._downloads.items() if not v or now - v[-1] >= window]:
                    del self._downloads[k]

    @property
    def _limits(self) -> Limits:
        return self._limits_provider()

    # ================================================================== access

    def _holds(self, principal: Principal, permission: str) -> bool:
        return self._permissions.holds(principal, permission)

    def is_manager(self, principal: Principal, entry: Entry) -> bool:
        """Holds ``knowledge.manage`` and the entry belongs to the principal's tenant."""
        return entry.tenant == principal.tenant and self._holds(principal, KNOWLEDGE_MANAGE)

    @staticmethod
    def audience_right(tenant: str, user: str, entry: Entry) -> Right | None:
        """The right the entry's own audience gives ``user`` of ``tenant`` (owner: edit)."""
        if entry.tenant == tenant and entry.owner == user:
            return Right.EDIT
        sharing = entry.sharing
        if sharing.audience is EntryAudience.PLATFORM:
            return sharing.right
        if entry.tenant != tenant:
            return None
        if sharing.audience is EntryAudience.TENANT:
            return sharing.right
        if sharing.audience is EntryAudience.USERS and user in sharing.users:
            return sharing.right
        return None

    def right(self, principal: Principal, entry: Entry) -> Right | None:
        """The caller's effective right on an entry, or ``None`` (not visible).

        A draft or unpublished entry is visible to its owner and the tenant's curators only. A
        curator always sees the tenant's entries (to manage them) but gains no use or edit right
        from that."""
        owner = entry.tenant == principal.tenant and entry.owner == principal.id
        base = self.audience_right(principal.tenant, principal.id, entry)
        if not entry.published and not owner:
            base = None
        if self.is_manager(principal, entry) and base is None:
            return Right.VIEW
        return base

    def _correlation(self, correlation_id: str | None) -> str:
        return correlation_id or self._ids.new_id(IdPrefix.CORRELATION)

    def _emit(
        self,
        action: str,
        subject_id: str,
        principal: Principal,
        correlation_id: str,
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=principal.id,
                action=action,
                subject_type=SUBJECT,
                subject_id=subject_id[:200],
                tenant=principal.tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )

    @contextmanager
    def _attempt(
        self, action: str, principal: Principal, subject_id: str, correlation_id: str
    ) -> Iterator[None]:
        """Audit a refused attempt (failure event with the stable reason) and re-raise."""
        try:
            yield
        except EntryNotFoundError:
            raise  # answered uniformly; a probe is audited in ``_entry``
        except CyberRangeError as exc:
            self._emit(
                action,
                subject_id,
                principal,
                correlation_id,
                outcome=AuditOutcome.DENIED
                if isinstance(exc, PolicyDeniedError)
                else AuditOutcome.FAILURE,
                details={"reason": exc.code},
            )
            raise

    def _need(self, principal: Principal, permission: str, action: str) -> None:
        if not self._holds(principal, permission):
            self._emit(
                action,
                "-",
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={"reason": "permission_required", "permission": permission},
            )
            # shaped like a policy refusal: ``policy_denied`` with ``details.rule_ids``
            raise PolicyDeniedError(
                f"the {permission} permission is required",
                details={"permission": permission, "rule_ids": [f"permission.{permission}"]},
            )

    def _entry(
        self, principal: Principal, entry_id: str, need: Right = Right.VIEW, *, manage: bool = False
    ) -> tuple[Entry, Right]:
        """The entry if the caller may view it (else the one 404); a caller who can see it but
        lacks the right for the operation gets 403 ``library_right_required``."""
        try:
            entry = self._store.get_entry(entry_id)
        except EntryNotFoundError:
            entry = None
        held = None if entry is None else self.right(principal, entry)
        if entry is None or held is None:
            self._emit(
                "knowledge.access_denied",
                entry_id[:200],
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={"reason": "not_visible"},
            )
            raise EntryNotFoundError("library entry not found", details={})
        owner = entry.tenant == principal.tenant and entry.owner == principal.id
        allowed = held.covers(need) and (not manage or owner or self.is_manager(principal, entry))
        if not allowed:
            self._emit(
                "knowledge.access_denied",
                entry_id,
                principal,
                self._correlation(None),
                outcome=AuditOutcome.DENIED,
                details={
                    "reason": "right_required",
                    "required": "manage" if manage else need.value,
                },
            )
            raise PolicyDeniedError(
                "the caller's right on this entry does not allow that",
                code="library_right_required",
                details={"required": "manage" if manage else need.value, "right": held.value},
            )
        return entry, held

    # ================================================================== checks

    @staticmethod
    def _metadata(data: EntryMetadata | Mapping[str, Any]) -> EntryMetadata:
        if isinstance(data, EntryMetadata):
            return data
        raw = dict(data)
        approx_bytes = sum(len(str(k)) + len(str(v)) for k, v in raw.items())
        if approx_bytes > MAX_METADATA_BYTES:
            raise ContentTooLargeError(
                f"entry metadata is at most {MAX_METADATA_BYTES} bytes",
                code="metadata_too_large",
                details={"max_bytes": MAX_METADATA_BYTES},
            )
        try:
            return EntryMetadata.parse(raw)
        except DomainValidationError:
            raise
        except ValidationError as exc:  # pragma: no cover - parse wraps these
            raise DomainValidationError("the entry metadata is not valid") from exc

    @staticmethod
    def _parse_sharing(sharing: EntrySharing | Mapping[str, Any] | None) -> EntrySharing:
        if sharing is None:
            return EntrySharing()
        if isinstance(sharing, EntrySharing):
            return sharing
        try:
            return EntrySharing.parse(dict(sharing))
        except DomainValidationError as exc:
            _lift_validation_error(exc, default_code="sharing_invalid")

    def _check_sharing(
        self,
        principal: Principal,
        sharing: EntrySharing,
        *,
        kind: KnowledgeKind = KnowledgeKind.SCENARIO,
    ) -> None:
        if kind is not KnowledgeKind.SCENARIO and sharing.right is Right.USE:
            raise DomainValidationError(
                "only scenario entries offer the use right",
                code="use_not_supported_for_kind",
                details={"kind": kind.value},
            )
        if sharing.audience is EntryAudience.PLATFORM and not self._holds(
            principal, KNOWLEDGE_MANAGE
        ):
            raise PolicyDeniedError(
                "publishing to every tenant needs the knowledge.manage permission",
                code="platform_audience_needs_manage",
                details={"permission": KNOWLEDGE_MANAGE},
            )

    @staticmethod
    def _check_script_text(markdown: str) -> str:
        # size first, on the encoded bytes, before anything reads the text further
        if len(markdown) > MAX_SCRIPT_BYTES or len(markdown.encode("utf-8")) > MAX_SCRIPT_BYTES:
            raise ContentTooLargeError(
                f"a demo script is at most {MAX_SCRIPT_BYTES} bytes",
                code="script_too_large",
                details={"max_bytes": MAX_SCRIPT_BYTES},
            )
        try:
            return clean_text(markdown, "script", multiline=True)
        except Exception as exc:
            raise DomainValidationError(
                "the script holds control characters or looks like a credential",
                code="script_invalid",
            ) from exc

    @staticmethod
    def validate_link(url: str) -> str:
        """An external video link: ``http`` or ``https``, a host, no credentials, no control
        characters or whitespace, at most 2048 characters. It is only stored, never fetched."""
        bad = DomainValidationError("the video link is not allowed", code="video_link_invalid")
        if not url or len(url) > MAX_URL_LENGTH:
            raise bad
        if any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise bad
        try:
            parts = urlsplit(url)
            host = parts.hostname
            parts.port  # noqa: B018  (raises ValueError on a malformed port)
        except ValueError:
            raise bad from None
        if parts.scheme not in ("http", "https") or not host:
            raise bad
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise bad
        return url

    def _require_entry_asset(
        self,
        entry_id: str | None,
        asset_id: str,
        allowed_types: frozenset[str],
        *,
        role: str,
    ) -> Asset:
        if entry_id is None:
            raise DomainValidationError(
                "upload assets to the entry after creating the draft",
                code="asset_not_in_entry",
                details={"role": role, "asset_id": asset_id},
            )
        try:
            asset = self._store.asset(entry_id, asset_id)
        except AssetNotFoundError:
            raise DomainValidationError(
                "referenced asset does not belong to this entry",
                code="asset_not_in_entry",
                details={"role": role, "asset_id": asset_id},
            ) from None
        if asset.media_type not in allowed_types:
            raise DomainValidationError(
                f"asset {asset_id} is not an allowed {role} file type",
                code="asset_type_mismatch",
                details={"role": role, "media_type": asset.media_type},
            )
        return asset

    def _parse_blog(
        self, entry_id: str | None, raw: BlogContent | Mapping[str, Any] | None
    ) -> BlogContent:
        if raw is None:
            content = BlogContent()
        elif isinstance(raw, BlogContent):
            content = raw
        else:
            data = dict(raw)
            raw_blocks = data.get("blocks", ())
            if not isinstance(raw_blocks, Sequence) or isinstance(raw_blocks, str | bytes):
                raise DomainValidationError("blocks must be a list", code="block_invalid")
            if len(raw_blocks) > MAX_BLOG_BLOCKS:
                raise ContentTooLargeError(
                    f"a blog holds at most {MAX_BLOG_BLOCKS} blocks",
                    code="too_many_blocks",
                    details={"max_blocks": MAX_BLOG_BLOCKS},
                )
            total_text = 0
            used_ids: set[str] = set()
            for item in raw_blocks:
                if isinstance(item, Mapping):
                    bid = item.get("id")
                    if isinstance(bid, str) and bid:
                        used_ids.add(bid)
                    md = item.get("markdown")
                    if item.get("kind") == "text" and isinstance(md, str):
                        bsize = len(md.encode("utf-8"))
                        if bsize > MAX_BLOCK_TEXT_BYTES:
                            raise ContentTooLargeError(
                                f"a text block is at most {MAX_BLOCK_TEXT_BYTES} bytes",
                                code="block_text_too_large",
                                details={"max_bytes": MAX_BLOCK_TEXT_BYTES},
                            )
                        total_text += bsize
            if total_text > MAX_BLOG_TEXT_BYTES:
                raise ContentTooLargeError(
                    f"total blog text is at most {MAX_BLOG_TEXT_BYTES} bytes",
                    code="blog_text_too_large",
                    details={"max_bytes": MAX_BLOG_TEXT_BYTES},
                )
            next_num = 1
            prepared_blocks: list[Any] = []
            for item in raw_blocks:
                if isinstance(item, Mapping) and not item.get("id"):
                    while f"blk_{next_num}" in used_ids:
                        next_num += 1
                    generated = f"blk_{next_num}"
                    used_ids.add(generated)
                    next_num += 1
                    item_copy = dict(item)
                    item_copy["id"] = generated
                    prepared_blocks.append(item_copy)
                else:
                    prepared_blocks.append(item)
            data["blocks"] = prepared_blocks
            try:
                content = BlogContent.parse(data)
            except DomainValidationError as exc:
                _lift_validation_error(exc, default_code="block_invalid")

        self._validate_blog_refs(entry_id, content)
        return content

    def _validate_blog_refs(self, entry_id: str | None, content: BlogContent) -> None:
        if content.cover_asset_id is not None:
            self._require_entry_asset(entry_id, content.cover_asset_id, IMAGE_TYPES, role="cover")
        for block in content.blocks:
            if isinstance(block, BlogVideoBlock):
                if block.video.kind == "link":
                    assert block.video.url is not None
                    self.validate_link(block.video.url)
                else:
                    assert block.video.asset_id is not None
                    self._require_entry_asset(
                        entry_id, block.video.asset_id, VIDEO_TYPES, role="video"
                    )
            elif isinstance(block, BlogDocumentBlock):
                self._require_entry_asset(entry_id, block.asset_id, DOCUMENT_TYPES, role="document")
            elif isinstance(block, BlogImageBlock):
                self._require_entry_asset(entry_id, block.asset_id, IMAGE_TYPES, role="image")

    def _parse_video_demo(
        self, entry_id: str | None, raw: VideoDemoContent | Mapping[str, Any] | None
    ) -> VideoDemoContent:
        if raw is None:
            content = VideoDemoContent()
        elif isinstance(raw, VideoDemoContent):
            content = raw
        else:
            data = dict(raw)
            desc = data.get("description")
            if isinstance(desc, str) and len(desc.encode("utf-8")) > MAX_SCRIPT_BYTES:
                raise ContentTooLargeError(
                    f"a video description is at most {MAX_SCRIPT_BYTES} bytes",
                    code="description_too_large",
                    details={"max_bytes": MAX_SCRIPT_BYTES},
                )
            raw_chapters = data.get("chapters", ())
            if (
                isinstance(raw_chapters, Sequence)
                and not isinstance(raw_chapters, str | bytes)
                and len(raw_chapters) > MAX_VIDEO_CHAPTERS
            ):
                raise ContentTooLargeError(
                    f"at most {MAX_VIDEO_CHAPTERS} chapters",
                    code="too_many_chapters",
                    details={"max_chapters": MAX_VIDEO_CHAPTERS},
                )
            try:
                content = VideoDemoContent.parse(data)
            except DomainValidationError as exc:
                _lift_validation_error(exc, default_code="video_demo_invalid")

        self._validate_video_demo_refs(entry_id, content)
        return content

    def _validate_video_demo_refs(self, entry_id: str | None, content: VideoDemoContent) -> None:
        if content.video is not None:
            if content.video.kind == "link":
                assert content.video.url is not None
                self.validate_link(content.video.url)
            else:
                assert content.video.asset_id is not None
                self._require_entry_asset(
                    entry_id, content.video.asset_id, VIDEO_TYPES, role="video"
                )
        if content.poster_asset_id is not None:
            self._require_entry_asset(entry_id, content.poster_asset_id, IMAGE_TYPES, role="poster")

    def _ooxml_limits(self, limits: Limits | None = None) -> OoxmlLimits:
        lim = limits or self._limits
        return OoxmlLimits(
            max_entries=lim.max_ooxml_entries,
            max_uncompressed_bytes=lim.max_ooxml_uncompressed_bytes,
            max_compression_ratio=lim.max_ooxml_compression_ratio,
        )

    def _outline_for_deck(self, deck_asset: Asset) -> PresentationOutline:
        if deck_asset.outline is not None:
            return deck_asset.outline
        with self._blobs.open_verified(deck_asset.digest) as handle:
            inspected = inspect_ooxml(
                handle,
                max_bytes=max(deck_asset.size, 1),
                limits=self._ooxml_limits(),
            )
        return inspected.outline if inspected.outline is not None else PresentationOutline()

    def _parse_presentation(
        self, entry_id: str | None, raw: PresentationContent | Mapping[str, Any] | None
    ) -> PresentationContent:
        outline_supplied = isinstance(raw, PresentationContent) or (
            isinstance(raw, Mapping) and "outline" in raw and raw["outline"] is not None
        )
        if raw is None:
            content = PresentationContent()
        elif isinstance(raw, PresentationContent):
            content = raw
        else:
            try:
                content = PresentationContent.parse(dict(raw))
            except DomainValidationError as exc:
                _lift_validation_error(exc, default_code="presentation_invalid")

        self._validate_presentation_refs(entry_id, content)
        if content.deck_asset_id is not None and entry_id is not None:
            deck_asset = self._store.asset(entry_id, content.deck_asset_id)
            authoritative = self._outline_for_deck(deck_asset)
            if not outline_supplied or content.outline == PresentationOutline():
                content = content.evolve(outline=authoritative)
            elif content.outline != authoritative:
                raise DomainValidationError(
                    "presentation outline must match the uploaded deck",
                    code="outline_mismatch",
                )
        elif content.deck_asset_id is None and content.outline != PresentationOutline():
            raise DomainValidationError(
                "a presentation requires a deck before setting an outline",
                code="presentation_deck_required",
            )
        return content

    def _validate_presentation_refs(
        self, entry_id: str | None, content: PresentationContent
    ) -> None:
        if content.deck_asset_id is not None:
            self._require_entry_asset(
                entry_id, content.deck_asset_id, PRESENTATION_TYPES, role="deck"
            )
        if content.pdf_asset_id is not None:
            self._require_entry_asset(
                entry_id, content.pdf_asset_id, frozenset({"application/pdf"}), role="pdf"
            )
        if content.outline.thumbnail_asset_id is not None:
            self._require_entry_asset(
                entry_id, content.outline.thumbnail_asset_id, IMAGE_TYPES, role="thumbnail"
            )

    def _build_draft(
        self,
        *,
        entry_id: str | None,
        kind: KnowledgeKind,
        meta: EntryMetadata,
        principal: Principal,
        blog: BlogContent | Mapping[str, Any] | None,
        video_demo: VideoDemoContent | Mapping[str, Any] | None,
        presentation: PresentationContent | Mapping[str, Any] | None,
    ) -> EntryDraft:
        if kind is KnowledgeKind.BLOG:
            if video_demo is not None or presentation is not None:
                raise DomainValidationError(
                    "content does not match the entry kind",
                    code="content_kind_mismatch",
                    details={"kind": kind.value},
                )
            return EntryDraft(
                metadata=meta,
                author=principal.id,
                updated_at=self._clock.now(),
                blog=self._parse_blog(entry_id, blog),
            )
        if kind is KnowledgeKind.VIDEO_DEMO:
            if blog is not None or presentation is not None:
                raise DomainValidationError(
                    "content does not match the entry kind",
                    code="content_kind_mismatch",
                    details={"kind": kind.value},
                )
            return EntryDraft(
                metadata=meta,
                author=principal.id,
                updated_at=self._clock.now(),
                video_demo=self._parse_video_demo(entry_id, video_demo),
            )
        if kind is KnowledgeKind.PRESENTATION:
            if blog is not None or video_demo is not None:
                raise DomainValidationError(
                    "content does not match the entry kind",
                    code="content_kind_mismatch",
                    details={"kind": kind.value},
                )
            return EntryDraft(
                metadata=meta,
                author=principal.id,
                updated_at=self._clock.now(),
                presentation=self._parse_presentation(entry_id, presentation),
            )
        raise DomainValidationError(
            "scenario entries do not hold draft content",
            code="kind_not_draftable",
            details={"kind": kind.value},
        )

    def _check_related(
        self, principal: Principal, self_id: str | None, related_entry_ids: Sequence[str]
    ) -> tuple[str, ...]:
        if len(related_entry_ids) > MAX_RELATED_ENTRIES:
            raise DomainValidationError(
                f"at most {MAX_RELATED_ENTRIES} related entries",
                code="too_many_related_entries",
                details={"max_related_entries": MAX_RELATED_ENTRIES},
            )
        unique = tuple(dict.fromkeys(related_entry_ids))
        for rid in unique:
            if not isinstance(rid, str) or not is_entity_id(rid, IdPrefix.LIBRARY_ENTRY):
                raise DomainValidationError(
                    "related entry ID is malformed",
                    code="invalid_related_entry",
                )
            if self_id is not None and rid == self_id:
                raise DomainValidationError(
                    "an entry cannot relate to itself",
                    code="self_related_entry",
                )
            try:
                target = self._store.get_entry(rid)
            except EntryNotFoundError:
                target = None
            if target is None or self.right(principal, target) is None:
                raise EntryNotFoundError("library entry not found", details={})
        return unique

    # ================================================================== reads

    @staticmethod
    def _body_text(
        kind: KnowledgeKind,
        *,
        script: ScriptVersion | None,
        blog: BlogContent | None,
        video_demo: VideoDemoContent | None,
        presentation: PresentationContent | None,
    ) -> str:
        if kind is KnowledgeKind.SCENARIO:
            return script.markdown if script else ""
        if kind is KnowledgeKind.BLOG and blog is not None:
            parts: list[str] = []
            for block in blog.blocks:
                if isinstance(block, BlogTextBlock):
                    parts.append(block.markdown)
                elif isinstance(block, BlogVideoBlock) and block.caption:
                    parts.append(block.caption)
                elif isinstance(block, BlogDocumentBlock) and block.title:
                    parts.append(block.title)
                elif isinstance(block, BlogImageBlock):
                    if block.alt:
                        parts.append(block.alt)
                    if block.caption:
                        parts.append(block.caption)
            return " ".join(parts)
        if kind is KnowledgeKind.VIDEO_DEMO and video_demo is not None:
            return " ".join([video_demo.description, *(c.title for c in video_demo.chapters)])
        if kind is KnowledgeKind.PRESENTATION and presentation is not None:
            return " ".join(f"{s.title} {s.notes}".strip() for s in presentation.outline.slides)
        return ""

    def _text_of(
        self, entry: Entry, version: EntryVersion | None, script: ScriptVersion | None
    ) -> str:
        if version is not None:
            m = version.metadata
            body = self._body_text(
                entry.kind,
                script=script,
                blog=version.blog,
                video_demo=version.video_demo,
                presentation=version.presentation,
            )
        else:
            assert entry.draft is not None
            m = entry.draft.metadata
            body = self._body_text(
                entry.kind,
                script=script,
                blog=entry.draft.blog,
                video_demo=entry.draft.video_demo,
                presentation=entry.draft.presentation,
            )
        return " ".join([m.title, m.summary, m.category, *m.tags, *m.products, body])

    def _latest_script(self, entry_id: str) -> ScriptVersion | None:
        scripts = self._store.scripts(entry_id)
        return scripts[-1] if scripts else None

    def _published_asset_ids(self, entry_id: str) -> frozenset[str]:
        ids: set[str] = set()
        for ver in self._store.versions(entry_id):
            ids |= ver.referenced_asset_ids()
        return frozenset(ids)

    def _visible_assets(
        self, principal: Principal, entry: Entry, right: Right
    ) -> tuple[Asset, ...]:
        all_assets = self._store.assets(entry.id)
        if (
            entry.kind is KnowledgeKind.SCENARIO
            or right.covers(Right.EDIT)
            or self.is_manager(principal, entry)
        ):
            return all_assets
        published_ids = self._published_asset_ids(entry.id)
        return tuple(a for a in all_assets if a.id in published_ids)

    def _display_metadata(self, entry: Entry) -> EntryMetadata:
        if entry.current_version >= 1:
            return self._store.version(entry.id, entry.current_version).metadata
        assert entry.draft is not None
        return entry.draft.metadata

    def _related_for(self, principal: Principal, entry: Entry) -> tuple[RelatedEntry, ...]:
        visible: list[RelatedEntry] = []
        for rid in entry.related_entry_ids:
            try:
                target = self._store.get_entry(rid)
            except EntryNotFoundError:
                continue
            held = self.right(principal, target)
            if held is None:
                continue
            meta = self._display_metadata(target)
            visible.append(
                RelatedEntry(
                    id=target.id,
                    kind=target.kind,
                    status=target.status,
                    title=meta.title,
                    summary=meta.summary,
                    category=meta.category,
                    right=held,
                )
            )
        return tuple(visible)

    def list(
        self,
        principal: Principal,
        *,
        kind: KnowledgeKind | None = None,
        category: str | None = None,
        product: str | None = None,
        tag: str | None = None,
        difficulty: str | None = None,
        status: EntryStatus | None = None,
        q: str | None = None,
    ) -> tuple[EntryRow, ...]:
        """Entries the caller may view (tenant's, and platform-wide ones), filtered. Without a
        ``status`` filter only published entries are listed; the owner's and the curators' own
        drafts and unpublished entries appear with ``status=draft`` or ``status=unpublished``.
        Order: title (case-insensitive), then ID."""
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.list")
        wanted = status or EntryStatus.PUBLISHED
        needle = q.strip().lower() if q is not None and q.strip() else None
        rows: list[EntryRow] = []
        for entry in self._store.entries_for(principal.tenant):
            right = self.right(principal, entry)
            if right is None or entry.status is not wanted:
                continue
            if kind is not None and entry.kind is not kind:
                continue
            version = (
                self._store.version(entry.id, entry.current_version)
                if entry.current_version >= 1
                else None
            )
            m = version.metadata if version is not None else entry.draft.metadata  # type: ignore[union-attr]
            if category is not None and m.category != category:
                continue
            if product is not None and product not in m.products:
                continue
            if tag is not None and tag not in m.tags:
                continue
            if difficulty is not None and m.difficulty != difficulty:
                continue
            script = self._latest_script(entry.id) if entry.kind is KnowledgeKind.SCENARIO else None
            text = self._text_of(entry, version, script)
            if needle is not None and needle not in text.lower():
                continue
            rows.append(EntryRow(entry, version, right, text))
        rows.sort(key=lambda r: (r.metadata.title.lower(), r.entry.id))
        return tuple(rows)

    def counts(
        self,
        principal: Principal,
        *,
        category: str | None = None,
        product: str | None = None,
        tag: str | None = None,
        difficulty: str | None = None,
        status: EntryStatus | None = None,
        q: str | None = None,
    ) -> KindCounts:
        """Counts per kind over ONLY the entries visible to ``principal``."""
        rows = self.list(
            principal,
            category=category,
            product=product,
            tag=tag,
            difficulty=difficulty,
            status=status,
            q=q,
        )
        tallies: dict[KnowledgeKind, int] = {k: 0 for k in KnowledgeKind}
        for row in rows:
            tallies[row.entry.kind] += 1
        return KindCounts(total=len(rows), by_kind=tallies)

    def get(self, principal: Principal, entry_id: str) -> EntryDetail:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.get")
        entry, right = self._entry(principal, entry_id)
        return self._detail(principal, entry, right)

    def _detail(self, principal: Principal, entry: Entry, right: Right) -> EntryDetail:
        manage = entry.tenant == principal.tenant and (
            entry.owner == principal.id or self.is_manager(principal, entry)
        )
        version = (
            self._store.version(entry.id, entry.current_version)
            if entry.current_version >= 1
            else None
        )
        show_draft = entry.draft if (right.covers(Right.EDIT) or manage) else None
        return EntryDetail(
            entry=entry,
            version=version,
            right=right,
            manage=manage,
            script=self._latest_script(entry.id) if entry.kind is KnowledgeKind.SCENARIO else None,
            assets=self._visible_assets(principal, entry, right),
            related_entries=self._related_for(principal, entry),
            draft=show_draft,
        )

    def versions(self, principal: Principal, entry_id: str) -> tuple[EntryVersion, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.versions")
        entry, _ = self._entry(principal, entry_id)
        return self._store.versions(entry.id)

    def version(self, principal: Principal, entry_id: str, number: int) -> EntryVersion:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.versions")
        entry, _ = self._entry(principal, entry_id)
        return self._store.version(entry.id, number)

    # ======================================================= drafts & publishing

    def create_draft(
        self,
        principal: Principal,
        *,
        kind: KnowledgeKind,
        metadata: EntryMetadata | Mapping[str, Any],
        sharing: EntrySharing | Mapping[str, Any] | None = None,
        blog: BlogContent | Mapping[str, Any] | None = None,
        video_demo: VideoDemoContent | Mapping[str, Any] | None = None,
        presentation: PresentationContent | Mapping[str, Any] | None = None,
        related_entry_ids: Sequence[str] = (),
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Create a draft entry of kind ``blog``, ``video_demo`` or ``presentation`` (visible only
        to its owner and the tenant's curators until published)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.draft.create")
        with self._lock, self._attempt("knowledge.draft.create", principal, "-", cid):
            if kind is KnowledgeKind.SCENARIO:
                raise DomainValidationError(
                    "scenario entries are published from an approved scenario revision",
                    code="kind_not_draftable",
                    details={"kind": kind.value},
                )
            parsed_sharing = self._parse_sharing(sharing)
            self._check_sharing(principal, parsed_sharing, kind=kind)
            meta = self._metadata(metadata)
            rel = self._check_related(principal, None, related_entry_ids)
            draft = self._build_draft(
                entry_id=None,
                kind=kind,
                meta=meta,
                principal=principal,
                blog=blog,
                video_demo=video_demo,
                presentation=presentation,
            )
            now = self._clock.now()
            entry = Entry(
                id=self._ids.new_id(IdPrefix.LIBRARY_ENTRY),
                kind=kind,
                tenant=principal.tenant,
                owner=principal.id,
                created_at=now,
                updated_at=now,
                status=EntryStatus.DRAFT,
                sharing=parsed_sharing,
                current_version=0,
                draft=draft,
                related_entry_ids=rel,
            )
            self._store.create_draft(entry)
            self._emit(
                "knowledge.draft.create",
                entry.id,
                principal,
                cid,
                details={
                    "kind": kind.value,
                    "audience": parsed_sharing.audience.value,
                    "right": parsed_sharing.right.value,
                },
            )
            return self._detail(principal, entry, Right.EDIT)

    def save_draft(
        self,
        principal: Principal,
        entry_id: str,
        *,
        metadata: EntryMetadata | Mapping[str, Any],
        blog: BlogContent | Mapping[str, Any] | None = None,
        video_demo: VideoDemoContent | Mapping[str, Any] | None = None,
        presentation: PresentationContent | Mapping[str, Any] | None = None,
        related_entry_ids: Sequence[str] | None = None,
        expected_revision: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Replace the working draft of a ``blog``, ``video_demo`` or ``presentation`` entry. On an
        already-published entry, the published version remains immutable for readers until
        :meth:`publish_draft` publishes the staged draft as the next version."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.draft.save")
        with self._lock, self._attempt("knowledge.draft.save", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            if entry.kind is KnowledgeKind.SCENARIO:
                raise EntryStateError(
                    "scenario entries are versioned from scenario revisions",
                    code="draft_not_supported_for_kind",
                    details={"kind": entry.kind.value},
                )
            if expected_revision is not None and expected_revision != entry.revision:
                raise EntryVersionConflictError(
                    f"entry {entry.id} changed: its current revision is {entry.revision}",
                    details={"entry_id": entry.id, "current_revision": entry.revision},
                )
            meta = self._metadata(metadata)
            draft = self._build_draft(
                entry_id=entry.id,
                kind=entry.kind,
                meta=meta,
                principal=principal,
                blog=blog,
                video_demo=video_demo,
                presentation=presentation,
            )
            rel = (
                self._check_related(principal, entry.id, related_entry_ids)
                if related_entry_ids is not None
                else entry.related_entry_ids
            )
            updated = entry.evolve(
                draft=draft,
                related_entry_ids=rel,
                updated_at=self._clock.now(),
                revision=entry.revision + 1,
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(
                "knowledge.draft.save",
                entry.id,
                principal,
                cid,
                details={"kind": entry.kind.value, "revision": updated.revision},
            )
            return self._detail(principal, updated, right)

    def publish_draft(
        self,
        principal: Principal,
        entry_id: str,
        *,
        change_note: str | None = None,
        expected_version: int | None = None,
        expected_revision: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Publish a draft entry as immutable version 1, or publish staged draft edits on an
        existing entry as the next immutable version."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.publish")
        with self._lock, self._attempt("knowledge.publish", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            if entry.kind is KnowledgeKind.SCENARIO:
                raise EntryStateError(
                    "scenario entries publish from scenario revisions",
                    code="draft_not_supported_for_kind",
                    details={"kind": entry.kind.value},
                )
            if expected_version is not None and expected_version != entry.current_version:
                raise EntryVersionConflictError(
                    f"entry {entry.id} is at version {entry.current_version}",
                    details={"current_version": entry.current_version},
                )
            if expected_revision is not None and expected_revision != entry.revision:
                raise EntryVersionConflictError(
                    f"entry {entry.id} changed: its current revision is {entry.revision}",
                    details={"entry_id": entry.id, "current_revision": entry.revision},
                )
            if entry.draft is None:
                raise EntryStateError(
                    "there are no draft changes to publish",
                    code="no_draft_changes",
                    details={"status": entry.status.value, "version": entry.current_version},
                )
            draft = entry.draft
            if entry.kind is KnowledgeKind.BLOG:
                assert draft.blog is not None
                self._validate_blog_refs(entry.id, draft.blog)
            elif entry.kind is KnowledgeKind.VIDEO_DEMO:
                assert draft.video_demo is not None
                if draft.video_demo.video is None:
                    raise DomainValidationError(
                        "a video demo requires exactly one video before publishing",
                        code="video_required",
                    )
                self._validate_video_demo_refs(entry.id, draft.video_demo)
            elif entry.kind is KnowledgeKind.PRESENTATION:
                assert draft.presentation is not None
                if draft.presentation.deck_asset_id is None:
                    raise DomainValidationError(
                        "a presentation requires a deck before publishing",
                        code="presentation_deck_required",
                    )
                self._validate_presentation_refs(entry.id, draft.presentation)

            meta = draft.metadata
            if change_note is not None:
                try:
                    cleaned_note = clean_text(change_note[:1000], "change note", multiline=True)
                except Exception as exc:
                    raise DomainValidationError(
                        "the change note holds control characters or looks like a credential",
                        code="change_note_invalid",
                    ) from exc
                meta = meta.evolve(change_note=cleaned_note)

            digest = canonical_hash(
                {
                    "kind": entry.kind.value,
                    "metadata": meta,
                    "blog": draft.blog,
                    "video_demo": draft.video_demo,
                    "presentation": draft.presentation,
                }
            )
            number = entry.current_version + 1
            now = self._clock.now()
            version = EntryVersion(
                entry_id=entry.id,
                number=number,
                kind=entry.kind,
                metadata=meta,
                author=principal.id,
                published_at=now,
                revision_digest=digest,
                blog=draft.blog,
                video_demo=draft.video_demo,
                presentation=draft.presentation,
            )
            updated = entry.evolve(
                status=EntryStatus.PUBLISHED,
                current_version=number,
                draft=None,
                updated_at=now,
                revision=entry.revision + 1,
            )
            self._store.add_version(updated, version, expected_revision=entry.revision)
            self._emit(
                "knowledge.publish" if number == 1 else "knowledge.version",
                entry.id,
                principal,
                cid,
                details={"kind": entry.kind.value, "version": number, "digest": digest},
            )
            return self._detail(principal, updated, right)

    def delete_draft(
        self,
        principal: Principal,
        entry_id: str,
        *,
        expected_revision: int | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Delete a draft entry, removing all its assets/uploads and freeing tenant quota."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.draft.delete")
        with self._lock, self._attempt("knowledge.draft.delete", principal, entry_id, cid):
            entry, _ = self._entry(principal, entry_id, Right.VIEW, manage=True)
            if entry.status is not EntryStatus.DRAFT:
                raise EntryStateError(
                    "only a draft entry can be deleted; unpublish a published entry instead",
                    code="entry_not_draft",
                    details={"status": entry.status.value},
                )
            rev = expected_revision if expected_revision is not None else entry.revision
            if rev != entry.revision:
                raise EntryVersionConflictError(
                    f"entry {entry.id} changed: its current revision is {entry.revision}",
                    details={"entry_id": entry.id, "current_revision": entry.revision},
                )
            for up in self._store.uploads_for(entry.tenant):
                if up.entry_id == entry.id:
                    self._blobs.discard_stage(up.id)
            removed = self._store.delete_draft(entry.id, expected_revision=rev)
            for digest in sorted({a.digest for a in removed}):
                if not self._store.digest_in_use(digest):
                    self._blobs.delete(digest)
            self._emit(
                "knowledge.draft.delete",
                entry.id,
                principal,
                cid,
                details={
                    "kind": entry.kind.value,
                    "removed_assets": len(removed),
                    "freed_bytes": sum(a.size for a in removed),
                },
            )

    def publish(
        self,
        principal: Principal,
        *,
        scenario_id: str,
        metadata: EntryMetadata | Mapping[str, Any],
        revision_id: str | None = None,
        sharing: EntrySharing | Mapping[str, Any] | None = None,
        script_markdown: str | None = None,
        related_entry_ids: Sequence[str] = (),
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Publish an approved revision of a scenario the caller owns (or administers) as a new
        library entry, version 1. Needs ``knowledge.publish`` (and ``knowledge.manage`` for the
        platform audience)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.publish")
        with self._lock, self._attempt("knowledge.publish", principal, scenario_id, cid):
            parsed_sharing = self._parse_sharing(sharing)
            self._check_sharing(principal, parsed_sharing, kind=KnowledgeKind.SCENARIO)
            meta = self._metadata(metadata)
            if script_markdown is not None:
                script_markdown = self._check_script_text(script_markdown)
            rel = self._check_related(principal, None, related_entry_ids)
            caller = Caller.of(principal)
            detail = self._scenarios.get(caller, scenario_id)  # the one scenario 404
            if not self._scenarios.can_manage(caller, detail.scenario):
                raise PolicyDeniedError(
                    "only the owner or an administrator may publish a scenario",
                    code="scenario_right_required",
                )
            revision = self._scenarios.approved_revision(caller, scenario_id, revision_id)
            version = self._snapshot(
                self._ids.new_id(IdPrefix.LIBRARY_ENTRY),
                1,
                meta,
                principal,
                scenario_id,
                revision,
                detail.scenario.layout,
            )
            now = self._clock.now()
            entry = Entry(
                id=version.entry_id,
                kind=KnowledgeKind.SCENARIO,
                tenant=principal.tenant,
                owner=principal.id,
                created_at=now,
                updated_at=now,
                sharing=parsed_sharing,
                related_entry_ids=rel,
            )
            script = (
                self._script_record(entry.id, 1, script_markdown, principal, "first version")
                if script_markdown
                else None
            )
            self._store.publish(entry, version, script)
            self._emit(
                "knowledge.publish",
                entry.id,
                principal,
                cid,
                details={
                    "kind": KnowledgeKind.SCENARIO.value,
                    "scenario_id": scenario_id,
                    "revision_id": revision.id,
                    "digest": version.revision_digest,
                    "audience": parsed_sharing.audience.value,
                    "right": parsed_sharing.right.value,
                },
            )
            return self._detail(principal, entry, Right.EDIT)

    def _snapshot(
        self,
        entry_id: str,
        number: int,
        meta: EntryMetadata,
        principal: Principal,
        scenario_id: str,
        revision: Any,
        layout: CanvasLayout,
    ) -> EntryVersion:
        topology = revision.topology.without_layout()
        if topology.compute_hash() != revision.content_hash:
            raise InvariantViolationError(
                "the approved revision does not match its content hash",
                code="revision_digest_mismatch",
            )
        return EntryVersion(
            entry_id=entry_id,
            number=number,
            kind=KnowledgeKind.SCENARIO,
            metadata=meta,
            author=principal.id,
            published_at=self._clock.now(),
            source_scenario_id=scenario_id,
            source_revision_id=revision.id,
            revision_digest=revision.content_hash,
            topology=topology,
            layout=layout,
        )

    def new_version(
        self,
        principal: Principal,
        entry_id: str,
        *,
        metadata: EntryMetadata | Mapping[str, Any],
        revision_id: str | None = None,
        use_latest: bool = False,
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Publish the next version. For ``scenario`` entries it re-uses the pinned snapshot by
        default (or re-snapshots with ``revision_id`` / ``use_latest``); for published entries of
        other kinds it creates the next immutable version carrying forward the current content (or
        staged draft) with updated metadata. Needs *edit* and ``knowledge.publish``."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.version")
        with self._lock, self._attempt("knowledge.version", principal, entry_id, cid):
            entry, _ = self._entry(principal, entry_id, Right.EDIT)
            if entry.status is EntryStatus.DRAFT:
                raise EntryStateError(
                    "a draft entry must be published first",
                    code="entry_not_published",
                    details={"status": entry.status.value},
                )
            if expected_version is not None and expected_version != entry.current_version:
                raise EntryVersionConflictError(
                    f"entry {entry.id} is at version {entry.current_version}",
                    details={"current_version": entry.current_version},
                )
            meta = self._metadata(metadata)
            current = self._store.version(entry.id, entry.current_version)
            number = entry.current_version + 1
            if entry.kind is not KnowledgeKind.SCENARIO:
                if revision_id is not None or use_latest:
                    raise DomainValidationError(
                        "scenario revisions apply only to scenario entries",
                        code="scenario_not_allowed_for_kind",
                        details={"kind": entry.kind.value},
                    )
                blog = entry.draft.blog if entry.draft is not None else current.blog
                vd = entry.draft.video_demo if entry.draft is not None else current.video_demo
                pres = entry.draft.presentation if entry.draft is not None else current.presentation
                if entry.kind is KnowledgeKind.VIDEO_DEMO and (vd is None or vd.video is None):
                    raise DomainValidationError(
                        "a video demo requires a video before publishing",
                        code="video_required",
                    )
                if entry.kind is KnowledgeKind.PRESENTATION:
                    if pres is None or pres.deck_asset_id is None:
                        raise DomainValidationError(
                            "a presentation requires a deck before publishing",
                            code="presentation_deck_required",
                        )
                    self._validate_presentation_refs(entry.id, pres)
                digest = canonical_hash(
                    {
                        "kind": entry.kind.value,
                        "metadata": meta,
                        "blog": blog,
                        "video_demo": vd,
                        "presentation": pres,
                    }
                )
                version = EntryVersion(
                    entry_id=entry.id,
                    number=number,
                    kind=entry.kind,
                    metadata=meta,
                    author=principal.id,
                    published_at=self._clock.now(),
                    revision_digest=digest,
                    blog=blog,
                    video_demo=vd,
                    presentation=pres,
                )
            elif revision_id is None and not use_latest:
                version = EntryVersion(
                    entry_id=entry.id,
                    number=number,
                    kind=KnowledgeKind.SCENARIO,
                    metadata=meta,
                    author=principal.id,
                    published_at=self._clock.now(),
                    source_scenario_id=current.source_scenario_id,
                    source_revision_id=current.source_revision_id,
                    revision_digest=current.revision_digest,
                    topology=current.topology,
                    layout=current.layout,
                )
            else:
                assert current.source_scenario_id is not None
                caller = Caller.of(principal)
                detail = self._scenarios.get(caller, current.source_scenario_id)
                if not self._scenarios.can_manage(caller, detail.scenario):
                    raise PolicyDeniedError(
                        "only the owner or an administrator of the source scenario may re-publish",
                        code="scenario_right_required",
                    )
                revision = self._scenarios.approved_revision(
                    caller, current.source_scenario_id, revision_id
                )
                version = self._snapshot(
                    entry.id,
                    number,
                    meta,
                    principal,
                    current.source_scenario_id,
                    revision,
                    detail.scenario.layout,
                )
            updated = entry.evolve(
                current_version=number,
                draft=None,
                updated_at=self._clock.now(),
                revision=entry.revision + 1,
                status=EntryStatus.PUBLISHED if entry.published else entry.status,
            )
            self._store.add_version(updated, version, expected_revision=entry.revision)
            audit_details: dict[str, Any] = {
                "kind": entry.kind.value,
                "version": number,
                "digest": version.revision_digest,
            }
            if version.source_revision_id is not None:
                audit_details["revision_id"] = version.source_revision_id
            self._emit("knowledge.version", entry.id, principal, cid, details=audit_details)
            return self._detail(principal, updated, Right.EDIT)

    # ===================================================== lifecycle & related

    def set_sharing(
        self,
        principal: Principal,
        entry_id: str,
        sharing: EntrySharing | Mapping[str, Any],
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Change audience and right (owner or curator; the platform audience needs
        ``knowledge.manage``, and ``use`` is offered only for ``scenario`` entries)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.sharing")
        with self._lock, self._attempt("knowledge.sharing", principal, entry_id, cid):
            entry, held = self._entry(principal, entry_id, Right.VIEW, manage=True)
            parsed = self._parse_sharing(sharing)
            self._check_sharing(principal, parsed, kind=entry.kind)
            updated = entry.evolve(
                sharing=parsed, updated_at=self._clock.now(), revision=entry.revision + 1
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(
                "knowledge.sharing",
                entry.id,
                principal,
                cid,
                details={
                    "audience": parsed.audience.value,
                    "right": parsed.right.value,
                    "users": len(parsed.users),
                },
            )
            return self._detail(principal, updated, self.right(principal, updated) or held)

    def set_related(
        self,
        principal: Principal,
        entry_id: str,
        related_entry_ids: Sequence[str],
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Replace the related-entries list on an entry (needs *edit* and ``knowledge.publish``)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.related")
        with self._lock, self._attempt("knowledge.related", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            rel = self._check_related(principal, entry.id, related_entry_ids)
            updated = entry.evolve(
                related_entry_ids=rel,
                updated_at=self._clock.now(),
                revision=entry.revision + 1,
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(
                "knowledge.related",
                entry.id,
                principal,
                cid,
                details={"count": len(rel)},
            )
            return self._detail(principal, updated, right)

    def unpublish(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        """Hide the entry from new use and from every reader but its owner and the curators.
        Scenarios already copied from it, and their recorded origin, are untouched."""
        return self._set_status(principal, entry_id, EntryStatus.UNPUBLISHED, correlation_id)

    def republish(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        return self._set_status(principal, entry_id, EntryStatus.PUBLISHED, correlation_id)

    def _set_status(
        self, principal: Principal, entry_id: str, status: EntryStatus, correlation_id: str | None
    ) -> EntryDetail:
        action = (
            "knowledge.unpublish" if status is EntryStatus.UNPUBLISHED else "knowledge.republish"
        )
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_VIEW, action)
        with self._lock, self._attempt(action, principal, entry_id, cid):
            entry, held = self._entry(principal, entry_id, Right.VIEW, manage=True)
            if entry.status is EntryStatus.DRAFT:
                raise EntryStateError(
                    "a draft entry must be published first",
                    code="entry_not_published",
                    details={"status": entry.status.value},
                )
            if entry.status is status:
                raise EntryStateError(
                    f"the entry is already {status.value}", details={"status": status.value}
                )
            updated = entry.evolve(
                status=status, updated_at=self._clock.now(), revision=entry.revision + 1
            )
            self._store.update_entry(updated, expected_revision=entry.revision)
            self._emit(action, entry.id, principal, cid, details={"status": status.value})
            return self._detail(principal, updated, self.right(principal, updated) or held)

    # ================================================================== use

    def snapshot(self, entry_id: str, *, principal: Principal) -> LibrarySnapshot:
        """The scenario service's library hook (:class:`~cyberrange.scenarios.LibraryLookup`):
        the current snapshot of a *published* ``scenario`` entry if ``principal`` holds
        ``knowledge.view`` and the *use* right through the entry's audience; an invisible entry
        is ``EntryNotFoundError``, and a visible non-``scenario`` entry is refused with
        ``use_not_supported_for_kind``."""
        try:
            entry = self._store.get_entry(entry_id)
        except EntryNotFoundError:
            raise EntryNotFoundError("library entry not found", details={}) from None
        if not self._holds(principal, KNOWLEDGE_VIEW):
            raise EntryNotFoundError("library entry not found", details={})
        visible_right = self.right(principal, entry)
        if visible_right is None:
            raise EntryNotFoundError("library entry not found", details={})
        if entry.kind is not KnowledgeKind.SCENARIO:
            self._emit(
                "knowledge.use",
                entry.id,
                principal,
                self._correlation(None),
                outcome=AuditOutcome.FAILURE,
                details={"reason": "use_not_supported_for_kind", "kind": entry.kind.value},
            )
            raise EntryStateError(
                "only scenario entries can be used as a scenario",
                code="use_not_supported_for_kind",
                details={"kind": entry.kind.value},
            )
        tenant, user = principal.tenant, principal.id
        held = self.audience_right(tenant, user, entry)
        if not entry.published or held is None or not held.covers(Right.USE):
            raise EntryNotFoundError("library entry not found", details={})
        version = self._store.version(entry.id, entry.current_version)
        assert version.topology is not None
        if version.topology.compute_hash() != version.revision_digest:
            raise InvariantViolationError(
                f"entry {entry.id} no longer matches its pinned digest",
                code="entry_corrupt",
                details={"entry_id": entry.id},
            )
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=user,
                action="knowledge.use",
                subject_type=SUBJECT,
                subject_id=entry.id,
                tenant=tenant,
                correlation_id=self._correlation(None),
                details={"version": version.number, "digest": version.revision_digest},
            )
        )
        meta = version.metadata
        return LibrarySnapshot(
            entry_id=entry.id,
            title=meta.title,
            topology=version.topology,
            summary=meta.summary,
            tags=meta.tags,
            layout=version.layout,
        )

    def use_right(self, principal: Principal, entry_id: str) -> EntryDetail:
        """Check that the caller may use the entry (the *use* right on a published ``scenario``
        entry) and return it; the one 404 for an invisible entry, ``use_not_supported_for_kind``
        for a visible non-``scenario`` entry, and 403 for view-only."""
        cid = self._correlation(None)
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.use")
        entry, _ = self._entry(principal, entry_id, Right.VIEW)
        if entry.kind is not KnowledgeKind.SCENARIO:
            self._emit(
                "knowledge.use",
                entry.id,
                principal,
                cid,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "use_not_supported_for_kind", "kind": entry.kind.value},
            )
            raise EntryStateError(
                "only scenario entries can be used or launched",
                code="use_not_supported_for_kind",
                details={"kind": entry.kind.value},
            )
        entry, right = self._entry(principal, entry_id, Right.USE)
        if not entry.published:
            raise EntryNotFoundError("library entry not found", details={})
        return self._detail(principal, entry, right)

    # ================================================================== demo script

    def _script_record(
        self, entry_id: str, number: int, markdown: str, principal: Principal, note: str
    ) -> ScriptVersion:
        return ScriptVersion(
            entry_id=entry_id,
            number=number,
            markdown=markdown,
            author=principal.id,
            created_at=self._clock.now(),
            change_note=note,
            digest=canonical_hash({"markdown": markdown}),
        )

    def set_script(
        self,
        principal: Principal,
        entry_id: str,
        markdown: str,
        *,
        change_note: str = "",
        expected_version: int | None = None,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Save the demo script as the next version (needs *edit* and ``knowledge.publish``).
        Saving identical text changes nothing. ``expected_version`` is the script version the
        caller edited (0 for none); a stale one is a conflict."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.script")
        with self._lock, self._attempt("knowledge.script", principal, entry_id, cid):
            text = self._check_script_text(markdown)
            note = clean_text(change_note[:1000], "change note", multiline=True)
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            if entry.kind is not KnowledgeKind.SCENARIO:
                raise EntryStateError(
                    "demo scripts belong to scenario entries",
                    code="script_not_supported_for_kind",
                    details={"kind": entry.kind.value},
                )
            latest = self._latest_script(entry.id)
            current = latest.number if latest else 0
            if expected_version is not None and expected_version != current:
                raise EntryVersionConflictError(
                    "the script was changed meanwhile",
                    details={"current_script_version": current},
                )
            if latest is None or latest.markdown != text:
                self._store.add_script(
                    self._script_record(entry.id, current + 1, text, principal, note)
                )
                self._emit(
                    "knowledge.script",
                    entry.id,
                    principal,
                    cid,
                    details={"script_version": current + 1, "bytes": len(text.encode("utf-8"))},
                )
            return self._detail(principal, entry, right)

    def scripts(self, principal: Principal, entry_id: str) -> tuple[ScriptVersion, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.script")
        entry, _ = self._entry(principal, entry_id)
        return self._store.scripts(entry.id)

    def script(
        self, principal: Principal, entry_id: str, number: int | None = None
    ) -> ScriptVersion:
        """The script (latest, or version ``number``); an entry with none is a 404 as well."""
        scripts = self.scripts(principal, entry_id)
        chosen = [s for s in scripts if number is None or s.number == number]
        if not chosen:
            raise EntryNotFoundError("library entry not found", details={})
        return chosen[-1] if number is None else chosen[0]

    @staticmethod
    def render(script: ScriptVersion) -> str:
        """The script as safe HTML (see :mod:`cyberrange.knowledge.markdown`)."""
        return render_markdown(script.markdown)

    @staticmethod
    def render_text(markdown: str) -> str:
        """Markdown text (blog text block or video demo description) rendered as safe HTML."""
        return render_markdown(markdown)

    # ================================================================== video and assets

    def set_video_link(
        self,
        principal: Principal,
        entry_id: str,
        url: str,
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Set the demo video to an external link (stored as text, never fetched)."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.video")
        with self._lock, self._attempt("knowledge.video", principal, entry_id, cid):
            link = self.validate_link(url)
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            if entry.kind is not KnowledgeKind.SCENARIO:
                raise EntryStateError(
                    "set videos through draft content for this entry kind",
                    code="video_route_for_scenario_only",
                    details={"kind": entry.kind.value},
                )
            updated = self._replace_video(entry, VideoRef(kind="link", url=link))
            self._emit("knowledge.video", entry.id, principal, cid, details={"kind": "link"})
            return self._detail(principal, updated, right)

    def clear_video(
        self, principal: Principal, entry_id: str, *, correlation_id: str | None = None
    ) -> EntryDetail:
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.video")
        with self._lock, self._attempt("knowledge.video", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            if entry.kind is not KnowledgeKind.SCENARIO:
                raise EntryStateError(
                    "set videos through draft content for this entry kind",
                    code="video_route_for_scenario_only",
                    details={"kind": entry.kind.value},
                )
            updated = self._replace_video(entry, None)
            self._emit("knowledge.video", entry.id, principal, cid, details={"kind": "none"})
            return self._detail(principal, updated, right)

    def _replace_video(self, entry: Entry, video: VideoRef | None) -> Entry:
        previous = entry.video
        updated = entry.evolve(
            video=video, updated_at=self._clock.now(), revision=entry.revision + 1
        )
        self._store.update_entry(updated, expected_revision=entry.revision)
        if (
            previous is not None
            and previous.asset_id is not None
            and (video is None or video.asset_id != previous.asset_id)
        ):
            self._drop_asset(entry.id, previous.asset_id)
        return updated

    def _drop_asset(self, entry_id: str, asset_id: str) -> None:
        asset = self._store.asset(entry_id, asset_id)
        self._store.delete_asset(asset_id)
        if not self._store.digest_in_use(asset.digest):
            self._blobs.delete(asset.digest)

    def _limit_for(self, kind: AssetKind, declared: str = "") -> int:
        limits = self._limits
        if kind == "video":
            return limits.max_video_bytes
        if declared in PRESENTATION_TYPES or kind == "presentation":
            return limits.max_presentation_bytes
        if kind == "document" or declared == OOXML_DOCX_TYPE:
            return limits.max_document_bytes
        return limits.max_attachment_bytes

    @staticmethod
    def _allowed_declarations(kind: AssetKind) -> frozenset[str]:
        if kind == "video":
            return VIDEO_TYPES
        if kind == "image":
            return IMAGE_TYPES
        if kind == "document":
            return DOCUMENT_TYPES | TEXT_DECLARATIONS
        return ATTACHMENT_TYPES | TEXT_DECLARATIONS

    @staticmethod
    def _matches_upload_kind(kind: AssetKind, actual: str) -> bool:
        if kind == "video":
            return actual in VIDEO_TYPES
        if kind == "image":
            return actual in IMAGE_TYPES
        if kind == "document":
            return actual in DOCUMENT_TYPES
        return actual in ATTACHMENT_TYPES

    def _reject(
        self, principal: Principal, entry_id: str, cid: str, code: str, message: str
    ) -> UploadRejectedError:
        self._emit(
            "knowledge.upload.reject",
            entry_id,
            principal,
            cid,
            outcome=AuditOutcome.FAILURE,
            details={"reason": code},
        )
        return UploadRejectedError(message, code=code)

    def begin_upload(
        self,
        principal: Principal,
        entry_id: str,
        *,
        kind: AssetKind,
        name: str,
        declared_type: str,
        size: int,
        correlation_id: str | None = None,
    ) -> Upload:
        """Start a chunked upload of a video, image, document or attachment. The declared size
        and type are checked now (limit, allow-list, quota) and the bytes again as they arrive."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, entry_id, cid):
            entry, _ = self._entry(principal, entry_id, Right.EDIT)
            if kind not in ("video", "attachment", "image", "document") or size < 1:
                raise self._reject(principal, entry.id, cid, "upload_invalid", "invalid upload")
            declared = declared_type.split(";", 1)[0].strip().lower()
            limits = self._limits
            limit = self._limit_for(kind, declared)
            if size > limit:
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "upload_too_large",
                    f"a {kind} is at most {limit} bytes",
                )
            if declared not in self._allowed_declarations(kind):
                raise self._reject(
                    principal, entry.id, cid, "type_not_allowed", "that file type is not allowed"
                )
            if len(self._store.assets(entry.id)) >= limits.max_assets_per_entry:
                raise self._reject(
                    principal, entry.id, cid, "too_many_assets", "the entry holds too many assets"
                )
            self._reap_expired(entry.tenant, principal, cid)
            if len(self._store.uploads_for(entry.tenant)) >= limits.max_uploads_per_tenant:
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "too_many_uploads",
                    "too many uploads are in progress; finish or abort one first",
                )
            self._check_quota(entry.tenant, size, limits=limits)
            now = self._clock.now()
            upload = Upload(
                id=self._ids.new_id(IdPrefix.ASSET),
                entry_id=entry.id,
                tenant=entry.tenant,
                owner=principal.id,
                kind=kind,
                name=safe_filename(name),
                declared_type=declared,
                declared_size=size,
                created_at=now,
                expires_at=now + timedelta(seconds=limits.upload_ttl_seconds),
            )
            self._store.add_upload(upload)
            self._blobs.stage(upload.id)
            self._emit(
                "knowledge.upload.begin",
                entry.id,
                principal,
                cid,
                details={"asset_id": upload.id, "kind": kind, "size": size},
            )
            return upload

    def _is_expired(self, upload: Upload) -> bool:
        if upload.expires_at is not None:
            return upload.expires_at <= self._clock.now()
        ttl = timedelta(seconds=self._limits.upload_ttl_seconds)
        return upload.created_at + ttl <= self._clock.now()

    def _reap_expired(self, tenant: str, principal: Principal, cid: str) -> None:
        """Delete the tenant's abandoned uploads (row and staged bytes) and audit each."""
        for upload in self._store.uploads_for(tenant):
            if self._is_expired(upload):
                self._abort(upload)
                self._emit(
                    "knowledge.upload.expire",
                    upload.entry_id,
                    principal,
                    cid,
                    details={
                        "asset_id": upload.id,
                        "owner": upload.owner,
                        "size": upload.declared_size,
                    },
                )

    def _check_quota(self, tenant: str, extra: int, *, limits: Limits | None = None) -> None:
        quota_bytes = (limits or self._limits).tenant_quota_bytes
        if self._store.tenant_bytes(tenant) + extra > quota_bytes:
            raise KnowledgeQuotaError(
                "the tenant's knowledge center storage quota would be exceeded",
                details={"quota_bytes": quota_bytes},
            )

    def _upload(self, principal: Principal, upload_id: str) -> tuple[Upload, Entry]:
        """The upload of the caller (the uploader, still holding the edit right)."""
        try:
            upload = self._store.upload(upload_id)
        except CyberRangeError:
            upload = None
        if upload is None or upload.owner != principal.id or upload.tenant != principal.tenant:
            raise EntryNotFoundError("library entry not found", details={})
        if self._is_expired(upload):  # abandoned: gone, whoever asks
            self._abort(upload)
            self._emit(
                "knowledge.upload.expire",
                upload.entry_id,
                principal,
                self._correlation(None),
                details={
                    "asset_id": upload.id,
                    "owner": upload.owner,
                    "size": upload.declared_size,
                },
            )
            raise EntryNotFoundError("library entry not found", details={})
        entry, _ = self._entry(principal, upload.entry_id, Right.EDIT)
        return upload, entry

    def _abort(self, upload: Upload) -> None:
        self._blobs.discard_stage(upload.id)
        with contextlib.suppress(CyberRangeError):  # already gone
            self._store.delete_upload(upload.id)

    def append_chunk(
        self,
        principal: Principal,
        upload_id: str,
        offset: int,
        data: bytes,
        *,
        correlation_id: str | None = None,
    ) -> Upload:
        """Append the next chunk. ``offset`` must equal the bytes received so far (a repeated
        or skipped chunk is a conflict naming the real offset). A chunk past the declared size,
        over the chunk limit, or a first chunk that is not what was declared aborts the upload."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            if len(data) > self._limits.max_chunk_bytes:
                raise self._reject(
                    principal, entry.id, cid, "chunk_too_large", "the chunk is over the limit"
                )
            if offset != upload.received:
                raise EntryVersionConflictError(
                    "the chunk does not continue the upload",
                    code="upload_offset_conflict",
                    details={"received": upload.received},
                )
            if not data:
                raise self._reject(principal, entry.id, cid, "empty_chunk", "the chunk is empty")
            if upload.received + len(data) > upload.declared_size:
                self._abort(upload)
                raise self._reject(
                    principal, entry.id, cid, "upload_overrun", "more bytes than were declared"
                )
            if upload.received == 0:
                if (
                    len(data) >= 4
                    and data[:4] == b"\xd0\xcf\x11\xe0"
                    and upload.declared_type in OOXML_TYPES
                ):
                    self._abort(upload)
                    raise self._reject(
                        principal,
                        entry.id,
                        cid,
                        "office_encrypted",
                        "encrypted Office packages are not allowed",
                    )
                is_zip_prefix = data[: min(len(data), 4)] == b"PK\x03\x04"[: min(len(data), 4)]
                if not is_zip_prefix:
                    found = sniff(data[:HEAD_BYTES])
                    if (
                        found is None
                        or not check_declared(upload.declared_type, found)
                        or not self._matches_upload_kind(upload.kind, found)
                    ):
                        self._abort(upload)
                        raise self._reject(
                            principal,
                            entry.id,
                            cid,
                            "type_mismatch" if found is not None else "type_not_allowed",
                            "the content is not the declared type or is not allowed",
                        )
            path = self._blobs.stage(upload.id)
            with path.open("ab") as handle:
                handle.write(data)
            updated = upload.evolve(received=upload.received + len(data))
            self._store.update_upload(updated, expected_received=upload.received)
            return updated

    def complete_upload(
        self, principal: Principal, upload_id: str, *, correlation_id: str | None = None
    ) -> Asset:
        """Finish an upload: the whole content must have arrived, sniff to an allowed type that
        matches the declaration, and pass the size and quota checks; it is then stored by its
        SHA-256 and recorded as an asset. On a ``scenario`` entry a video becomes the entry's
        demo video; on other kinds assets stay in the entry's pool for blocks/video/poster."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            if upload.received != upload.declared_size:
                raise self._reject(
                    principal, entry.id, cid, "upload_incomplete", "not every byte has arrived"
                )
            head = self._blobs.head(upload.id, HEAD_BYTES)
            limits = self._limits
            inspection = None
            if head[:4] == b"\xd0\xcf\x11\xe0" and upload.declared_type in OOXML_TYPES:
                self._abort(upload)
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "office_encrypted",
                    "encrypted Office packages are not allowed",
                )
            if head[:4] == b"PK\x03\x04":
                staged_path = self._blobs.stage(upload.id)
                try:
                    inspection = inspect_ooxml(
                        staged_path,
                        max_bytes=upload.declared_size,
                        limits=self._ooxml_limits(limits),
                    )
                except UploadRejectedError as exc:
                    self._abort(upload)
                    raise self._reject(principal, entry.id, cid, exc.code, exc.message) from None
                found: str | None = inspection.media_type
            else:
                found = sniff(head)

            if found is None or not check_declared(upload.declared_type, found):
                self._abort(upload)
                raise self._reject(
                    principal,
                    entry.id,
                    cid,
                    "type_mismatch" if found is not None else "type_not_allowed",
                    "the content is not the declared type or is not allowed",
                )
            if not self._matches_upload_kind(upload.kind, found):
                self._abort(upload)
                raise self._reject(
                    principal, entry.id, cid, "type_mismatch", "the content does not fit the kind"
                )

            asset_outline: PresentationOutline | None = None
            new_thumb_asset: Asset | None = None
            if inspection is not None and inspection.outline is not None:
                asset_outline = inspection.outline
                if entry.kind is KnowledgeKind.PRESENTATION and inspection.thumbnail is not None:
                    thumb = inspection.thumbnail
                    thumb_digest = "sha256:" + hashlib.sha256(thumb.data).hexdigest()
                    existing_assets = self._store.assets(entry.id)
                    existing_thumb = next(
                        (
                            a
                            for a in existing_assets
                            if a.kind == "image" and a.digest == thumb_digest
                        ),
                        None,
                    )
                    if existing_thumb is not None:
                        thumb_asset_id = existing_thumb.id
                    else:
                        if len(existing_assets) + 2 > limits.max_assets_per_entry:
                            self._abort(upload)
                            raise self._reject(
                                principal,
                                entry.id,
                                cid,
                                "too_many_assets",
                                "the entry holds too many assets",
                            )
                        try:
                            self._check_quota(entry.tenant, len(thumb.data), limits=limits)
                        except KnowledgeQuotaError:
                            self._abort(upload)
                            raise
                        thumb_id = self._ids.new_id(IdPrefix.ASSET)
                        self._blobs.stage(thumb_id).write_bytes(thumb.data)
                        t_digest, t_size, _ = self._blobs.commit(thumb_id)
                        new_thumb_asset = Asset(
                            id=thumb_id,
                            entry_id=entry.id,
                            tenant=entry.tenant,
                            kind="image",
                            name=safe_filename(thumb.name),
                            media_type=thumb.media_type,
                            size=t_size,
                            digest=t_digest,
                            created_by=principal.id,
                            created_at=self._clock.now(),
                        )
                        thumb_asset_id = new_thumb_asset.id
                    asset_outline = asset_outline.evolve(thumbnail_asset_id=thumb_asset_id)

            digest, size, _ = self._blobs.commit(upload.id)
            asset = Asset(
                id=upload.id,
                entry_id=entry.id,
                tenant=entry.tenant,
                kind=upload.kind,
                name=upload.name,
                media_type=found,
                size=size,
                digest=digest,
                created_by=principal.id,
                created_at=self._clock.now(),
                outline=asset_outline,
            )
            self._store.delete_upload(upload.id)  # the quota now counts the asset, not the upload
            if new_thumb_asset is not None:
                self._store.add_asset(new_thumb_asset)
            self._store.add_asset(asset)
            if upload.kind == "video" and entry.kind is KnowledgeKind.SCENARIO:
                self._replace_video(
                    self._store.get_entry(entry.id), VideoRef(kind="asset", asset_id=asset.id)
                )
            self._emit(
                "knowledge.upload.complete",
                entry.id,
                principal,
                cid,
                details={"asset_id": asset.id, "kind": asset.kind, "size": size, "digest": digest},
            )
            return asset

    def abort_upload(
        self, principal: Principal, upload_id: str, *, correlation_id: str | None = None
    ) -> None:
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.upload")
        with self._lock, self._attempt("knowledge.upload", principal, upload_id, cid):
            upload, entry = self._upload(principal, upload_id)
            self._abort(upload)
            self._emit(
                "knowledge.upload.abort",
                entry.id,
                principal,
                cid,
                details={"asset_id": upload.id},
            )

    def remove_asset(
        self,
        principal: Principal,
        entry_id: str,
        asset_id: str,
        *,
        correlation_id: str | None = None,
    ) -> EntryDetail:
        """Remove an asset (needs *edit*). Its blob is deleted once no asset references it."""
        cid = self._correlation(correlation_id)
        self._need(principal, KNOWLEDGE_PUBLISH, "knowledge.asset.remove")
        with self._lock, self._attempt("knowledge.asset.remove", principal, entry_id, cid):
            entry, right = self._entry(principal, entry_id, Right.EDIT)
            target_asset = self._store.asset(entry.id, asset_id)  # AssetNotFoundError
            published_ids = (
                self._published_asset_ids(entry.id)
                if entry.kind is not KnowledgeKind.SCENARIO
                else frozenset()
            )
            draft_ids = (
                entry.draft.referenced_asset_ids()
                if entry.kind is not KnowledgeKind.SCENARIO and entry.draft is not None
                else frozenset()
            )
            if entry.kind is not KnowledgeKind.SCENARIO:
                if asset_id in published_ids:
                    raise EntryStateError(
                        "cannot remove an asset referenced by a published version",
                        code="asset_in_published_version",
                        details={"asset_id": asset_id},
                    )
                if asset_id in draft_ids:
                    raise EntryStateError(
                        "detach the asset from draft content before removing it",
                        code="asset_in_use",
                        details={"asset_id": asset_id},
                    )
            if entry.video is not None and entry.video.asset_id == asset_id:
                entry = self._replace_video(entry, None)  # drops the asset as well
            else:
                self._drop_asset(entry.id, asset_id)
                thumb_id = (
                    target_asset.outline.thumbnail_asset_id
                    if target_asset.outline is not None
                    else None
                )
                if (
                    thumb_id is not None
                    and thumb_id not in published_ids
                    and thumb_id not in draft_ids
                ):
                    still_used = any(
                        a.outline is not None and a.outline.thumbnail_asset_id == thumb_id
                        for a in self._store.assets(entry.id)
                    )
                    if not still_used:
                        with contextlib.suppress(AssetNotFoundError):
                            self._drop_asset(entry.id, thumb_id)
            self._emit(
                "knowledge.asset.remove", entry.id, principal, cid, details={"asset_id": asset_id}
            )
            return self._detail(principal, entry, right)

    def assets(self, principal: Principal, entry_id: str) -> tuple[Asset, ...]:
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.asset")
        entry, held = self._entry(principal, entry_id)
        return self._visible_assets(principal, entry, held)

    def open_asset(self, principal: Principal, entry_id: str, asset_id: str) -> AssetStream:
        """Authorise and open an asset for download. Called for **every** request (a range
        request is a request): permission, visibility and the checksum are all checked now."""
        self._need(principal, KNOWLEDGE_VIEW, "knowledge.asset")
        entry, held = self._entry(principal, entry_id)
        asset = self._store.asset(entry.id, asset_id)
        if (
            entry.kind is not KnowledgeKind.SCENARIO
            and not held.covers(Right.EDIT)
            and not self.is_manager(principal, entry)
            and asset.id not in self._published_asset_ids(entry.id)
        ):
            raise AssetNotFoundError("asset not found", details={})
        self._charge_download(principal)
        try:
            handle = self._blobs.open_verified(asset.digest)
        except AssetCorruptError:
            self._emit(
                "knowledge.asset.corrupt",
                entry.id,
                principal,
                self._correlation(None),
                outcome=AuditOutcome.FAILURE,
                details={"asset_id": asset.id, "digest": asset.digest},
            )
            raise
        return AssetStream(asset, handle)
