"""Scenario records (task T47; vocabulary: a *scenario* is a named, versioned canvas design).

A :class:`Scenario` wraps one T04 revision lineage (``topology_id``). The revisions hold the
*content* (nodes, links, settings) and are immutable once approved; the scenario holds
everything around it: title, summary, tags, owner, tenant and project, status, who may see and
use it (decision D15), a working draft pointer, and the canvas **layout**, kept here, outside
the topology content hash, so saving where a node sits never touches an approved revision.

Status
    ``draft`` (a working draft revision is open and editable), ``in_review`` (the draft was
    submitted; frozen until approved, rejected or withdrawn), ``approved`` (the latest
    revision is approved and no draft is open), ``archived`` (hidden from default lists;
    ``restore_status`` remembers where to return to).

Versions
    ``version`` counts content changes (every change but a layout save) and is what a draft
    save is checked against; ``layout_version`` counts layout saves. A stale save is a
    conflict that names the live version.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field, PositiveInt, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    CanvasLayout,
    ContentHash,
    DomainModel,
    Name,
    RevisionId,
    ScenarioId,
    TopologyId,
    UtcDatetime,
    looks_like_secret_value,
)

MAX_TAGS = 20
MAX_SHARED_USERS = 100
MAX_SUMMARY_LENGTH = 2000


class ScenarioStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    ARCHIVED = "archived"


class Audience(StrEnum):
    """Who besides the owner may reach a scenario (decision D15). ``platform`` audiences
    belong to published library entries (T55) and are not offered for working scenarios."""

    PRIVATE = "private"
    USERS = "users"
    TENANT = "tenant"


class Right(StrEnum):
    """What an audience may do: ``view`` reads, ``use`` also copies it into its own
    scenario, ``edit`` also changes it."""

    VIEW = "view"
    USE = "use"
    EDIT = "edit"

    @property
    def rank(self) -> int:
        return _RIGHT_ORDER.index(self)

    def covers(self, wanted: Right) -> bool:
        return self.rank >= wanted.rank


_RIGHT_ORDER = [Right.VIEW, Right.USE, Right.EDIT]

Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,39}$")]
Title = Annotated[str, StringConstraints(min_length=1, max_length=200)]


def _no_control(value: str, what: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise PydanticCustomError(
            "control_characters", "{what} must not contain control characters", {"what": what}
        )
    if looks_like_secret_value(value):
        raise PydanticCustomError(
            "secret_value_forbidden", "{what} looks like a credential", {"what": what}
        )
    return value


class Sharing(DomainModel):
    """Audience and right. The owner and tenant administrators always reach the scenario."""

    audience: Audience = Audience.TENANT
    right: Right = Right.VIEW
    users: tuple[Name, ...] = ()

    @field_validator("users")
    @classmethod
    def _users(cls, users: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(users)))
        if len(unique) > MAX_SHARED_USERS:
            raise PydanticCustomError(
                "too_many_users",
                "a scenario can be shared with at most {n} users",
                {"n": MAX_SHARED_USERS},
            )
        return unique

    @model_validator(mode="after")
    def _consistent(self) -> Sharing:
        if self.audience is Audience.USERS and not self.users:
            raise PydanticCustomError("users_required", "a users audience names at least one user")
        if self.audience is not Audience.USERS and self.users:
            raise PydanticCustomError("users_not_allowed", "only a users audience names users")
        if self.audience is Audience.PRIVATE and self.right is not Right.VIEW:
            raise PydanticCustomError(
                "private_has_no_right", "a private scenario has no audience right"
            )
        return self


class Origin(DomainModel):
    """Where a scenario's content came from (decision D15: a copy records its origin)."""

    kind: Literal["scenario", "library_entry", "template", "import"]
    id: Name | None = None
    topology_hash: ContentHash | None = None


class Scenario(DomainModel):
    id: ScenarioId
    tenant: Name
    project: Name | None = None
    owner: Name
    created_by: Name
    created_at: UtcDatetime
    updated_at: UtcDatetime
    title: Title
    summary: Annotated[str, StringConstraints(max_length=MAX_SUMMARY_LENGTH)] = ""
    tags: tuple[Tag, ...] = ()
    status: ScenarioStatus = ScenarioStatus.DRAFT
    restore_status: ScenarioStatus | None = None
    """Set exactly while archived: the status ``restore`` returns to."""
    topology_id: TopologyId
    draft_revision_id: RevisionId | None = None
    """The open working draft (a T04 draft revision); ``None`` while approved with no draft."""
    latest_approved_revision_id: RevisionId | None = None
    version: PositiveInt = 1
    layout: CanvasLayout = CanvasLayout()
    layout_version: Annotated[int, Field(ge=0)] = 0
    sharing: Sharing = Sharing()
    origin: Origin | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise PydanticCustomError("title_blank", "a scenario needs a title")
        return _no_control(value, "title")

    @field_validator("summary")
    @classmethod
    def _summary(cls, value: str) -> str:
        if any((ord(c) < 32 and c not in "\n\t") or ord(c) == 127 for c in value):
            raise PydanticCustomError(
                "control_characters", "summary must not contain control characters"
            )
        if looks_like_secret_value(value):
            raise PydanticCustomError("secret_value_forbidden", "summary looks like a credential")
        return value

    @field_validator("tags")
    @classmethod
    def _tags(cls, tags: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(tags)))
        if len(unique) > MAX_TAGS:
            raise PydanticCustomError("too_many_tags", "at most {n} tags", {"n": MAX_TAGS})
        return unique

    @model_validator(mode="after")
    def _consistent(self) -> Scenario:
        if (self.status is ScenarioStatus.ARCHIVED) != (self.restore_status is not None):
            raise PydanticCustomError(
                "archive_state", "restore_status is set exactly while the scenario is archived"
            )
        effective = self.restore_status or self.status
        if effective is ScenarioStatus.ARCHIVED:
            raise PydanticCustomError(
                "archive_state", "an archived scenario cannot restore to archived"
            )
        if effective in (ScenarioStatus.DRAFT, ScenarioStatus.IN_REVIEW):
            if self.draft_revision_id is None:
                raise PydanticCustomError(
                    "draft_missing", "a draft or in-review scenario has a working draft"
                )
        else:
            if self.draft_revision_id is not None:
                raise PydanticCustomError("draft_present", "an approved scenario has no open draft")
            if self.latest_approved_revision_id is None:
                raise PydanticCustomError(
                    "approved_missing", "an approved scenario has an approved revision"
                )
        return self

    @property
    def archived(self) -> bool:
        return self.status is ScenarioStatus.ARCHIVED

    @property
    def effective_status(self) -> ScenarioStatus:
        """The status ignoring archival (what ``restore`` returns to)."""
        return self.restore_status or self.status
