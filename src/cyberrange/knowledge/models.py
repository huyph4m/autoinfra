"""Knowledge center records (tasks T55, T81; decisions D12, D15, D24; amendment A4.6).

A **library entry** holds reader metadata, audience/right sharing rules, related entries and
immutable published versions (:class:`EntryVersion`) in one of the four :class:`KnowledgeKind`
asset kinds:

* ``scenario`` - an immutable snapshot of an approved scenario revision with its demo script,
  demo video and attachments (published in one step, unchanged from T55);
* ``blog`` - an ordered list of blocks (``text``, ``video``, ``document``, ``image``) plus an
  optional cover image (:class:`BlogContent`);
* ``video_demo`` - one video (uploaded asset or external link), an optional poster image, a
  Markdown description/transcript and strictly increasing chapters (:class:`VideoDemoContent`);
* ``presentation`` - declared here (:class:`PresentationContent`) and completed with Office
  container checks and outline extraction in T82.

Blog, presentation and video-demo entries start as a ``draft`` (:class:`EntryStatus.DRAFT`)
visible only to the owner and the tenant's curators. Publishing creates version 1; editing a
published entry stages a working :class:`EntryDraft` and publishing again creates the next
immutable version.

Audience and right (D15)
    ``private`` (owner only), ``users`` (named users), ``tenant`` (the publishing tenant) and
    ``platform`` (every tenant), each with a right: ``view`` reads, ``use`` (only offered for
    kind ``scenario``) copies the snapshot into the user's own scenario, ``edit`` changes
    content and publishes versions. A platform audience never grants ``edit``.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, PositiveInt, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    AssetId,
    CanvasLayout,
    ContentHash,
    DomainModel,
    FrozenMap,
    KnowledgeKind,
    LibraryEntryId,
    Name,
    RevisionId,
    ScenarioId,
    Topology,
    UtcDatetime,
    looks_like_secret_value,
)
from cyberrange.knowledge.markdown import MAX_SCRIPT_BYTES
from cyberrange.scenarios import Right

MAX_TAGS = 20
MAX_PRODUCTS = 20
MAX_SHARED_USERS = 100
MAX_RELATED_ENTRIES = 20
MAX_SUMMARY_LENGTH = 2000
MAX_CHANGE_NOTE = 1000
MAX_URL_LENGTH = 2048
MAX_BLOG_BLOCKS = 100
MAX_BLOCK_TEXT_BYTES = 64 * 1024
MAX_BLOG_TEXT_BYTES = 256 * 1024
MAX_VIDEO_CHAPTERS = 200
MAX_CHAPTER_SECONDS = 864_000
MAX_PRESENTATION_SLIDES = 500

Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}$")]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
BlockId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Difficulty = Literal["beginner", "intermediate", "advanced", "expert"]


class EntryAudience(StrEnum):
    PRIVATE = "private"
    USERS = "users"
    TENANT = "tenant"
    PLATFORM = "platform"


class EntryStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    UNPUBLISHED = "unpublished"


def clean_text(value: str, what: str, *, multiline: bool = False) -> str:
    """Reject control characters and credential-looking text in a reader-facing field."""
    allowed = "\n\t\r" if multiline else ""
    if any((ord(c) < 32 and c not in allowed) or ord(c) == 127 for c in value):
        raise PydanticCustomError(
            "control_characters", "{what} must not contain control characters", {"what": what}
        )
    if looks_like_secret_value(value):
        raise PydanticCustomError(
            "secret_value_forbidden", "{what} looks like a credential", {"what": what}
        )
    return value


class EntrySharing(DomainModel):
    """Audience and right of an entry. The owner and the tenant's curators always reach it."""

    audience: EntryAudience = EntryAudience.PRIVATE
    right: Right = Right.VIEW
    users: tuple[Name, ...] = ()

    @field_validator("users")
    @classmethod
    def _users(cls, users: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(users)))
        if len(unique) > MAX_SHARED_USERS:
            raise PydanticCustomError(
                "too_many_users", "at most {n} users", {"n": MAX_SHARED_USERS}
            )
        return unique

    @model_validator(mode="after")
    def _consistent(self) -> EntrySharing:
        if self.audience is EntryAudience.USERS and not self.users:
            raise PydanticCustomError("users_required", "a users audience names at least one user")
        if self.audience is not EntryAudience.USERS and self.users:
            raise PydanticCustomError("users_not_allowed", "only a users audience names users")
        if self.audience is EntryAudience.PRIVATE and self.right is not Right.VIEW:
            raise PydanticCustomError(
                "private_has_no_right", "a private entry has no audience right"
            )
        if self.audience is EntryAudience.PLATFORM and self.right is Right.EDIT:
            raise PydanticCustomError(
                "platform_edit_forbidden", "the platform audience can view or use, never edit"
            )
        return self


class EstimatedResources(DomainModel):
    vcpu: Annotated[int, Field(ge=0, le=100_000)] = 0
    memory_mb: Annotated[int, Field(ge=0, le=100_000_000)] = 0
    storage_gb: Annotated[int, Field(ge=0, le=10_000_000)] = 0


class EntryMetadata(DomainModel):
    """Reader metadata of one version or draft."""

    title: Title
    summary: Annotated[str, StringConstraints(max_length=MAX_SUMMARY_LENGTH)] = ""
    category: Tag
    tags: tuple[Tag, ...] = ()
    products: tuple[Tag, ...] = ()
    difficulty: Difficulty = "intermediate"
    estimated_duration_minutes: Annotated[int, Field(ge=1, le=100_000)] | None = None
    estimated_resources: EstimatedResources = EstimatedResources()
    change_note: Annotated[str, StringConstraints(max_length=MAX_CHANGE_NOTE)] = ""

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise PydanticCustomError("title_blank", "an entry needs a title")
        return clean_text(value, "title")

    @field_validator("summary")
    @classmethod
    def _summary(cls, value: str) -> str:
        return clean_text(value, "summary", multiline=True)

    @field_validator("change_note")
    @classmethod
    def _note(cls, value: str) -> str:
        return clean_text(value, "change note", multiline=True)

    @field_validator("tags")
    @classmethod
    def _tags(cls, tags: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(tags)))
        if len(unique) > MAX_TAGS:
            raise PydanticCustomError("too_many_tags", "at most {n} tags", {"n": MAX_TAGS})
        return unique

    @field_validator("products")
    @classmethod
    def _products(cls, products: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(products)))
        if len(unique) > MAX_PRODUCTS:
            raise PydanticCustomError(
                "too_many_products", "at most {n} products", {"n": MAX_PRODUCTS}
            )
        return unique


class VideoRef(DomainModel):
    """A video: an external link (never fetched by the server) or an uploaded asset."""

    kind: Literal["link", "asset"]
    url: str | None = None
    asset_id: AssetId | None = None

    @model_validator(mode="after")
    def _consistent(self) -> VideoRef:
        if (self.kind == "link") != (self.url is not None) or (self.kind == "asset") != (
            self.asset_id is not None
        ):
            raise PydanticCustomError("video_ref", "a video is exactly a link or an asset")
        return self


# ----------------------------------------------------------------- blog blocks & content


class BlogTextBlock(DomainModel):
    id: BlockId
    kind: Literal["text"] = "text"
    markdown: str

    @field_validator("markdown")
    @classmethod
    def _markdown(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BLOCK_TEXT_BYTES:
            raise PydanticCustomError(
                "block_text_too_large",
                "a text block is at most {n} bytes",
                {"n": MAX_BLOCK_TEXT_BYTES},
            )
        return clean_text(value, "text block", multiline=True)


class BlogVideoBlock(DomainModel):
    id: BlockId
    kind: Literal["video"] = "video"
    video: VideoRef
    caption: Annotated[str, StringConstraints(max_length=500)] = ""

    @field_validator("caption")
    @classmethod
    def _caption(cls, value: str) -> str:
        return clean_text(value, "video caption")


class BlogDocumentBlock(DomainModel):
    id: BlockId
    kind: Literal["document"] = "document"
    asset_id: AssetId
    title: Annotated[str, StringConstraints(max_length=200)] = ""

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return clean_text(value, "document title")


class BlogImageBlock(DomainModel):
    id: BlockId
    kind: Literal["image"] = "image"
    asset_id: AssetId
    alt: Annotated[str, StringConstraints(max_length=300)] = ""
    caption: Annotated[str, StringConstraints(max_length=500)] = ""

    @field_validator("alt")
    @classmethod
    def _alt(cls, value: str) -> str:
        return clean_text(value, "image alt text")

    @field_validator("caption")
    @classmethod
    def _caption(cls, value: str) -> str:
        return clean_text(value, "image caption")


BlogBlock = Annotated[
    BlogTextBlock | BlogVideoBlock | BlogDocumentBlock | BlogImageBlock,
    Field(discriminator="kind"),
]


class BlogContent(DomainModel):
    """Ordered blocks and optional cover image of a ``blog`` entry (amendment A4.6)."""

    cover_asset_id: AssetId | None = None
    blocks: tuple[BlogBlock, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> BlogContent:
        if len(self.blocks) > MAX_BLOG_BLOCKS:
            raise PydanticCustomError(
                "too_many_blocks", "at most {n} blocks", {"n": MAX_BLOG_BLOCKS}
            )
        seen: set[str] = set()
        total_text = 0
        for block in self.blocks:
            if block.id in seen:
                raise PydanticCustomError("duplicate_block_id", "block IDs must be unique")
            seen.add(block.id)
            if isinstance(block, BlogTextBlock):
                total_text += len(block.markdown.encode("utf-8"))
        if total_text > MAX_BLOG_TEXT_BYTES:
            raise PydanticCustomError(
                "blog_text_too_large",
                "total blog text is at most {n} bytes",
                {"n": MAX_BLOG_TEXT_BYTES},
            )
        return self

    def referenced_asset_ids(self) -> frozenset[str]:
        found: set[str] = set()
        if self.cover_asset_id is not None:
            found.add(self.cover_asset_id)
        for block in self.blocks:
            if isinstance(block, BlogVideoBlock):
                if block.video.asset_id is not None:
                    found.add(block.video.asset_id)
            elif isinstance(block, BlogDocumentBlock | BlogImageBlock):
                found.add(block.asset_id)
        return frozenset(found)


# --------------------------------------------------------------- video_demo content


class VideoChapter(DomainModel):
    title: Title
    timestamp_seconds: Annotated[int, Field(strict=True, ge=0, le=MAX_CHAPTER_SECONDS)]

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise PydanticCustomError("chapter_title_blank", "a chapter needs a title")
        return clean_text(value, "chapter title")


class VideoDemoContent(DomainModel):
    """Video, optional poster, Markdown description/transcript and chapters of a ``video_demo``."""

    video: VideoRef | None = None
    poster_asset_id: AssetId | None = None
    description: str = ""
    chapters: tuple[VideoChapter, ...] = ()

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_SCRIPT_BYTES:
            raise PydanticCustomError(
                "description_too_large",
                "a video description is at most {n} bytes",
                {"n": MAX_SCRIPT_BYTES},
            )
        return clean_text(value, "description", multiline=True)

    @model_validator(mode="after")
    def _consistent(self) -> VideoDemoContent:
        if len(self.chapters) > MAX_VIDEO_CHAPTERS:
            raise PydanticCustomError(
                "too_many_chapters", "at most {n} chapters", {"n": MAX_VIDEO_CHAPTERS}
            )
        for prev, curr in zip(self.chapters, self.chapters[1:], strict=False):
            if curr.timestamp_seconds <= prev.timestamp_seconds:
                raise PydanticCustomError(
                    "chapters_not_increasing",
                    "chapter timestamps must strictly increase",
                )
        return self

    def referenced_asset_ids(self) -> frozenset[str]:
        found: set[str] = set()
        if self.video is not None and self.video.asset_id is not None:
            found.add(self.video.asset_id)
        if self.poster_asset_id is not None:
            found.add(self.poster_asset_id)
        return frozenset(found)


# -------------------------------------------------------------- presentation content


class PresentationSlide(DomainModel):
    number: PositiveInt
    title: Annotated[str, StringConstraints(max_length=500)] = ""
    notes: Annotated[str, StringConstraints(max_length=20_000)] = ""

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return clean_text(value, "slide title")

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str) -> str:
        return clean_text(value, "slide notes", multiline=True)


class PresentationOutline(DomainModel):
    slide_count: Annotated[int, Field(ge=0, le=MAX_PRESENTATION_SLIDES)] = 0
    slides: tuple[PresentationSlide, ...] = ()
    thumbnail_asset_id: AssetId | None = None

    @model_validator(mode="after")
    def _consistent(self) -> PresentationOutline:
        if len(self.slides) > MAX_PRESENTATION_SLIDES:
            raise PydanticCustomError(
                "too_many_slides", "at most {n} slides", {"n": MAX_PRESENTATION_SLIDES}
            )
        if self.slides:
            if [s.number for s in self.slides] != list(range(1, len(self.slides) + 1)):
                raise PydanticCustomError("slide_numbers_invalid", "slide numbers must be 1..N")
            if self.slide_count != len(self.slides):
                raise PydanticCustomError(
                    "slide_count_mismatch", "slide_count must match the slide list"
                )
        return self


class PresentationContent(DomainModel):
    """Declared here for ``presentation`` entries; Office upload & outline extraction in T82."""

    deck_asset_id: AssetId | None = None
    pdf_asset_id: AssetId | None = None
    outline: PresentationOutline = PresentationOutline()

    def referenced_asset_ids(self) -> frozenset[str]:
        return frozenset(
            aid
            for aid in (self.deck_asset_id, self.pdf_asset_id, self.outline.thumbnail_asset_id)
            if aid is not None
        )


# --------------------------------------------------------------- drafts & versions


class EntryDraft(DomainModel):
    """Working content of a draft entry or staged edits on a published non-scenario entry."""

    metadata: EntryMetadata
    author: Name
    updated_at: UtcDatetime
    blog: BlogContent | None = None
    video_demo: VideoDemoContent | None = None
    presentation: PresentationContent | None = None

    def referenced_asset_ids(self) -> frozenset[str]:
        found: set[str] = set()
        if self.blog is not None:
            found |= self.blog.referenced_asset_ids()
        if self.video_demo is not None:
            found |= self.video_demo.referenced_asset_ids()
        if self.presentation is not None:
            found |= self.presentation.referenced_asset_ids()
        return frozenset(found)


class EntryVersion(DomainModel):
    """One immutable published version. For ``scenario``, ``topology`` is the approved revision's
    content and ``revision_digest`` its content hash; for the other kinds, ``revision_digest`` is
    the canonical hash of the published version's content."""

    entry_id: LibraryEntryId
    number: PositiveInt
    kind: KnowledgeKind = KnowledgeKind.SCENARIO
    metadata: EntryMetadata
    author: Name
    published_at: UtcDatetime
    source_scenario_id: ScenarioId | None = None
    source_revision_id: RevisionId | None = None
    revision_digest: ContentHash
    topology: Topology | None = None
    layout: CanvasLayout = CanvasLayout()
    blog: BlogContent | None = None
    video_demo: VideoDemoContent | None = None
    presentation: PresentationContent | None = None

    @model_validator(mode="after")
    def _consistent(self) -> EntryVersion:
        if self.kind is KnowledgeKind.SCENARIO:
            if (
                self.source_scenario_id is None
                or self.source_revision_id is None
                or self.topology is None
            ):
                raise PydanticCustomError(
                    "scenario_version_incomplete",
                    "a scenario version requires source scenario, revision and topology",
                )
            if (
                self.blog is not None
                or self.video_demo is not None
                or self.presentation is not None
            ):
                raise PydanticCustomError(
                    "content_kind_mismatch",
                    "a scenario version cannot hold other kind content",
                )
        elif self.kind is KnowledgeKind.BLOG:
            if self.blog is None or (
                self.source_scenario_id is not None
                or self.source_revision_id is not None
                or self.topology is not None
                or self.video_demo is not None
                or self.presentation is not None
            ):
                raise PydanticCustomError(
                    "content_kind_mismatch", "a blog version holds blog content only"
                )
        elif self.kind is KnowledgeKind.VIDEO_DEMO:
            if self.video_demo is None or (
                self.source_scenario_id is not None
                or self.source_revision_id is not None
                or self.topology is not None
                or self.blog is not None
                or self.presentation is not None
            ):
                raise PydanticCustomError(
                    "content_kind_mismatch", "a video demo version holds video_demo content only"
                )
            if self.video_demo.video is None:
                raise PydanticCustomError(
                    "video_required", "a published video demo requires a video"
                )
        elif self.kind is KnowledgeKind.PRESENTATION:
            if self.presentation is None or (
                self.source_scenario_id is not None
                or self.source_revision_id is not None
                or self.topology is not None
                or self.blog is not None
                or self.video_demo is not None
            ):
                raise PydanticCustomError(
                    "content_kind_mismatch",
                    "a presentation version holds presentation content only",
                )
            if self.presentation.deck_asset_id is None:
                raise PydanticCustomError(
                    "presentation_deck_required",
                    "a published presentation requires a deck",
                )
        return self

    def referenced_asset_ids(self) -> frozenset[str]:
        found: set[str] = set()
        if self.blog is not None:
            found |= self.blog.referenced_asset_ids()
        if self.video_demo is not None:
            found |= self.video_demo.referenced_asset_ids()
        if self.presentation is not None:
            found |= self.presentation.referenced_asset_ids()
        return frozenset(found)


class Entry(DomainModel):
    id: LibraryEntryId
    kind: KnowledgeKind = KnowledgeKind.SCENARIO
    tenant: Name
    owner: Name
    created_at: UtcDatetime
    updated_at: UtcDatetime
    status: EntryStatus = EntryStatus.PUBLISHED
    sharing: EntrySharing = EntrySharing()
    current_version: Annotated[int, Field(ge=0)] = 1
    video: VideoRef | None = None
    draft: EntryDraft | None = None
    related_entry_ids: tuple[LibraryEntryId, ...] = ()
    revision: PositiveInt = 1
    """Bumped by every change of this record; the store's compare-and-set key."""

    @field_validator("related_entry_ids")
    @classmethod
    def _related(cls, ids: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(dict.fromkeys(ids))
        if len(unique) > MAX_RELATED_ENTRIES:
            raise PydanticCustomError(
                "too_many_related_entries",
                "at most {n} related entries",
                {"n": MAX_RELATED_ENTRIES},
            )
        return unique

    @model_validator(mode="after")
    def _consistent(self) -> Entry:
        if self.id in self.related_entry_ids:
            raise PydanticCustomError("self_related_entry", "an entry cannot relate to itself")
        if self.kind is not KnowledgeKind.SCENARIO and self.sharing.right is Right.USE:
            raise PydanticCustomError(
                "use_not_supported_for_kind",
                "only scenario entries offer the use right",
            )
        if self.status is EntryStatus.DRAFT:
            if self.kind is KnowledgeKind.SCENARIO:
                raise PydanticCustomError(
                    "kind_not_draftable", "scenario entries are published from revisions"
                )
            if self.current_version != 0 or self.draft is None:
                raise PydanticCustomError(
                    "draft_state_invalid", "a draft entry has version 0 and draft content"
                )
        elif self.current_version < 1:
            raise PydanticCustomError(
                "published_version_required",
                "a published or unpublished entry has at least version 1",
            )
        if self.draft is not None:
            if self.kind is KnowledgeKind.SCENARIO:
                raise PydanticCustomError(
                    "draft_not_supported_for_kind",
                    "scenario entries do not hold draft content",
                )
            expected = {
                KnowledgeKind.BLOG: (
                    self.draft.blog is not None
                    and self.draft.video_demo is None
                    and self.draft.presentation is None
                ),
                KnowledgeKind.VIDEO_DEMO: (
                    self.draft.video_demo is not None
                    and self.draft.blog is None
                    and self.draft.presentation is None
                ),
                KnowledgeKind.PRESENTATION: (
                    self.draft.presentation is not None
                    and self.draft.blog is None
                    and self.draft.video_demo is None
                ),
            }
            if not expected[self.kind]:
                raise PydanticCustomError(
                    "content_kind_mismatch",
                    "draft content does not match the entry kind",
                )
        return self

    @property
    def published(self) -> bool:
        return self.status is EntryStatus.PUBLISHED


class RelatedEntry(DomainModel):
    """A related entry resolved for a specific reader (invisible ones are omitted)."""

    id: LibraryEntryId
    kind: KnowledgeKind
    status: EntryStatus
    title: str
    summary: str
    category: str
    right: Right


class KindCounts(DomainModel):
    """Visible entry counts overall and per kind."""

    total: Annotated[int, Field(ge=0)]
    by_kind: FrozenMap[KnowledgeKind, int]


class ScriptVersion(DomainModel):
    entry_id: LibraryEntryId
    number: PositiveInt
    markdown: str
    author: Name
    created_at: UtcDatetime
    change_note: Annotated[str, StringConstraints(max_length=MAX_CHANGE_NOTE)] = ""
    digest: ContentHash


AssetKind = Literal["video", "attachment", "image", "document"]
_FILENAME_UNSAFE = re.compile(r"[^A-Za-z0-9 ._()\-]")


def safe_filename(raw: str) -> str:
    """A display name with no path, markup or control characters (never used as a path)."""
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _FILENAME_UNSAFE.sub("_", base).strip(" .")[:100]
    return cleaned or "file"


class Asset(DomainModel):
    id: AssetId
    entry_id: LibraryEntryId
    tenant: Name
    kind: AssetKind
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    media_type: str
    size: Annotated[int, Field(ge=0)]
    digest: ContentHash
    created_by: Name
    created_at: UtcDatetime
    outline: PresentationOutline | None = None


class Upload(DomainModel):
    """A chunked upload in progress. Bytes are staged outside the content-addressed store and
    only become an :class:`Asset` once the whole content passed size, type and checksum checks."""

    id: AssetId
    entry_id: LibraryEntryId
    tenant: Name
    owner: Name
    kind: AssetKind
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    declared_type: str
    declared_size: PositiveInt
    received: Annotated[int, Field(ge=0)] = 0
    created_at: UtcDatetime
    expires_at: UtcDatetime | None = None
