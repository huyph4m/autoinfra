"""Knowledge center records (task T55; decisions D12, D15).

A **library entry** is a published, immutable snapshot of an approved scenario revision with
reader metadata. The :class:`Entry` is the mutable shell (who may see and use it, published or
not, the current version, the demo video); every :class:`EntryVersion` is frozen: it pins the
source revision and its digest and carries its own copy of the topology, so later changes to
the source scenario never reach it. Demo material lives beside the versions: the Markdown demo
script with its version history (:class:`ScriptVersion`), and assets (:class:`Asset`) held in
a content-addressed blob store.

Audience and right (D15)
    ``private`` (owner only), ``users`` (named users), ``tenant`` (the publishing tenant) and
    ``platform`` (every tenant), each with a right: ``view`` reads, ``use`` also copies the
    snapshot into the user's own scenario, ``edit`` also publishes versions and changes the
    script and assets. A platform audience never grants ``edit``.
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
    LibraryEntryId,
    Name,
    RevisionId,
    ScenarioId,
    Topology,
    UtcDatetime,
    looks_like_secret_value,
)
from cyberrange.scenarios import Right

MAX_TAGS = 20
MAX_PRODUCTS = 20
MAX_SHARED_USERS = 100
MAX_SUMMARY_LENGTH = 2000
MAX_CHANGE_NOTE = 1000
MAX_URL_LENGTH = 2048

Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}$")]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Difficulty = Literal["beginner", "intermediate", "advanced", "expert"]


class EntryAudience(StrEnum):
    PRIVATE = "private"
    USERS = "users"
    TENANT = "tenant"
    PLATFORM = "platform"


class EntryStatus(StrEnum):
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
    """Reader metadata of one version."""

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


class EntryVersion(DomainModel):
    """One immutable published snapshot. ``topology`` is the approved revision's content as it
    was when published; ``revision_digest`` is its content hash, re-checked on every use."""

    entry_id: LibraryEntryId
    number: PositiveInt
    metadata: EntryMetadata
    author: Name
    published_at: UtcDatetime
    source_scenario_id: ScenarioId
    source_revision_id: RevisionId
    revision_digest: ContentHash
    topology: Topology
    layout: CanvasLayout = CanvasLayout()


class VideoRef(DomainModel):
    """The demo video: an external link (never fetched by the server) or an uploaded asset."""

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


class Entry(DomainModel):
    id: LibraryEntryId
    tenant: Name
    owner: Name
    created_at: UtcDatetime
    updated_at: UtcDatetime
    status: EntryStatus = EntryStatus.PUBLISHED
    sharing: EntrySharing = EntrySharing()
    current_version: PositiveInt = 1
    video: VideoRef | None = None
    revision: PositiveInt = 1
    """Bumped by every change of this record; the store's compare-and-set key."""

    @property
    def published(self) -> bool:
        return self.status is EntryStatus.PUBLISHED


class ScriptVersion(DomainModel):
    entry_id: LibraryEntryId
    number: PositiveInt
    markdown: str
    author: Name
    created_at: UtcDatetime
    change_note: Annotated[str, StringConstraints(max_length=MAX_CHANGE_NOTE)] = ""
    digest: ContentHash


AssetKind = Literal["video", "attachment"]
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
