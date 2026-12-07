"""Knowledge center routes (tasks T55, T81; decisions D12, D15, D24; amendment A4.6;
invariants 14, 16).

``/knowledge/entries`` - the library of published scenarios, blogs, presentations and video demos:

* publish an approved scenario revision in one step (default ``kind="scenario"``), or create a
  ``draft`` entry for ``blog``, ``video_demo`` or ``presentation``;
* save draft content (``PUT .../draft``), publish immutable versions (``POST .../publish`` and
  ``POST .../versions``), delete drafts (``DELETE .../{entry_id}``, freeing assets and quota),
  unpublish, republish, share (``PUT .../sharing``) and link related entries (``PUT .../related``);
* list, search and count visible entries across title, summary, tags, products and body text,
  filtered by ``kind``, ``category``, ``product``, ``tag``, ``difficulty`` and ``status``;
* demo scripts (``scenario``), external video links (stored and never fetched) and chunked uploads
  with HTTP ``Range`` downloads authorised on every request;
* *use* and *launch* (offered only for ``scenario`` entries; refused with
  ``use_not_supported_for_kind`` for other kinds).

Rights are the catalog permissions ``knowledge.view`` (read), ``knowledge.publish`` (create
drafts, publish, save content, versions, scripts, related entries and assets) and
``knowledge.manage`` (curate: platform audience, and unpublish, re-share or delete a draft in
the tenant); what a caller may do to one entry then follows its audience and right (D15). An
entry the caller may not view is always the same 404 as a missing one, and invisible related
entries are omitted silently.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    authorizes,
    entity_id,
    run_idempotent,
)
from cyberrange.api.pagination import ListQueryDep, ListSpec, paginate
from cyberrange.api.routers.instances import LaunchBody, launch_instance
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    IdPrefix,
    KnowledgeKind,
)
from cyberrange.knowledge import (
    Asset,
    BlogBlock,
    BlogContent,
    BlogDocumentBlock,
    BlogImageBlock,
    BlogTextBlock,
    BlogVideoBlock,
    EntryAudience,
    EntryDetail,
    EntryDraft,
    EntryMetadata,
    EntryRow,
    EntryStatus,
    EntryVersion,
    KnowledgeService,
    PresentationContent,
    PresentationOutline,
    RelatedEntry,
    ScriptVersion,
    Upload,
    VideoDemoContent,
    read_range,
)
from cyberrange.policy import Action
from cyberrange.policy.catalog import KNOWLEDGE_MANAGE, KNOWLEDGE_PUBLISH, KNOWLEDGE_VIEW
from cyberrange.rbac import requires_permission
from cyberrange.scenarios import Audience, Caller, Right, Sharing

router = APIRouter(tags=["knowledge"])

_SORT_FIELDS = (
    "title",
    "kind",
    "category",
    "difficulty",
    "published_at",
    "updated_at",
    "version",
)
_FILENAME = re.compile(r"^[ -~]{1,100}$")
AssetKindLiteral = Literal["video", "attachment", "image", "document"]
DifficultyLiteral = Literal["beginner", "intermediate", "advanced", "expert"]


@authorizes
def view_gate(g: GateDep) -> Gate:
    """Reading needs ``knowledge.view``; the service refuses (audited) without it."""
    return g


@authorizes
def publish_gate(g: GateDep) -> Gate:
    """Publishing and editing need ``knowledge.publish``; the service refuses without it."""
    return g


@authorizes
def manage_gate(g: GateDep) -> Gate:
    """Changing sharing, unpublishing, republishing and deleting a draft need the entry's owner
    or ``knowledge.manage``; the service refuses (audited) anyone else."""
    return g


requires_permission(manage_gate, KNOWLEDGE_MANAGE)
requires_permission(view_gate, KNOWLEDGE_VIEW)
requires_permission(publish_gate, KNOWLEDGE_PUBLISH)
ViewDep = Annotated[Gate, Depends(view_gate)]
PublishDep = Annotated[Gate, Depends(publish_gate)]
ManageDep = Annotated[Gate, Depends(manage_gate)]


# ----------------------------------------------------------------------------- schemas


class SharingView(m.View):
    audience: EntryAudience
    right: Right
    users: list[str]


class ResourcesView(m.View):
    vcpu: int
    memory_mb: int
    storage_gb: int


class VideoView(m.View):
    kind: Literal["link", "asset"]
    url: str | None = Field(description="The external link, as stored; never fetched.")
    asset_id: str | None


class PresentationSlideView(m.View):
    number: int
    title: str
    notes: str


class PresentationOutlineView(m.View):
    slide_count: int
    slides: list[PresentationSlideView]
    thumbnail_asset_id: str | None


class PresentationContentView(m.View):
    deck_asset_id: str | None
    pdf_asset_id: str | None
    outline: PresentationOutlineView


class AssetView(m.View):
    id: str
    kind: AssetKindLiteral
    name: str
    media_type: str
    size: int
    digest: str
    created_by: str
    created_at: datetime
    download: str = Field(description="Authorised on every request; supports Range.")
    outline: PresentationOutlineView | None = Field(
        default=None,
        description="Extracted slide outline when the uploaded asset is a .pptx presentation.",
    )


class TopologySummary(m.View):
    node_count: int
    link_count: int
    node_types: list[str]


class BlogBlockView(m.View):
    id: str
    kind: Literal["text", "video", "document", "image"]
    markdown: str | None = None
    html: str | None = Field(
        default=None,
        description="Safe HTML for text blocks: scripts and unsafe schemes neutralized.",
    )
    video: VideoView | None = None
    asset_id: str | None = None
    title: str | None = None
    alt: str | None = None
    caption: str | None = None


class BlogContentView(m.View):
    cover_asset_id: str | None
    blocks: list[BlogBlockView]


class VideoChapterView(m.View):
    title: str
    timestamp_seconds: int


class VideoDemoContentView(m.View):
    video: VideoView | None
    poster_asset_id: str | None
    description: str
    description_html: str = Field(description="Safe HTML rendered from the Markdown description.")
    chapters: list[VideoChapterView]


class RelatedEntryView(m.View):
    id: str
    kind: KnowledgeKind
    status: EntryStatus
    title: str
    summary: str
    category: str
    right: Right


class DraftView(m.View):
    title: str
    summary: str
    category: str
    tags: list[str]
    products: list[str]
    difficulty: str
    estimated_duration_minutes: int | None
    estimated_resources: ResourcesView
    change_note: str
    author: str
    updated_at: datetime
    blog: BlogContentView | None = None
    video_demo: VideoDemoContentView | None = None
    presentation: PresentationContentView | None = None


class EntryCountsView(m.View):
    total: int
    by_kind: dict[str, int]


class EntrySummary(m.View):
    id: str
    kind: KnowledgeKind
    tenant: str
    owner: str
    status: EntryStatus
    sharing: SharingView
    right: Right = Field(description="The caller's right on this entry.")
    version: int
    title: str
    summary: str
    category: str
    tags: list[str]
    products: list[str]
    difficulty: str
    estimated_duration_minutes: int | None
    estimated_resources: ResourcesView
    author: str
    change_note: str
    published_at: datetime | None
    has_video: bool
    slide_count: int | None = Field(
        default=None,
        description="Extracted slide count for presentation entries (None for other kinds).",
    )
    created_at: datetime
    updated_at: datetime


class EntryList(m.ListView):
    items: list[EntrySummary]
    counts_by_kind: dict[str, int] = Field(
        default_factory=dict,
        description="Visible entry counts per kind under the non-kind filters.",
    )


class EntryView(EntrySummary):
    manage: bool = Field(description="The caller may unpublish and re-share (owner or curator).")
    revision: int = Field(description="Entry compare-and-set revision.")
    has_unpublished_draft: bool = Field(
        default=False,
        description="True for editors/curators when unpublished draft edits exist.",
    )
    revision_digest: str | None = Field(
        description="Content hash of the active published version (None on a v0 draft)."
    )
    source_scenario_id: str | None = Field(description="Shown to holders of the edit right only.")
    source_revision_id: str | None
    topology: TopologySummary | None
    video: VideoView | None
    script_version: int | None
    assets: list[AssetView]
    related_entries: list[RelatedEntryView] = Field(
        default_factory=list,
        description="Related entries visible to the caller (others omitted without hint).",
    )
    blog: BlogContentView | None = None
    video_demo: VideoDemoContentView | None = None
    presentation: PresentationContentView | None = None
    draft: DraftView | None = Field(
        default=None,
        description="Working draft shown only to holders of edit or manage rights.",
    )


class VersionView(m.View):
    number: int
    kind: KnowledgeKind
    title: str
    summary: str
    category: str
    tags: list[str]
    products: list[str]
    difficulty: str
    change_note: str
    author: str
    published_at: datetime
    revision_digest: str
    blog: BlogContentView | None = None
    video_demo: VideoDemoContentView | None = None
    presentation: PresentationContentView | None = None


class VersionList(m.View):
    items: list[VersionView]


class ScriptView(m.View):
    number: int
    markdown: str = Field(description="The script exactly as saved.")
    html: str = Field(description="Safe HTML: nothing the author wrote is passed through.")
    author: str
    created_at: datetime
    change_note: str
    digest: str


class ScriptRevisionView(m.View):
    number: int
    author: str
    created_at: datetime
    change_note: str
    digest: str
    bytes: int


class ScriptHistory(m.View):
    items: list[ScriptRevisionView]


class AssetsView(m.View):
    items: list[AssetView]


class UploadView(m.View):
    id: str
    entry_id: str
    kind: AssetKindLiteral
    name: str
    declared_type: str
    declared_size: int
    received: int
    complete: bool


class UsedView(m.View):
    scenario_id: str
    title: str
    origin: dict[str, Any]


# -------------------------------------------------------------------- request schemas


class SharingRequest(m.StrictRequest):
    audience: EntryAudience = EntryAudience.PRIVATE
    right: Right = Right.VIEW
    users: list[str] = Field(default_factory=list, max_length=200)

    def raw(self) -> dict[str, Any]:
        return {"audience": self.audience, "right": self.right, "users": self.users}


class ResourcesRequest(m.StrictRequest):
    vcpu: int = Field(default=0, ge=0, le=100_000)
    memory_mb: int = Field(default=0, ge=0, le=100_000_000)
    storage_gb: int = Field(default=0, ge=0, le=10_000_000)


class VideoRefRequest(m.StrictRequest):
    kind: Literal["link", "asset"]
    url: str | None = Field(default=None, max_length=4096)
    asset_id: str | None = Field(default=None, max_length=100)


class BlogBlockRequest(m.StrictRequest):
    id: str | None = Field(default=None, max_length=64)
    kind: Literal["text", "video", "document", "image"]
    markdown: str | None = Field(default=None, max_length=600_000)
    video: VideoRefRequest | None = None
    asset_id: str | None = Field(default=None, max_length=100)
    title: str | None = Field(default=None, max_length=200)
    alt: str | None = Field(default=None, max_length=300)
    caption: str | None = Field(default=None, max_length=500)

    def raw(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.id is not None:
            out["id"] = self.id
        if self.kind == "text":
            out["markdown"] = self.markdown if self.markdown is not None else ""
        elif self.kind == "video":
            if self.video is not None:
                out["video"] = self.video.model_dump()
            if self.caption is not None:
                out["caption"] = self.caption
        elif self.kind == "document":
            if self.asset_id is not None:
                out["asset_id"] = self.asset_id
            if self.title is not None:
                out["title"] = self.title
        elif self.kind == "image":
            if self.asset_id is not None:
                out["asset_id"] = self.asset_id
            if self.alt is not None:
                out["alt"] = self.alt
            if self.caption is not None:
                out["caption"] = self.caption
        return out


class BlogContentRequest(m.StrictRequest):
    cover_asset_id: str | None = Field(default=None, max_length=100)
    blocks: list[BlogBlockRequest] = Field(default_factory=list, max_length=500)

    def raw(self) -> dict[str, Any]:
        return {
            "cover_asset_id": self.cover_asset_id,
            "blocks": [b.raw() for b in self.blocks],
        }


class VideoChapterRequest(m.StrictRequest):
    title: str = Field(max_length=300)
    timestamp_seconds: int


class VideoDemoContentRequest(m.StrictRequest):
    video: VideoRefRequest | None = None
    poster_asset_id: str | None = Field(default=None, max_length=100)
    description: str = Field(default="", max_length=600_000)
    chapters: list[VideoChapterRequest] = Field(default_factory=list, max_length=500)

    def raw(self) -> dict[str, Any]:
        return {
            "video": self.video.model_dump() if self.video is not None else None,
            "poster_asset_id": self.poster_asset_id,
            "description": self.description,
            "chapters": [c.model_dump() for c in self.chapters],
        }


class PresentationSlideRequest(m.StrictRequest):
    number: int
    title: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=20_000)


class PresentationOutlineRequest(m.StrictRequest):
    slide_count: int = Field(default=0, ge=0)
    slides: list[PresentationSlideRequest] = Field(default_factory=list, max_length=600)
    thumbnail_asset_id: str | None = Field(default=None, max_length=100)


class PresentationContentRequest(m.StrictRequest):
    deck_asset_id: str | None = Field(default=None, max_length=100)
    pdf_asset_id: str | None = Field(default=None, max_length=100)
    outline: PresentationOutlineRequest = Field(default_factory=PresentationOutlineRequest)

    def raw(self) -> dict[str, Any]:
        return self.model_dump()


class MetadataRequest(m.StrictRequest):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=2000)
    category: str = Field(min_length=1, max_length=40)
    tags: list[str] = Field(default_factory=list, max_length=30)
    products: list[str] = Field(default_factory=list, max_length=30)
    difficulty: DifficultyLiteral = "intermediate"
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=100_000)
    estimated_resources: ResourcesRequest = Field(default_factory=ResourcesRequest)
    change_note: str = Field(default="", max_length=1000)

    def raw_metadata(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "category": self.category,
            "tags": self.tags,
            "products": self.products,
            "difficulty": self.difficulty,
            "estimated_duration_minutes": self.estimated_duration_minutes,
            "estimated_resources": self.estimated_resources.model_dump(),
            "change_note": self.change_note,
        }

    def model(self) -> EntryMetadata:
        return EntryMetadata.parse(self.raw_metadata())


class PublishRequest(MetadataRequest):
    kind: KnowledgeKind = Field(
        default=KnowledgeKind.SCENARIO,
        description=(
            "Entry kind; defaults to scenario (one-step publish). Other kinds start as draft."
        ),
    )
    scenario_id: str | None = Field(default=None, min_length=1, max_length=100)
    revision_id: str | None = Field(
        default=None, max_length=100, description="An approved revision; default: the latest."
    )
    sharing: SharingRequest = Field(default_factory=SharingRequest)
    script: str | None = Field(
        default=None, max_length=600_000, description="The demo script (Markdown, scenario only)."
    )
    blog: BlogContentRequest | None = None
    video_demo: VideoDemoContentRequest | None = None
    presentation: PresentationContentRequest | None = None
    related_entry_ids: list[str] = Field(default_factory=list, max_length=50)


class SaveDraftRequest(MetadataRequest):
    blog: BlogContentRequest | None = None
    video_demo: VideoDemoContentRequest | None = None
    presentation: PresentationContentRequest | None = None
    related_entry_ids: list[str] | None = Field(default=None, max_length=50)
    expected_revision: int | None = Field(default=None, ge=1)


class PublishDraftRequest(m.StrictRequest):
    change_note: str | None = Field(default=None, max_length=1000)
    expected_version: int | None = Field(default=None, ge=0)
    expected_revision: int | None = Field(default=None, ge=1)


class RelatedEntriesRequest(m.StrictRequest):
    related_entry_ids: list[str] = Field(default_factory=list, max_length=50)


class NewVersionRequest(MetadataRequest):
    revision_id: str | None = Field(default=None, max_length=100)
    use_latest: bool = Field(
        default=False, description="Re-snapshot the source scenario's latest approved revision."
    )
    expected_version: int | None = Field(default=None, ge=1)


class ScriptRequest(m.StrictRequest):
    markdown: str = Field(max_length=600_000)
    change_note: str = Field(default="", max_length=1000)
    expected_version: int | None = Field(
        default=None, ge=0, description="The script version being edited (0: none yet)."
    )


class VideoLinkRequest(m.StrictRequest):
    url: str = Field(min_length=1, max_length=4096)


class UploadRequest(m.StrictRequest):
    kind: AssetKindLiteral
    name: str = Field(min_length=1, max_length=100)
    declared_type: str = Field(min_length=1, max_length=100)
    size: int = Field(ge=1, description="Total bytes; checked against the limit now.")


class UseRequest(m.StrictRequest):
    title: str | None = Field(default=None, max_length=200)
    project: str | None = Field(default=None, max_length=63)


class LaunchEntryRequest(m.StrictRequest):
    scenario_id: str | None = Field(
        default=None,
        max_length=100,
        description="A copy of this entry the caller already holds; default: make one.",
    )
    window: m.WindowIn
    variables: dict[str, Any] = Field(default_factory=dict)
    connection: str | None = Field(default=None, max_length=100)
    project: str | None = Field(default=None, max_length=63)
    title: str | None = Field(default=None, max_length=200)
    access_grants: list[m.AccessGranteeIn] = Field(default_factory=list, max_length=64)


# ------------------------------------------------------------------------------ helpers


def _service(g: Gate) -> KnowledgeService:
    return g.s.knowledge


def _eid(raw: str) -> str:
    return entity_id("library_entry", raw, IdPrefix.LIBRARY_ENTRY)


def _aid(raw: str) -> str:
    return entity_id("asset", raw, IdPrefix.ASSET)


def _video_view(v: Any) -> VideoView | None:
    if v is None:
        return None
    return VideoView(kind=v.kind, url=v.url, asset_id=v.asset_id)


def _outline_view(outline: PresentationOutline | None) -> PresentationOutlineView | None:
    if outline is None:
        return None
    return PresentationOutlineView(
        slide_count=outline.slide_count,
        slides=[
            PresentationSlideView(number=s.number, title=s.title, notes=s.notes)
            for s in outline.slides
        ],
        thumbnail_asset_id=outline.thumbnail_asset_id,
    )


def _asset_view(entry_id: str, a: Asset) -> AssetView:
    return AssetView(
        id=a.id,
        kind=a.kind,
        name=a.name,
        media_type=a.media_type,
        size=a.size,
        digest=a.digest,
        created_by=a.created_by,
        created_at=a.created_at,
        download=f"/api/v1/knowledge/entries/{entry_id}/assets/{a.id}",
        outline=_outline_view(a.outline),
    )


def _blog_block_view(b: BlogBlock) -> BlogBlockView:
    if isinstance(b, BlogTextBlock):
        return BlogBlockView(
            id=b.id,
            kind="text",
            markdown=b.markdown,
            html=KnowledgeService.render_text(b.markdown),
        )
    if isinstance(b, BlogVideoBlock):
        return BlogBlockView(
            id=b.id,
            kind="video",
            video=_video_view(b.video),
            caption=b.caption,
        )
    if isinstance(b, BlogDocumentBlock):
        return BlogBlockView(
            id=b.id,
            kind="document",
            asset_id=b.asset_id,
            title=b.title,
        )
    assert isinstance(b, BlogImageBlock)
    return BlogBlockView(
        id=b.id,
        kind="image",
        asset_id=b.asset_id,
        alt=b.alt,
        caption=b.caption,
    )


def _blog_view(blog: BlogContent | None) -> BlogContentView | None:
    if blog is None:
        return None
    return BlogContentView(
        cover_asset_id=blog.cover_asset_id,
        blocks=[_blog_block_view(b) for b in blog.blocks],
    )


def _video_demo_view(vd: VideoDemoContent | None) -> VideoDemoContentView | None:
    if vd is None:
        return None
    return VideoDemoContentView(
        video=_video_view(vd.video),
        poster_asset_id=vd.poster_asset_id,
        description=vd.description,
        description_html=KnowledgeService.render_text(vd.description),
        chapters=[
            VideoChapterView(title=c.title, timestamp_seconds=c.timestamp_seconds)
            for c in vd.chapters
        ],
    )


def _presentation_view(pres: PresentationContent | None) -> PresentationContentView | None:
    if pres is None:
        return None
    outline_view = _outline_view(pres.outline)
    assert outline_view is not None
    return PresentationContentView(
        deck_asset_id=pres.deck_asset_id,
        pdf_asset_id=pres.pdf_asset_id,
        outline=outline_view,
    )


def _related_view(r: RelatedEntry) -> RelatedEntryView:
    return RelatedEntryView(
        id=r.id,
        kind=r.kind,
        status=r.status,
        title=r.title,
        summary=r.summary,
        category=r.category,
        right=r.right,
    )


def _draft_view(draft: EntryDraft | None) -> DraftView | None:
    if draft is None:
        return None
    meta = draft.metadata
    return DraftView(
        title=meta.title,
        summary=meta.summary,
        category=meta.category,
        tags=list(meta.tags),
        products=list(meta.products),
        difficulty=meta.difficulty,
        estimated_duration_minutes=meta.estimated_duration_minutes,
        estimated_resources=ResourcesView(**meta.estimated_resources.to_data()),
        change_note=meta.change_note,
        author=draft.author,
        updated_at=draft.updated_at,
        blog=_blog_view(draft.blog),
        video_demo=_video_demo_view(draft.video_demo),
        presentation=_presentation_view(draft.presentation),
    )


def _summary_fields(
    entry: Any,
    meta: EntryMetadata,
    *,
    version_number: int,
    author: str,
    published_at: datetime | None,
    right: Right,
    has_video: bool,
    slide_count: int | None,
) -> dict[str, Any]:
    return {
        "id": entry.id,
        "kind": entry.kind,
        "tenant": entry.tenant,
        "owner": entry.owner,
        "status": entry.status,
        "sharing": SharingView(
            audience=entry.sharing.audience,
            right=entry.sharing.right,
            users=list(entry.sharing.users),
        ),
        "right": right,
        "version": version_number,
        "title": meta.title,
        "summary": meta.summary,
        "category": meta.category,
        "tags": list(meta.tags),
        "products": list(meta.products),
        "difficulty": meta.difficulty,
        "estimated_duration_minutes": meta.estimated_duration_minutes,
        "estimated_resources": ResourcesView(**meta.estimated_resources.to_data()),
        "author": author,
        "change_note": meta.change_note,
        "published_at": published_at,
        "has_video": has_video,
        "slide_count": slide_count,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }


def _row_view(row: EntryRow) -> EntrySummary:
    return EntrySummary(
        **_summary_fields(
            row.entry,
            row.metadata,
            version_number=row.version_number,
            author=row.author,
            published_at=row.published_at,
            right=row.right,
            has_video=row.has_video,
            slide_count=row.slide_count,
        )
    )


def _detail_view(d: EntryDetail) -> EntryView:
    entry, version = d.entry, d.version
    editor = d.right.covers(Right.EDIT)
    active_blog = (
        version.blog
        if version is not None
        else (entry.draft.blog if entry.draft is not None else None)
    )
    active_vd = (
        version.video_demo
        if version is not None
        else (entry.draft.video_demo if entry.draft is not None else None)
    )
    active_pres = (
        version.presentation
        if version is not None
        else (entry.draft.presentation if entry.draft is not None else None)
    )
    if entry.kind is KnowledgeKind.SCENARIO:
        video = _video_view(entry.video)
        has_video = video is not None
    elif entry.kind is KnowledgeKind.VIDEO_DEMO:
        video = _video_view(active_vd.video) if active_vd is not None else None
        has_video = video is not None
    elif entry.kind is KnowledgeKind.BLOG:
        video = None
        has_video = active_blog is not None and any(
            isinstance(b, BlogVideoBlock) for b in active_blog.blocks
        )
    else:
        video = None
        has_video = False

    topology = version.topology if version is not None else None
    topo_summary = (
        TopologySummary(
            node_count=len(topology.nodes),
            link_count=len(topology.links),
            node_types=sorted({n.type.value for n in topology.nodes}),
        )
        if topology is not None
        else None
    )
    return EntryView(
        **_summary_fields(
            entry,
            d.metadata,
            version_number=d.version_number,
            author=d.author,
            published_at=d.published_at,
            right=d.right,
            has_video=has_video,
            slide_count=d.slide_count,
        ),
        manage=d.manage,
        revision=entry.revision,
        has_unpublished_draft=d.draft is not None and version is not None,
        revision_digest=version.revision_digest if version is not None else None,
        source_scenario_id=(version.source_scenario_id if version is not None and editor else None),
        source_revision_id=(version.source_revision_id if version is not None and editor else None),
        topology=topo_summary,
        video=video,
        script_version=d.script.number if d.script else None,
        assets=[_asset_view(entry.id, a) for a in d.assets],
        related_entries=[_related_view(r) for r in d.related_entries],
        blog=_blog_view(active_blog),
        video_demo=_video_demo_view(active_vd),
        presentation=_presentation_view(active_pres),
        draft=_draft_view(d.draft),
    )


def _version_view(v: EntryVersion) -> VersionView:
    meta = v.metadata
    return VersionView(
        number=v.number,
        kind=v.kind,
        title=meta.title,
        summary=meta.summary,
        category=meta.category,
        tags=list(meta.tags),
        products=list(meta.products),
        difficulty=meta.difficulty,
        change_note=meta.change_note,
        author=v.author,
        published_at=v.published_at,
        revision_digest=v.revision_digest,
        blog=_blog_view(v.blog),
        video_demo=_video_demo_view(v.video_demo),
        presentation=_presentation_view(v.presentation),
    )


def _script_view(s: ScriptVersion) -> ScriptView:
    return ScriptView(
        number=s.number,
        markdown=s.markdown,
        html=KnowledgeService.render(s),
        author=s.author,
        created_at=s.created_at,
        change_note=s.change_note,
        digest=s.digest,
    )


def _upload_view(u: Upload) -> UploadView:
    return UploadView(
        id=u.id,
        entry_id=u.entry_id,
        kind=u.kind,
        name=u.name,
        declared_type=u.declared_type,
        declared_size=u.declared_size,
        received=u.received,
        complete=u.received == u.declared_size,
    )


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/knowledge/entries/{body['id']}"


_LIST = ListSpec[EntryRow](
    sorts={
        "title": lambda r: r.metadata.title.lower(),
        "kind": lambda r: r.entry.kind.value,
        "category": lambda r: r.metadata.category,
        "difficulty": lambda r: r.metadata.difficulty,
        "published_at": lambda r: (
            r.published_at is not None,
            r.published_at or r.entry.created_at,
        ),
        "updated_at": lambda r: r.entry.updated_at,
        "version": lambda r: r.version_number,
    },
    default_sort="title",
    search=lambda r: (r.text,),
)
assert set(_LIST.sorts) == set(_SORT_FIELDS)


# ----------------------------------------------------------------- list / counts / create


@router.get(
    "/knowledge/entries",
    response_model=EntryList,
    summary="Search the library: entries the caller may view",
)
def list_entries(
    g: ViewDep,
    query: ListQueryDep,
    kind: KnowledgeKind | None = None,
    category: str | None = None,
    product: str | None = None,
    tag: str | None = None,
    difficulty: DifficultyLiteral | None = None,
    status: Literal["draft", "published", "unpublished"] | None = None,
) -> EntryList:
    """Tenant- and audience-scoped; ``q`` searches title, summary, category, tags, products and
    body text. Default order: title, then ID. Draft and unpublished entries are listed only to
    their owner and the tenant's curators, with ``status=draft`` or ``status=unpublished``."""
    svc = _service(g)
    wanted_status = EntryStatus(status) if status else None
    rows = svc.list(
        g.principal,
        kind=kind,
        category=category,
        product=product,
        tag=tag,
        difficulty=difficulty,
        status=wanted_status,
    )
    counts = svc.counts(
        g.principal,
        category=category,
        product=product,
        tag=tag,
        difficulty=difficulty,
        status=wanted_status,
        q=query.q,
    )
    page = paginate(rows, query, _LIST)
    return EntryList(
        items=[_row_view(r) for r in page.items],
        counts_by_kind={k.value: v for k, v in counts.by_kind.items()},
        **page.meta(),
    )


@router.get(
    "/knowledge/entries/counts",
    response_model=EntryCountsView,
    summary="Visible entry counts per kind (zero hint of entries outside the caller's scope)",
)
def entry_counts(
    g: ViewDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    category: str | None = None,
    product: str | None = None,
    tag: str | None = None,
    difficulty: DifficultyLiteral | None = None,
    status: Literal["draft", "published", "unpublished"] | None = None,
) -> EntryCountsView:
    found = _service(g).counts(
        g.principal,
        category=category,
        product=product,
        tag=tag,
        difficulty=difficulty,
        status=EntryStatus(status) if status else None,
        q=q,
    )
    return EntryCountsView(
        total=found.total,
        by_kind={k.value: v for k, v in found.by_kind.items()},
    )


def _reject_audited(g: Gate, action: str, code: str, message: str, **details: Any) -> None:
    g.s.audit.emit(
        AuditEvent.new(
            clock=g.s.clock,
            ids=g.s.ids,
            actor=g.principal.id,
            action=action,
            subject_type="library_entry",
            subject_id="-",
            tenant=g.principal.tenant,
            correlation_id=g.s.ids.new_id(IdPrefix.CORRELATION),
            outcome=AuditOutcome.FAILURE,
            details={"reason": code},
        )
    )
    raise DomainValidationError(message, code=code, details=details or None)


@router.post(
    "/knowledge/entries",
    status_code=201,
    response_model=EntryView,
    summary="Publish a scenario entry (default) or create a draft blog / video_demo / presentation",
)
def publish_entry(body: PublishRequest, request: Request, g: PublishDep, key: IdempotencyKeyDep):
    def work() -> EntryView:
        svc = _service(g)
        if body.kind is KnowledgeKind.SCENARIO:
            svc._need(g.principal, KNOWLEDGE_PUBLISH, "knowledge.publish")
            if (
                body.blog is not None
                or body.video_demo is not None
                or body.presentation is not None
            ):
                _reject_audited(
                    g,
                    "knowledge.publish",
                    "content_kind_mismatch",
                    "content does not match the entry kind",
                    kind=body.kind.value,
                )
            if body.scenario_id is None:
                _reject_audited(
                    g,
                    "knowledge.publish",
                    "scenario_id_required",
                    "scenario_id is required when publishing a scenario entry",
                )
            assert body.scenario_id is not None
            detail = svc.publish(
                g.principal,
                scenario_id=body.scenario_id,
                revision_id=body.revision_id,
                metadata=body.raw_metadata(),
                sharing=body.sharing.raw(),
                script_markdown=body.script,
                related_entry_ids=body.related_entry_ids,
            )
            return _detail_view(detail)

        svc._need(g.principal, KNOWLEDGE_PUBLISH, "knowledge.draft.create")
        if body.scenario_id is not None or body.revision_id is not None or body.script is not None:
            _reject_audited(
                g,
                "knowledge.draft.create",
                "scenario_not_allowed_for_kind",
                "scenario_id, revision_id and script apply only to scenario entries",
                kind=body.kind.value,
            )
        detail = svc.create_draft(
            g.principal,
            kind=body.kind,
            metadata=body.raw_metadata(),
            sharing=body.sharing.raw(),
            blog=body.blog.raw() if body.blog is not None else None,
            video_demo=body.video_demo.raw() if body.video_demo is not None else None,
            presentation=body.presentation.raw() if body.presentation is not None else None,
            related_entry_ids=body.related_entry_ids,
        )
        return _detail_view(detail)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


# -------------------------------------------------------------------------------- reads


@router.get("/knowledge/entries/{entry_id}", response_model=EntryView, summary="One entry")
def get_entry(entry_id: str, g: ViewDep) -> EntryView:
    return _detail_view(_service(g).get(g.principal, _eid(entry_id)))


@router.delete(
    "/knowledge/entries/{entry_id}",
    status_code=204,
    summary="Delete a draft entry, removing its assets and freeing tenant quota",
)
def delete_draft_entry(
    entry_id: str,
    g: ManageDep,
    expected_revision: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    _service(g).delete_draft(g.principal, _eid(entry_id), expected_revision=expected_revision)
    return Response(status_code=204)


@router.get(
    "/knowledge/entries/{entry_id}/versions",
    response_model=VersionList,
    summary="The entry's published versions, oldest first",
)
def entry_versions(entry_id: str, g: ViewDep) -> VersionList:
    found = _service(g).versions(g.principal, _eid(entry_id))
    return VersionList(items=[_version_view(v) for v in found])


@router.get(
    "/knowledge/entries/{entry_id}/versions/{number}",
    response_model=VersionView,
    summary="One published version",
)
def entry_version(entry_id: str, number: int, g: ViewDep) -> VersionView:
    return _version_view(_service(g).version(g.principal, _eid(entry_id), number))


# --------------------------------------------------------- drafts, lifecycle & related


@router.put(
    "/knowledge/entries/{entry_id}/draft",
    response_model=EntryView,
    summary="Replace working draft metadata and content (blog, video_demo or presentation)",
)
def save_entry_draft(entry_id: str, body: SaveDraftRequest, g: PublishDep) -> EntryView:
    detail = _service(g).save_draft(
        g.principal,
        _eid(entry_id),
        metadata=body.raw_metadata(),
        blog=body.blog.raw() if body.blog is not None else None,
        video_demo=body.video_demo.raw() if body.video_demo is not None else None,
        presentation=body.presentation.raw() if body.presentation is not None else None,
        related_entry_ids=body.related_entry_ids,
        expected_revision=body.expected_revision,
    )
    return _detail_view(detail)


@router.post(
    "/knowledge/entries/{entry_id}/publish",
    response_model=EntryView,
    summary="Publish a draft as immutable v1, or publish staged draft edits as the next version",
)
def publish_entry_draft(
    entry_id: str,
    request: Request,
    g: PublishDep,
    key: IdempotencyKeyDep,
    body: Annotated[PublishDraftRequest, Body()] = PublishDraftRequest(),
):
    eid = _eid(entry_id)

    def work() -> EntryView:
        detail = _service(g).publish_draft(
            g.principal,
            eid,
            change_note=body.change_note,
            expected_version=body.expected_version,
            expected_revision=body.expected_revision,
        )
        return _detail_view(detail)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.put(
    "/knowledge/entries/{entry_id}/related",
    response_model=EntryView,
    summary="Set related entries (invisible related entries are omitted for readers)",
)
def set_related_entries(entry_id: str, body: RelatedEntriesRequest, g: PublishDep) -> EntryView:
    detail = _service(g).set_related(g.principal, _eid(entry_id), body.related_entry_ids)
    return _detail_view(detail)


@router.post(
    "/knowledge/entries/{entry_id}/versions",
    status_code=201,
    response_model=EntryView,
    summary="Publish the next version (metadata and change note, optionally a new revision)",
)
def new_entry_version(
    entry_id: str, body: NewVersionRequest, request: Request, g: PublishDep, key: IdempotencyKeyDep
):
    eid = _eid(entry_id)

    def work() -> EntryView:
        detail = _service(g).new_version(
            g.principal,
            eid,
            metadata=body.raw_metadata(),
            revision_id=body.revision_id,
            use_latest=body.use_latest,
            expected_version=body.expected_version,
        )
        return _detail_view(detail)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


@router.put(
    "/knowledge/entries/{entry_id}/sharing",
    response_model=EntryView,
    summary="Change audience and right (owner or curator)",
)
def share_entry(entry_id: str, body: SharingRequest, g: ManageDep) -> EntryView:
    detail = _service(g).set_sharing(g.principal, _eid(entry_id), body.raw())
    return _detail_view(detail)


@router.post(
    "/knowledge/entries/{entry_id}/unpublish",
    response_model=EntryView,
    summary="Hide the entry from new use; existing copies and their origin are untouched",
)
def unpublish_entry(entry_id: str, g: ManageDep) -> EntryView:
    return _detail_view(_service(g).unpublish(g.principal, _eid(entry_id)))


@router.post(
    "/knowledge/entries/{entry_id}/republish",
    response_model=EntryView,
    summary="Make an unpublished entry available again",
)
def republish_entry(entry_id: str, g: ManageDep) -> EntryView:
    return _detail_view(_service(g).republish(g.principal, _eid(entry_id)))


# ------------------------------------------------------------------------------- script


@router.put(
    "/knowledge/entries/{entry_id}/script",
    response_model=ScriptView,
    summary="Save the demo script as the next version (Markdown)",
)
def save_script(entry_id: str, body: ScriptRequest, g: PublishDep) -> ScriptView:
    eid = _eid(entry_id)
    svc = _service(g)
    svc.set_script(
        g.principal,
        eid,
        body.markdown,
        change_note=body.change_note,
        expected_version=body.expected_version,
    )
    return _script_view(svc.script(g.principal, eid))


@router.get(
    "/knowledge/entries/{entry_id}/script",
    response_model=ScriptView,
    summary="The latest demo script, as Markdown and as safe HTML",
)
def get_script(entry_id: str, g: ViewDep) -> ScriptView:
    return _script_view(_service(g).script(g.principal, _eid(entry_id)))


@router.get(
    "/knowledge/entries/{entry_id}/script/versions",
    response_model=ScriptHistory,
    summary="The script's version history, oldest first",
)
def script_history(entry_id: str, g: ViewDep) -> ScriptHistory:
    found = _service(g).scripts(g.principal, _eid(entry_id))
    return ScriptHistory(
        items=[
            ScriptRevisionView(
                number=s.number,
                author=s.author,
                created_at=s.created_at,
                change_note=s.change_note,
                digest=s.digest,
                bytes=len(s.markdown.encode("utf-8")),
            )
            for s in found
        ]
    )


@router.get(
    "/knowledge/entries/{entry_id}/script/versions/{number}",
    response_model=ScriptView,
    summary="One version of the demo script",
)
def script_version(entry_id: str, number: int, g: ViewDep) -> ScriptView:
    return _script_view(_service(g).script(g.principal, _eid(entry_id), number))


# -------------------------------------------------------------------------------- video


@router.put(
    "/knowledge/entries/{entry_id}/video",
    response_model=EntryView,
    summary="Set the demo video to an external link (stored; the server never fetches it)",
)
def set_video(entry_id: str, body: VideoLinkRequest, g: PublishDep) -> EntryView:
    return _detail_view(_service(g).set_video_link(g.principal, _eid(entry_id), body.url))


@router.delete(
    "/knowledge/entries/{entry_id}/video",
    response_model=EntryView,
    summary="Remove the demo video (an uploaded one is deleted too)",
)
def clear_video(entry_id: str, g: PublishDep) -> EntryView:
    return _detail_view(_service(g).clear_video(g.principal, _eid(entry_id)))


# ------------------------------------------------------------------------------- uploads


@router.post(
    "/knowledge/entries/{entry_id}/uploads",
    status_code=201,
    response_model=UploadView,
    summary="Declare an upload of a video, image, document or attachment (chunked)",
)
def begin_upload(entry_id: str, body: UploadRequest, g: PublishDep) -> UploadView:
    upload = _service(g).begin_upload(
        g.principal,
        _eid(entry_id),
        kind=body.kind,
        name=body.name,
        declared_type=body.declared_type,
        size=body.size,
    )
    return _upload_view(upload)


@router.put(
    "/knowledge/uploads/{upload_id}",
    response_model=UploadView,
    summary="Send the next chunk of raw bytes (at most 1 MiB) at the given offset",
)
async def upload_chunk(
    upload_id: str, request: Request, g: PublishDep, offset: Annotated[int, Query(ge=0)]
) -> UploadView:
    data = await request.body()
    upload = await run_in_threadpool(
        _service(g).append_chunk, g.principal, _aid(upload_id), offset, data
    )
    return _upload_view(upload)


@router.post(
    "/knowledge/uploads/{upload_id}/complete",
    status_code=201,
    response_model=AssetView,
    summary="Finish an upload: sniff, check and store the content by its checksum",
)
def complete_upload(upload_id: str, g: PublishDep) -> AssetView:
    asset = _service(g).complete_upload(g.principal, _aid(upload_id))
    return _asset_view(asset.entry_id, asset)


@router.delete(
    "/knowledge/uploads/{upload_id}", status_code=204, summary="Abandon an upload in progress"
)
def abort_upload(upload_id: str, g: PublishDep) -> Response:
    _service(g).abort_upload(g.principal, _aid(upload_id))
    return Response(status_code=204)


# -------------------------------------------------------------------------------- assets


@router.get(
    "/knowledge/entries/{entry_id}/assets",
    response_model=AssetsView,
    summary="The entry's assets (video upload and attachments)",
)
def list_assets(entry_id: str, g: ViewDep) -> AssetsView:
    eid = _eid(entry_id)
    return AssetsView(items=[_asset_view(eid, a) for a in _service(g).assets(g.principal, eid)])


@router.delete(
    "/knowledge/entries/{entry_id}/assets/{asset_id}",
    response_model=EntryView,
    summary="Remove an asset",
)
def remove_asset(entry_id: str, asset_id: str, g: PublishDep) -> EntryView:
    detail = _service(g).remove_asset(g.principal, _eid(entry_id), _aid(asset_id))
    return _detail_view(detail)


_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: str | None, size: int) -> tuple[int, int] | Literal["unsatisfiable"] | None:
    """The inclusive byte range a ``Range`` header asks for, ``None`` to serve everything (no
    header, or one this server does not understand, which RFC 9110 says to ignore), or
    ``"unsatisfiable"`` (416): a single range outside the content, or several ranges."""
    if header is None:
        return None
    if "," in header:
        return "unsatisfiable"
    found = _RANGE.match(header.strip())
    if found is None:
        return None
    first, last = found.groups()
    if first == "" and last == "":
        return None
    if first == "":  # the final N bytes
        count = int(last)
        if count == 0 or size == 0:
            return "unsatisfiable"
        return max(size - count, 0), size - 1
    start = int(first)
    end = size - 1 if last == "" else min(int(last), size - 1)
    if start >= size or (last != "" and int(last) < start):
        return "unsatisfiable"
    return start, end


@router.get(
    "/knowledge/entries/{entry_id}/assets/{asset_id}",
    summary="Download an asset (authorised on every request; HTTP Range supported)",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}, 206: {"description": "Range"}},
)
def download_asset(entry_id: str, asset_id: str, request: Request, g: ViewDep) -> Response:
    stream = _service(g).open_asset(g.principal, _eid(entry_id), _aid(asset_id))
    asset, handle = stream.asset, stream.handle
    chosen = parse_range(request.headers.get("range"), asset.size)
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": f'"{asset.digest.removeprefix("sha256:")}"',
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "Content-Disposition": (
            f'{"inline" if asset.kind == "video" else "attachment"}; filename="{asset.name}"'
        ),
    }
    if chosen == "unsatisfiable":
        handle.close()
        headers["Content-Range"] = f"bytes */{asset.size}"
        return Response(status_code=416, headers=headers)
    if chosen is None:
        start, end, status = 0, asset.size - 1, 200
    else:
        (start, end), status = chosen, 206
        headers["Content-Range"] = f"bytes {start}-{end}/{asset.size}"
    headers["Content-Length"] = str(max(end - start + 1, 0))
    return StreamingResponse(
        read_range(handle, start, end),
        status_code=status,
        media_type=asset.media_type,
        headers=headers,
    )


# ----------------------------------------------------------------------------- use / launch


def _library_sharing() -> Sharing:
    return Sharing(audience=Audience.PRIVATE)


@router.post(
    "/knowledge/entries/{entry_id}/use",
    status_code=201,
    response_model=UsedView,
    summary="Copy a scenario entry into a new scenario of the caller's own (needs the use right)",
)
def use_entry(
    entry_id: str, body: UseRequest, request: Request, g: ViewDep, key: IdempotencyKeyDep
):
    eid = _eid(entry_id)
    _service(g).use_right(g.principal, eid)  # an invisible entry is the one 404, first
    g.require(Action.TOPOLOGY_EDIT, resource_type="scenario")

    def work() -> UsedView:
        created = g.s.scenarios.create_from_library(
            Caller.of(g.principal),
            principal=g.principal,
            entry_id=eid,
            title=body.title,
            project=body.project,
            sharing=_library_sharing(),
        )
        return _used(created)

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/scenarios/{b['scenario_id']}",
    )


def _used(scenario: Any) -> UsedView:
    origin = scenario.origin
    return UsedView(
        scenario_id=scenario.id,
        title=scenario.title,
        origin={"kind": origin.kind, "id": origin.id, "topology_hash": origin.topology_hash},
    )


@router.post(
    "/knowledge/entries/{entry_id}/launch",
    status_code=202,
    summary="Use a scenario entry, then launch it through the normal instance launch checks",
)
def launch_entry(
    entry_id: str, body: LaunchEntryRequest, request: Request, g: ViewDep, key: IdempotencyKeyDep
):
    """Needs the *use* right on a published ``scenario`` entry. The copy is approved on the spot
    only when the caller holds the submit and approve permissions; otherwise the copy is kept as
    a draft and the answer is 409 ``copy_needs_approval`` naming it (launch refuses unapproved
    content). Everything after that is the instance launch of ``POST /instances``, unchanged."""
    eid = _eid(entry_id)
    _service(g).use_right(g.principal, eid)  # an invisible entry is the one 404, first
    g.require(Action.RESERVATION_CREATE, resource_type="instance", project=body.project)
    caller = Caller.of(g.principal)
    scenarios = g.s.scenarios
    if body.scenario_id is not None:
        held = scenarios.get(caller, body.scenario_id).scenario
        if held.origin is None or held.origin.kind != "library_entry" or held.origin.id != eid:
            raise ConflictError(
                "that scenario is not a copy of this entry", code="scenario_not_from_entry"
            )
        scenario_id = held.id
    else:
        g.require(Action.TOPOLOGY_EDIT, resource_type="scenario")

        def copy() -> UsedView:
            created = scenarios.create_from_library(
                caller,
                principal=g.principal,
                entry_id=eid,
                title=body.title,
                project=body.project,
                sharing=_library_sharing(),
            )
            if g.allowed(Action.TOPOLOGY_SUBMIT, resource_type="scenario") and g.allowed(
                Action.TOPOLOGY_APPROVE, resource_type="scenario"
            ):
                scenarios.submit(caller, created.id)
                scenarios.approve(caller, created.id, comment=f"library entry {eid}")
            else:
                raise ConflictError(
                    "the copy needs approval before it can be launched",
                    code="copy_needs_approval",
                    details={"scenario_id": created.id},
                )
            return _used(created)

        made = run_idempotent(
            g.s,
            g.principal,
            request,
            f"{key}:copy" if key else None,
            {"entry": eid, "title": body.title, "project": body.project},
            201,
            copy,
        )
        scenario_id = UsedView.model_validate_json(bytes(made.body)).scenario_id
    launch = LaunchBody(
        scenario_id=scenario_id,
        window=body.window,
        variables=body.variables,
        connection=body.connection,
        project=body.project,
        title=body.title,
        access_grants=body.access_grants,
    )
    return launch_instance(launch, request, g, f"{key}:launch" if key else None)
