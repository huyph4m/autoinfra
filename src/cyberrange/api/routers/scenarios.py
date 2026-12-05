"""Scenario routes (task T47): the scenario service over HTTP.

``/scenarios`` - create (blank, from a topology document, a template or a library entry, or by
importing a package), list with search, filters, sorting and pagination, read, rename and
retag, save the working draft (optimistic concurrency), save the layout, validate, submit,
withdraw, approve, reject, diff, duplicate, transfer ownership, share, archive, restore,
delete, and export as one package.

Authorisation is the topology permissions of T41 (``topology.view`` reads, ``topology.edit``
changes, ``topology.submit`` submits, ``topology.approve`` approves and rejects), checked
before anything is looked up so a caller without them learns nothing; what a caller may do to
one scenario then follows its sharing rights (decision D15) and tenant scope, and an
invisible scenario is the same 404 as a missing one (invariant 16).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    entity_id,
    run_idempotent,
)
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.views import diagnostics_view, revision_view
from cyberrange.domain import CyberRangeError, DomainValidationError, IdPrefix
from cyberrange.identity import IdentityService, UserStatus
from cyberrange.policy import Action
from cyberrange.scenarios import (
    Audience,
    Caller,
    Right,
    Scenario,
    ScenarioDetail,
    ScenarioEntry,
    ScenarioService,
    ScenarioStatus,
    Sharing,
)

router = APIRouter(tags=["scenarios"])

_SORT_FIELDS = ("title", "status", "owner", "created_at", "updated_at", "version")


# ----------------------------------------------------------------------------- schemas


class SharingView(m.View):
    audience: Audience
    right: Right
    users: list[str]


class OriginView(m.View):
    kind: str
    id: str | None
    topology_hash: str | None


class ScenarioSummary(m.View):
    id: str
    tenant: str
    project: str | None
    owner: str
    title: str
    summary: str
    tags: list[str]
    status: ScenarioStatus
    restore_status: ScenarioStatus | None = Field(description="Set while archived.")
    version: int = Field(description="Content version; a draft save must name the current one.")
    layout_version: int
    topology_id: str
    sharing: SharingView
    right: Right = Field(description="The caller's right on this scenario.")
    origin: OriginView | None
    created_by: str
    created_at: datetime
    updated_at: datetime


class ScenarioList(m.ListView):
    items: list[ScenarioSummary]


class ScenarioView(ScenarioSummary):
    draft_revision_id: str | None
    latest_approved_revision_id: str | None
    approved_number: int | None
    topology_hash: str = Field(description="Content hash of the working content (no layout).")
    topology: dict[str, Any] = Field(description="The working content: draft, else approved.")
    layout: dict[str, Any] = Field(description="Positions, sticky notes and viewport.")
    validation: m.DiagnosticsView | None


class ExportView(m.View):
    filename: str
    content_hash: str
    package: str = Field(
        description="The scenario package (YAML text): topology, layout, metadata."
    )


class SharingRequest(m.StrictRequest):
    audience: Audience = Audience.TENANT
    right: Right = Right.VIEW
    users: list[str] = Field(default_factory=list, max_length=100)

    def model(self) -> Sharing:
        try:
            return Sharing(audience=self.audience, right=self.right, users=tuple(self.users))
        except Exception as exc:  # pydantic validation of the domain model
            raise DomainValidationError(
                "the sharing settings are not valid", code="sharing_invalid"
            ) from exc


class CreateScenarioRequest(m.StrictRequest):
    title: str | None = Field(
        default=None,
        max_length=200,
        description="Required unless created from a template or entry.",
    )
    summary: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    project: str | None = Field(default=None, max_length=63)
    topology: dict[str, Any] | None = Field(
        default=None, description="Start from this topology document (else a blank canvas)."
    )
    layout: dict[str, Any] | None = Field(default=None, description="With ``topology`` only.")
    template_id: str | None = Field(default=None, max_length=100)
    variables: dict[str, Any] | None = Field(default=None, description="With ``template_id``.")
    library_entry_id: str | None = Field(default=None, max_length=100)
    sharing: SharingRequest | None = None


class ImportScenarioRequest(m.StrictRequest):
    package: str = Field(description="A scenario package as YAML text (at most 1 MiB).")
    title: str | None = Field(default=None, max_length=200)
    project: str | None = Field(default=None, max_length=63)
    sharing: SharingRequest | None = None


class UpdateScenarioRequest(m.StrictRequest):
    title: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=2000)
    tags: list[str] | None = Field(default=None, max_length=20)
    expected_version: int | None = Field(default=None, ge=1)


class SaveDraftRequest(m.StrictRequest):
    topology: dict[str, Any]
    layout: dict[str, Any] | None = None
    expected_version: int = Field(
        ge=1, description="The scenario's current version; a stale one is 409 version_conflict."
    )
    comment: str = Field(default="", max_length=4000)


class SaveLayoutRequest(m.StrictRequest):
    layout: dict[str, Any]
    expected_layout_version: int | None = Field(default=None, ge=0)


class DuplicateRequest(m.StrictRequest):
    title: str | None = Field(default=None, max_length=200)
    project: str | None = Field(default=None, max_length=63)


class TransferRequest(m.StrictRequest):
    new_owner: str = Field(min_length=1, max_length=63)


# ------------------------------------------------------------------------------ helpers


def _service(g: Gate) -> ScenarioService:
    return g.s.scenarios


def _caller(g: Gate) -> Caller:
    return Caller.of(g.principal)


def _sid(raw: str) -> str:
    return entity_id("scenario", raw, IdPrefix.SCENARIO)


def _tags(raw: list[str] | None) -> tuple[str, ...]:
    return tuple(raw or ())


def _summary(entry: ScenarioEntry) -> ScenarioSummary:
    return _summary_of(entry.scenario, entry.right)


def _summary_of(s: Scenario, right: Right) -> ScenarioSummary:
    return ScenarioSummary(
        id=s.id,
        tenant=s.tenant,
        project=s.project,
        owner=s.owner,
        title=s.title,
        summary=s.summary,
        tags=list(s.tags),
        status=s.status,
        restore_status=s.restore_status,
        version=s.version,
        layout_version=s.layout_version,
        topology_id=s.topology_id,
        sharing=SharingView(
            audience=s.sharing.audience, right=s.sharing.right, users=list(s.sharing.users)
        ),
        right=right,
        origin=OriginView(kind=s.origin.kind, id=s.origin.id, topology_hash=s.origin.topology_hash)
        if s.origin
        else None,
        created_by=s.created_by,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


def _detail_view(detail: ScenarioDetail) -> ScenarioView:
    working = detail.draft or detail.latest_approved
    assert working is not None
    base = _summary_of(detail.scenario, detail.right)
    return ScenarioView(
        **base.model_dump(),
        draft_revision_id=detail.scenario.draft_revision_id,
        latest_approved_revision_id=detail.scenario.latest_approved_revision_id,
        approved_number=detail.latest_approved.number if detail.latest_approved else None,
        topology_hash=working.content_hash,
        topology=working.topology.to_data(),
        layout=detail.scenario.layout.to_data(),
        validation=diagnostics_view(working.validation) if working.validation else None,
    )


def _view(g: Gate, scenario: Scenario) -> ScenarioView:
    """The detail view of a scenario the caller just changed (re-read with the caller's right)."""
    return _detail_view(_service(g).get(_caller(g), scenario.id))


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/scenarios/{body['id']}"


def _require(g: Gate, action: Action, sid: str = "-") -> None:
    g.require(action, resource_type="scenario", resource_id=sid)


_LIST = ListSpec[ScenarioSummary](
    sorts=attr_sorts(*_SORT_FIELDS),
    default_sort="-updated_at",
    search=lambda s: (s.id, s.title, s.summary, " ".join(s.tags)),
)
_REVISIONS = ListSpec[m.RevisionView](
    sorts=attr_sorts("submitted_at", "updated_at", "number", "status"),
    default_sort="submitted_at",
    search=lambda v: (v.id, v.comment, v.submitted_by),
)


class _IdentityMembers:
    """Membership of a tenant, answered by the identity service as the acting user. Anything
    it cannot answer (unknown user, refused scope) is "not a member" (fail closed)."""

    def __init__(self, identity: IdentityService, actor: str) -> None:
        self._identity = identity
        self._actor = actor

    def is_member(self, user_id: str, tenant: str) -> bool:
        try:
            user = self._identity.get_user(actor=self._actor, scope=tenant, user_id=user_id)
        except CyberRangeError:
            return False
        return user.status is UserStatus.ACTIVE and user.in_tenant(tenant)


# ------------------------------------------------------------------------ list / create


@router.get("/scenarios", response_model=ScenarioList, summary="The scenarios the caller may view")
def list_scenarios(
    g: GateDep,
    query: ListQueryDep,
    owner: str | None = None,
    status: Literal["draft", "in_review", "approved", "archived", "all"] | None = None,
    tag: str | None = None,
    project: str | None = None,
) -> ScenarioList:
    """Tenant-scoped and limited to scenarios the caller may view. Archived scenarios are
    hidden unless ``status`` is ``archived`` or ``all``."""
    _require(g, Action.TOPOLOGY_VIEW)
    entries = _service(g).list(
        _caller(g),
        owner=owner,
        status=ScenarioStatus(status) if status not in (None, "all") else None,
        tag=tag,
        project=project,
        include_archived=status == "all",
    )
    page = paginate([_summary(e) for e in entries], query, _LIST)
    return ScenarioList(items=list(page.items), **page.meta())


@router.post(
    "/scenarios",
    status_code=201,
    response_model=ScenarioView,
    summary="Create a scenario: blank, from a topology document, a template or a library entry",
)
def create_scenario(
    body: CreateScenarioRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    _require(g, Action.TOPOLOGY_EDIT)
    sources = [
        name
        for name, value in (
            ("topology", body.topology),
            ("template_id", body.template_id),
            ("library_entry_id", body.library_entry_id),
        )
        if value is not None
    ]
    if len(sources) > 1:
        raise DomainValidationError(
            "name at most one of topology, template_id and library_entry_id",
            code="ambiguous_source",
        )
    if (body.layout is not None and body.topology is None) or (
        body.variables is not None and body.template_id is None
    ):
        raise DomainValidationError(
            "layout needs topology, and variables need template_id", code="invalid_source"
        )
    if body.title is None and not (body.template_id or body.library_entry_id):
        raise DomainValidationError("a title is required", code="title_required")

    def work() -> ScenarioView:
        svc, caller = _service(g), _caller(g)
        sharing = body.sharing.model() if body.sharing else None
        common: dict[str, Any] = {
            "tags": _tags(body.tags),
            "project": body.project,
            "sharing": sharing,
        }
        if body.template_id is not None:
            created = svc.create_from_template(
                caller,
                template_id=body.template_id,
                variables=body.variables,
                title=body.title,
                summary=body.summary,
                **common,
            )
        elif body.library_entry_id is not None:
            created = svc.create_from_library(
                caller,
                principal=g.principal,
                entry_id=body.library_entry_id,
                title=body.title,
                project=body.project,
                sharing=sharing,
            )
        elif body.topology is not None:
            assert body.title is not None
            created = svc.create_from_document(
                caller,
                title=body.title,
                document=body.topology,
                layout=body.layout,
                summary=body.summary,
                **common,
            )
        else:
            assert body.title is not None
            created = svc.create_blank(caller, title=body.title, summary=body.summary, **common)
        return _view(g, created)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


@router.post(
    "/scenarios/import",
    status_code=201,
    response_model=ScenarioView,
    summary="Create a scenario from an exported package (topology, layout, metadata)",
)
def import_scenario(
    body: ImportScenarioRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    _require(g, Action.TOPOLOGY_EDIT)

    def work() -> ScenarioView:
        created = _service(g).import_package(
            _caller(g),
            body.package,
            title=body.title,
            project=body.project,
            sharing=body.sharing.model() if body.sharing else None,
        )
        return _view(g, created)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


# -------------------------------------------------------------------------------- reads


@router.get("/scenarios/{scenario_id}", response_model=ScenarioView, summary="One scenario")
def get_scenario(scenario_id: str, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_VIEW, sid)
    return _detail_view(_service(g).get(_caller(g), sid))


@router.get(
    "/scenarios/{scenario_id}/diagnostics",
    response_model=m.DiagnosticsView,
    summary="Validate the working content again against today's approvals and definitions",
)
def scenario_diagnostics(scenario_id: str, g: GateDep) -> m.DiagnosticsView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_VIEW, sid)
    report, _revision = _service(g).validate(_caller(g), sid)
    return diagnostics_view(report)


@router.get(
    "/scenarios/{scenario_id}/revisions",
    response_model=m.RevisionList,
    summary="The scenario's revisions, oldest first",
)
def scenario_revisions(scenario_id: str, g: GateDep, query: ListQueryDep) -> m.RevisionList:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_VIEW, sid)
    views = [revision_view(r) for r in _service(g).revisions(_caller(g), sid)]
    page = paginate(views, query, _REVISIONS)
    return m.RevisionList(items=list(page.items), **page.meta())


@router.get(
    "/scenarios/{scenario_id}/diff",
    response_model=m.DiffView,
    summary="Graph diff between two revisions (default: latest approved to working content)",
)
def scenario_diff(
    scenario_id: str,
    g: GateDep,
    old: Annotated[str | None, Query(description="The older revision ID.")] = None,
    new: Annotated[str | None, Query(description="The newer revision ID.")] = None,
) -> m.DiffView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_VIEW, sid)
    old_rev, new_rev, diff = _service(g).diff(_caller(g), sid, old=old, new=new)
    return m.DiffView(
        old_revision_id=old_rev.id,
        new_revision_id=new_rev.id,
        is_empty=diff.is_empty,
        summary=diff.summary(),
        changes=[c.to_data() for c in diff.changes],
    )


@router.get(
    "/scenarios/{scenario_id}/export",
    response_model=ExportView,
    summary="Export the scenario as one package: topology YAML, layout and metadata",
)
def export_scenario(
    scenario_id: str,
    g: GateDep,
    revision_id: Annotated[str | None, Query(description="Default: the working content.")] = None,
) -> ExportView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_VIEW, sid)
    svc, caller = _service(g), _caller(g)
    rid = entity_id("revision", revision_id, IdPrefix.REVISION) if revision_id else None
    text = svc.export_package(caller, sid, revision_id=rid)
    from cyberrange.scenarios import read_package

    return ExportView(
        filename=f"scenario-{sid}.yaml",
        content_hash=read_package(text).metadata.topology_hash,
        package=text,
    )


# ------------------------------------------------------------------------------ changes


@router.patch(
    "/scenarios/{scenario_id}",
    response_model=ScenarioView,
    summary="Rename, retag or re-describe (never changes the topology hash)",
)
def update_scenario(scenario_id: str, body: UpdateScenarioRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    changed = _service(g).update_details(
        _caller(g),
        sid,
        title=body.title,
        summary=body.summary,
        tags=None if body.tags is None else _tags(body.tags),
        expected_version=body.expected_version,
    )
    return _view(g, changed)


@router.put(
    "/scenarios/{scenario_id}/draft",
    response_model=ScenarioView,
    summary="Save the working draft (409 version_conflict names the current version)",
)
def save_draft(scenario_id: str, body: SaveDraftRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    saved = _service(g).save_draft(
        _caller(g),
        sid,
        body.topology,
        expected_version=body.expected_version,
        layout=body.layout,
        comment=body.comment,
    )
    return _view(g, saved)


@router.put(
    "/scenarios/{scenario_id}/layout",
    response_model=ScenarioView,
    summary="Save positions, sticky notes and viewport (never changes a topology hash)",
)
def save_layout(scenario_id: str, body: SaveLayoutRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    saved = _service(g).save_layout(
        _caller(g), sid, body.layout, expected_layout_version=body.expected_layout_version
    )
    return _view(g, saved)


@router.post(
    "/scenarios/{scenario_id}/submit",
    response_model=ScenarioView,
    summary="Submit the draft for review (422 with diagnostics if it has errors)",
)
def submit_scenario(scenario_id: str, body: m.DecisionRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_SUBMIT, sid)
    return _view(g, _service(g).submit(_caller(g), sid, comment=body.comment))


@router.post(
    "/scenarios/{scenario_id}/withdraw",
    response_model=ScenarioView,
    summary="Take a submitted draft back to editing",
)
def withdraw_scenario(scenario_id: str, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    return _view(g, _service(g).withdraw(_caller(g), sid))


@router.post(
    "/scenarios/{scenario_id}/approve",
    response_model=ScenarioView,
    summary="Approve the submitted draft: freeze it as the next revision (needs topology.approve)",
)
def approve_scenario(
    scenario_id: str,
    body: m.DecisionRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_APPROVE, sid)

    def work() -> ScenarioView:
        return _view(g, _service(g).approve(_caller(g), sid, comment=body.comment))

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post(
    "/scenarios/{scenario_id}/reject",
    response_model=ScenarioView,
    summary="Refuse the submitted draft (recorded; the scenario returns to draft)",
)
def reject_scenario(
    scenario_id: str,
    body: m.DecisionRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_APPROVE, sid)

    def work() -> ScenarioView:
        return _view(g, _service(g).reject(_caller(g), sid, comment=body.comment))

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post(
    "/scenarios/{scenario_id}/duplicate",
    status_code=201,
    response_model=ScenarioView,
    summary="An independent private copy: new identity, same topology hash, origin recorded",
)
def duplicate_scenario(
    scenario_id: str,
    body: DuplicateRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)

    def work() -> ScenarioView:
        copy = _service(g).duplicate(_caller(g), sid, title=body.title, project=body.project)
        return _view(g, copy)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


@router.post(
    "/scenarios/{scenario_id}/transfer",
    response_model=ScenarioView,
    summary="Transfer ownership to another active member of the tenant (owner or administrator)",
)
def transfer_scenario(scenario_id: str, body: TransferRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    moved = _service(g).transfer_owner(
        _caller(g),
        sid,
        body.new_owner,
        members=_IdentityMembers(g.s.identity, g.principal.id),
    )
    return _view(g, moved)


@router.put(
    "/scenarios/{scenario_id}/sharing",
    response_model=ScenarioView,
    summary="Set the audience and its right (owner or administrator)",
)
def share_scenario(scenario_id: str, body: SharingRequest, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    members = _IdentityMembers(g.s.identity, g.principal.id)
    return _view(g, _service(g).set_sharing(_caller(g), sid, body.model(), members=members))


@router.post(
    "/scenarios/{scenario_id}/archive",
    response_model=ScenarioView,
    summary="Hide from default lists; revisions and the audit trail are kept",
)
def archive_scenario(scenario_id: str, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    return _view(g, _service(g).archive(_caller(g), sid))


@router.post(
    "/scenarios/{scenario_id}/restore",
    response_model=ScenarioView,
    summary="Bring an archived scenario back",
)
def restore_scenario(scenario_id: str, g: GateDep) -> ScenarioView:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    return _view(g, _service(g).restore(_caller(g), sid))


@router.delete(
    "/scenarios/{scenario_id}",
    status_code=204,
    summary="Delete (owner or administrator); 409 while an instance is not archived",
)
def delete_scenario(scenario_id: str, g: GateDep) -> Response:
    sid = _sid(scenario_id)
    _require(g, Action.TOPOLOGY_EDIT, sid)
    _service(g).delete(_caller(g), sid)
    return Response(status_code=204)
