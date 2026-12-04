"""Topology routes: create, validate, diagnostics, submit, approve, revisions, diff.

A *topology* is a lineage of immutable-once-approved *revisions* (T04). ``POST /topologies``
starts a lineage with a draft revision; ``POST /topologies/{id}/revisions`` adds a draft to an
existing one; a draft can be replaced until it is approved, and approval re-validates, so an
invalid revision is never approved (422 ``revision_has_errors`` with the diagnostics).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    entity_id,
    not_found,
    run_idempotent,
)
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, dict_sorts, paginate
from cyberrange.api.views import diagnostics_view, revision_view
from cyberrange.domain import (
    DomainValidationError,
    IdPrefix,
    PolicyDeniedError,
    Topology,
)
from cyberrange.policy import Action
from cyberrange.scenarios import Caller, Right

router = APIRouter(tags=["topologies"])


def _scoped_document(g: Any, document: dict[str, Any]) -> dict[str, Any]:
    """The document with the caller's tenant; a different tenant is refused, never rewritten."""
    doc = dict(document)
    tenant = doc.get("tenant")
    if tenant is not None and tenant != g.principal.tenant:
        raise PolicyDeniedError(
            "a topology can only be written for the caller's own tenant", code="tenant_mismatch"
        )
    doc["tenant"] = g.principal.tenant
    return doc


def _parse(g: Any, document: dict[str, Any]) -> Topology:
    doc = _scoped_document(g, document)
    try:
        return Topology.parse(doc)
    except DomainValidationError as exc:
        report = g.s.revisions.validate_data(doc)
        raise DomainValidationError(
            "the topology document is invalid",
            code="topology_invalid",
            details={
                "diagnostics": [d.to_data() for d in report.diagnostics],
                "errors": exc.details.get("errors", []),
            },
        ) from exc


def _scenario_check(g: Gate, kind: str, resource_id: str, topology_id: str, need: Right) -> None:
    """A lineage a scenario owns follows the scenario's rights (invariant 16): a caller who
    may not view it gets the same 404 as for a missing object; one who may view but lacks
    ``need`` is refused. A lineage no scenario owns keeps the legacy behaviour; the lineage of
    a deleted scenario is visible to administrators only."""
    access = g.s.scenarios.topology_access(Caller.of(g.principal), [topology_id])[topology_id]
    if access is True:
        return
    if access is None:
        raise not_found(kind, resource_id)
    assert isinstance(access, Right)
    if not access.covers(need):
        raise PolicyDeniedError(
            "the caller's right on this scenario does not allow that",
            code="scenario_right_required",
            details={"required": need.value, "right": access.value},
        )


def _revision(g: Gate, raw: str, need: Right) -> Any:
    found = lookups.revision(g, raw)
    _scenario_check(g, "revision", found.id, found.topology_id, need)
    return found


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/revisions/{body['id']}"


@router.post(
    "/topologies/validate",
    response_model=m.DiagnosticsView,
    tags=["topologies"],
    summary="Validate a topology document without storing it",
)
def validate_topology(body: m.TopologyValidateRequest, g: GateDep) -> m.DiagnosticsView:
    g.require(Action.TOPOLOGY_EDIT, resource_type="topology")
    report = g.s.revisions.validate_data(_scoped_document(g, body.topology))
    return diagnostics_view(report)


@router.post(
    "/topologies",
    status_code=201,
    response_model=m.RevisionView,
    summary="Create a topology: its first draft revision",
)
def create_topology(
    body: m.TopologyDocumentRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    g.require(Action.TOPOLOGY_SUBMIT, resource_type="topology")

    def work() -> m.RevisionView:
        topology = _parse(g, body.topology)
        draft = g.s.revisions.submit(topology, actor=g.principal.id, comment=body.comment)
        return revision_view(draft, detail=True)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


_TOPOLOGIES = ListSpec[dict[str, Any]](
    sorts=dict_sorts("topology_id", "name", "revisions", "latest_status", "updated_at"),
    default_sort="topology_id",
    search=lambda d: (d.get("topology_id"), d.get("name")),
)
_REVISIONS = ListSpec[m.RevisionView](
    sorts=attr_sorts("submitted_at", "updated_at", "number", "status"),
    default_sort="submitted_at",
    search=lambda v: (v.id, v.comment, v.submitted_by),
)


@router.get("/topologies", response_model=m.ItemList, summary="The caller tenant's topologies")
def list_topologies(g: GateDep, query: ListQueryDep, status: str | None = None) -> m.ItemList:
    g.require(Action.TOPOLOGY_VIEW, resource_type="topology")
    lineages: dict[str, list[Any]] = {}
    for revision in g.s.revisions.list(tenant=g.principal.tenant):
        lineages.setdefault(revision.topology_id, []).append(revision)
    items = []
    for topology_id, revisions in sorted(lineages.items()):
        latest = max(revisions, key=lambda r: (r.submitted_at, r.id))
        approved = [r.number for r in revisions if r.number is not None]
        items.append(
            {
                "topology_id": topology_id,
                "name": latest.topology.name,
                "revisions": len(revisions),
                "latest_revision_id": latest.id,
                "latest_status": latest.status.value,
                "latest_approved_number": max(approved) if approved else None,
                "updated_at": latest.updated_at.isoformat(),
            }
        )
    access = g.s.scenarios.topology_access(
        Caller.of(g.principal), [i["topology_id"] for i in items]
    )
    items = [i for i in items if access[i["topology_id"]] is not None]
    if status is not None:
        items = [i for i in items if i["latest_status"] == status]
    page = paginate(items, query, _TOPOLOGIES)
    return m.ItemList(items=list(page.items), **page.meta())


def _lineage(g: Gate, raw: str, need: Right) -> tuple[str, list[Any]]:
    topology_id = entity_id("topology", raw, IdPrefix.TOPOLOGY)
    revisions = list(g.s.revisions.list(topology_id=topology_id))
    if not revisions:
        raise not_found("topology", topology_id)
    g.visible(revisions[0].tenant, "topology", topology_id)
    _scenario_check(g, "topology", topology_id, topology_id, need)
    return topology_id, revisions


@router.get(
    "/topologies/{topology_id}/revisions",
    response_model=m.RevisionList,
    summary="Revisions of a topology, oldest first",
)
def list_revisions(
    topology_id: str, g: GateDep, query: ListQueryDep, status: str | None = None
) -> m.RevisionList:
    tid, revisions = _lineage(g, topology_id, Right.VIEW)
    g.require(Action.TOPOLOGY_VIEW, resource_type="topology", resource_id=tid)
    views = [revision_view(r) for r in revisions]
    if status is not None:
        views = [v for v in views if v.status == status]
    page = paginate(views, query, _REVISIONS)
    return m.RevisionList(items=list(page.items), **page.meta())


@router.post(
    "/topologies/{topology_id}/revisions",
    status_code=201,
    response_model=m.RevisionView,
    summary="Submit a new draft revision of an existing topology",
)
def submit_revision(
    topology_id: str,
    body: m.RevisionCreateRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    tid, _ = _lineage(g, topology_id, Right.EDIT)
    parent_id = None
    if body.parent_revision_id is not None:
        parent_id = _revision(g, body.parent_revision_id, Right.VIEW).id
    g.require(Action.TOPOLOGY_SUBMIT, resource_type="topology", resource_id=tid)

    def work() -> m.RevisionView:
        topology = _parse(g, body.topology)
        draft = g.s.revisions.submit(
            topology,
            actor=g.principal.id,
            topology_id=tid,
            parent_revision_id=parent_id,
            comment=body.comment,
        )
        return revision_view(draft, detail=True)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


@router.get("/revisions/{revision_id}", response_model=m.RevisionView)
def get_revision(revision_id: str, g: GateDep) -> m.RevisionView:
    found = _revision(g, revision_id, Right.VIEW)
    g.require(Action.TOPOLOGY_VIEW, resource_type="revision", resource_id=found.id)
    return revision_view(found, detail=True)


@router.put(
    "/revisions/{revision_id}",
    response_model=m.RevisionView,
    summary="Replace the content of a draft revision (approved revisions are immutable)",
)
def update_draft(revision_id: str, body: m.TopologyDocumentRequest, g: GateDep) -> m.RevisionView:
    found = _revision(g, revision_id, Right.EDIT)
    g.require(Action.TOPOLOGY_EDIT, resource_type="revision", resource_id=found.id)
    topology = _parse(g, body.topology)
    updated = g.s.revisions.update_draft(found.id, topology, actor=g.principal.id)
    return revision_view(updated, detail=True)


@router.get(
    "/revisions/{revision_id}/diagnostics",
    response_model=m.DiagnosticsView,
    summary="Validate a revision again against today's catalog approvals",
)
def revision_diagnostics(revision_id: str, g: GateDep) -> m.DiagnosticsView:
    found = _revision(g, revision_id, Right.VIEW)
    g.require(Action.TOPOLOGY_VIEW, resource_type="revision", resource_id=found.id)
    return diagnostics_view(g.s.revisions.validate(found.topology))


@router.post(
    "/revisions/{revision_id}/approve",
    response_model=m.RevisionView,
    summary="Approve a draft: freeze it with a revision number (422 if it has errors)",
)
def approve_revision(
    revision_id: str,
    body: m.DecisionRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    found = _revision(g, revision_id, Right.VIEW)
    g.require(Action.TOPOLOGY_APPROVE, resource_type="revision", resource_id=found.id)

    def work() -> m.RevisionView:
        approved = g.s.revisions.approve(found.id, actor=g.principal.id, comment=body.comment)
        return revision_view(approved, detail=True)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post("/revisions/{revision_id}/reject", response_model=m.RevisionView)
def reject_revision(
    revision_id: str,
    body: m.DecisionRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    found = _revision(g, revision_id, Right.VIEW)
    g.require(Action.TOPOLOGY_APPROVE, resource_type="revision", resource_id=found.id)

    def work() -> m.RevisionView:
        rejected = g.s.revisions.reject(found.id, actor=g.principal.id, comment=body.comment)
        return revision_view(rejected, detail=True)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.get(
    "/revisions/{revision_id}/diff",
    response_model=m.DiffView,
    summary="Graph diff from another revision (against) to this one",
)
def diff_revisions(
    revision_id: str, g: GateDep, against: str = Query(description="The older revision ID.")
) -> m.DiffView:
    new = _revision(g, revision_id, Right.VIEW)
    old = _revision(g, against, Right.VIEW)
    g.require(Action.TOPOLOGY_VIEW, resource_type="revision", resource_id=new.id)
    diff = g.s.revisions.diff(old.id, new.id)
    return m.DiffView(
        old_revision_id=old.id,
        new_revision_id=new.id,
        is_empty=diff.is_empty,
        summary=diff.summary(),
        changes=[c.to_data() for c in diff.changes],
    )
