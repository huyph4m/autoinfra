"""Knowledge center routes (task T55; decisions D12, D15; invariants 14, 16).

``/knowledge/entries`` - the library of published scenarios: publish an approved scenario
revision, list and search (title, tags, summary and demo-script text; filter by category,
product and tag), read, version, share, unpublish and republish; the demo script (Markdown with
version history, rendered without active content), the demo video (an external link, stored and
never fetched, or an upload) and attachments; *use* (copy into the caller's own scenario with the
origin recorded) and *launch* (use, then the normal instance launch checks).

Rights are the catalog permissions ``knowledge.view`` (read), ``knowledge.publish`` (publish,
add versions, scripts and assets) and ``knowledge.manage`` (curate: platform audience, and
unpublish or re-share any entry of the tenant); what a caller may do to one entry then follows
its audience and right (D15). An entry the caller may not view is the same 404 as a missing one.

Uploads are chunked so the transport body limit applies to each request before anything reads
it: ``POST .../uploads`` declares kind, type and size, ``PUT /knowledge/uploads/{id}?offset=N``
sends raw bytes (at most 1 MiB each), ``POST /knowledge/uploads/{id}/complete`` sniffs the
content, checks it against the declaration and the limits, and stores it by its SHA-256.
Downloads are authorised on every request and support HTTP ``Range``.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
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
from cyberrange.domain import ConflictError, DomainValidationError, IdPrefix
from cyberrange.knowledge import (
    Asset,
    EntryAudience,
    EntryDetail,
    EntryMetadata,
    EntryRow,
    EntrySharing,
    EntryStatus,
    EntryVersion,
    KnowledgeService,
    ScriptVersion,
    Upload,
    read_range,
)
from cyberrange.policy import Action
from cyberrange.policy.catalog import KNOWLEDGE_MANAGE, KNOWLEDGE_PUBLISH, KNOWLEDGE_VIEW
from cyberrange.rbac import requires_permission
from cyberrange.scenarios import Audience, Caller, Right, Sharing

router = APIRouter(tags=["knowledge"])

_SORT_FIELDS = ("title", "category", "difficulty", "published_at", "updated_at", "version")
_FILENAME = re.compile(r"^[ -~]{1,100}$")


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
    """Changing sharing, unpublishing and republishing need the entry's owner or
    ``knowledge.manage``; the service refuses (audited) anyone else."""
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


class AssetView(m.View):
    id: str
    kind: Literal["video", "attachment"]
    name: str
    media_type: str
    size: int
    digest: str
    created_by: str
    created_at: datetime
    download: str = Field(description="Authorised on every request; supports Range.")


class TopologySummary(m.View):
    node_count: int
    link_count: int
    node_types: list[str]


class EntrySummary(m.View):
    id: str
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
    published_at: datetime
    has_video: bool
    created_at: datetime
    updated_at: datetime


class EntryList(m.ListView):
    items: list[EntrySummary]


class EntryView(EntrySummary):
    manage: bool = Field(description="The caller may unpublish and re-share (owner or curator).")
    revision_digest: str = Field(description="Content hash of the pinned approved revision.")
    source_scenario_id: str | None = Field(description="Shown to holders of the edit right only.")
    source_revision_id: str | None
    topology: TopologySummary
    video: VideoView | None
    script_version: int | None
    assets: list[AssetView]


class VersionView(m.View):
    number: int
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
    kind: Literal["video", "attachment"]
    name: str
    declared_type: str
    declared_size: int
    received: int
    complete: bool


class UsedView(m.View):
    scenario_id: str
    title: str
    origin: dict[str, Any]


class SharingRequest(m.StrictRequest):
    audience: EntryAudience = EntryAudience.PRIVATE
    right: Right = Right.VIEW
    users: list[str] = Field(default_factory=list, max_length=100)

    def model(self) -> EntrySharing:
        try:
            return EntrySharing(audience=self.audience, right=self.right, users=tuple(self.users))
        except Exception as exc:  # pydantic validation of the domain model
            raise DomainValidationError(
                "the sharing settings are not valid", code="sharing_invalid"
            ) from exc


class ResourcesRequest(m.StrictRequest):
    vcpu: int = Field(default=0, ge=0, le=100_000)
    memory_mb: int = Field(default=0, ge=0, le=100_000_000)
    storage_gb: int = Field(default=0, ge=0, le=10_000_000)


class MetadataRequest(m.StrictRequest):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=2000)
    category: str = Field(min_length=1, max_length=40)
    tags: list[str] = Field(default_factory=list, max_length=20)
    products: list[str] = Field(default_factory=list, max_length=20)
    difficulty: Literal["beginner", "intermediate", "advanced", "expert"] = "intermediate"
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=100_000)
    estimated_resources: ResourcesRequest = Field(default_factory=ResourcesRequest)
    change_note: str = Field(default="", max_length=1000)

    def model(self) -> EntryMetadata:
        return EntryMetadata.parse(
            {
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
        )


class PublishRequest(MetadataRequest):
    scenario_id: str = Field(min_length=1, max_length=100)
    revision_id: str | None = Field(
        default=None, max_length=100, description="An approved revision; default: the latest."
    )
    sharing: SharingRequest = Field(default_factory=SharingRequest)
    script: str | None = Field(
        default=None, max_length=300_000, description="The demo script (Markdown)."
    )


class NewVersionRequest(MetadataRequest):
    revision_id: str | None = Field(default=None, max_length=100)
    use_latest: bool = Field(
        default=False, description="Re-snapshot the source scenario's latest approved revision."
    )
    expected_version: int | None = Field(default=None, ge=1)


class ScriptRequest(m.StrictRequest):
    markdown: str = Field(max_length=300_000)
    change_note: str = Field(default="", max_length=1000)
    expected_version: int | None = Field(
        default=None, ge=0, description="The script version being edited (0: none yet)."
    )


class VideoLinkRequest(m.StrictRequest):
    url: str = Field(min_length=1, max_length=2048)


class UploadRequest(m.StrictRequest):
    kind: Literal["video", "attachment"]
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
    )


def _summary_fields(
    entry: Any, version: EntryVersion, right: Right, *, has_video: bool
) -> dict[str, Any]:
    meta = version.metadata
    return {
        "id": entry.id,
        "tenant": entry.tenant,
        "owner": entry.owner,
        "status": entry.status,
        "sharing": SharingView(
            audience=entry.sharing.audience,
            right=entry.sharing.right,
            users=list(entry.sharing.users),
        ),
        "right": right,
        "version": version.number,
        "title": meta.title,
        "summary": meta.summary,
        "category": meta.category,
        "tags": list(meta.tags),
        "products": list(meta.products),
        "difficulty": meta.difficulty,
        "estimated_duration_minutes": meta.estimated_duration_minutes,
        "estimated_resources": ResourcesView(**meta.estimated_resources.to_data()),
        "author": version.author,
        "change_note": meta.change_note,
        "published_at": version.published_at,
        "has_video": has_video,
        "created_at": entry.created_at,
        "updated_at": entry.updated_at,
    }


def _row_view(row: EntryRow) -> EntrySummary:
    return EntrySummary(
        **_summary_fields(row.entry, row.version, row.right, has_video=row.entry.video is not None)
    )


def _detail_view(d: EntryDetail) -> EntryView:
    entry, version = d.entry, d.version
    editor = d.right.covers(Right.EDIT)
    video = (
        VideoView(kind=entry.video.kind, url=entry.video.url, asset_id=entry.video.asset_id)
        if entry.video
        else None
    )
    topology = version.topology
    return EntryView(
        **_summary_fields(entry, version, d.right, has_video=video is not None),
        manage=d.manage,
        revision_digest=version.revision_digest,
        source_scenario_id=version.source_scenario_id if editor else None,
        source_revision_id=version.source_revision_id if editor else None,
        topology=TopologySummary(
            node_count=len(topology.nodes),
            link_count=len(topology.links),
            node_types=sorted({n.type.value for n in topology.nodes}),
        ),
        video=video,
        script_version=d.script.number if d.script else None,
        assets=[_asset_view(entry.id, a) for a in d.assets],
    )


def _version_view(v: EntryVersion) -> VersionView:
    meta = v.metadata
    return VersionView(
        number=v.number,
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
        "title": lambda r: r.version.metadata.title.lower(),
        "category": lambda r: r.version.metadata.category,
        "difficulty": lambda r: r.version.metadata.difficulty,
        "published_at": lambda r: r.version.published_at,
        "updated_at": lambda r: r.entry.updated_at,
        "version": lambda r: r.version.number,
    },
    default_sort="title",
    search=lambda r: (r.text,),
)
assert set(_LIST.sorts) == set(_SORT_FIELDS)


# ------------------------------------------------------------------------ list / publish


@router.get(
    "/knowledge/entries",
    response_model=EntryList,
    summary="Search the library: entries the caller may view",
)
def list_entries(
    g: ViewDep,
    query: ListQueryDep,
    category: str | None = None,
    product: str | None = None,
    tag: str | None = None,
    status: Literal["published", "unpublished"] | None = None,
) -> EntryList:
    """Tenant- and audience-scoped; ``q`` searches title, summary, category, tags, products and
    the demo script. Default order: title, then ID. Unpublished entries are listed only to their
    owner and the tenant's curators, with ``status=unpublished``."""
    rows = _service(g).list(
        g.principal,
        category=category,
        product=product,
        tag=tag,
        status=EntryStatus(status) if status else None,
    )
    page = paginate(rows, query, _LIST)
    return EntryList(items=[_row_view(r) for r in page.items], **page.meta())


@router.post(
    "/knowledge/entries",
    status_code=201,
    response_model=EntryView,
    summary="Publish an approved scenario revision as a library entry (version 1)",
)
def publish_entry(body: PublishRequest, request: Request, g: PublishDep, key: IdempotencyKeyDep):
    def work() -> EntryView:
        detail = _service(g).publish(
            g.principal,
            scenario_id=body.scenario_id,
            revision_id=body.revision_id,
            metadata=body.model(),
            sharing=body.sharing.model(),
            script_markdown=body.script,
        )
        return _detail_view(detail)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


# -------------------------------------------------------------------------------- reads


@router.get("/knowledge/entries/{entry_id}", response_model=EntryView, summary="One entry")
def get_entry(entry_id: str, g: ViewDep) -> EntryView:
    return _detail_view(_service(g).get(g.principal, _eid(entry_id)))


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


# ---------------------------------------------------------------------------- lifecycle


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
            metadata=body.model(),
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
    detail = _service(g).set_sharing(g.principal, _eid(entry_id), body.model())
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
    summary="Declare an upload of a demo video or an attachment (chunked)",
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
    summary="Copy the entry into a new scenario of the caller's own (needs the use right)",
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
    summary="Use the entry, then launch it through the normal instance launch checks",
)
def launch_entry(
    entry_id: str, body: LaunchEntryRequest, request: Request, g: ViewDep, key: IdempotencyKeyDep
):
    """Needs the *use* right on the entry. The copy is approved on the spot only when the caller
    holds the submit and approve permissions; otherwise the copy is kept as a draft and the
    answer is 409 ``copy_needs_approval`` naming it (launch refuses unapproved content).
    Everything after that is the instance launch of ``POST /instances``, unchanged."""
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
