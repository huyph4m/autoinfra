"""Scenario template routes (task T51): the gallery of starter scenarios and the shipped
templates, a preview, and creating a scenario from one.

``/templates`` - list (search, category filter, sort, pagination), read one with its variable
schema, preview an instantiation (nothing is stored; the topology, its hash and the T04
diagnostics), and create a scenario from a template. Creating goes through the scenario
service (T47), so the result is a draft scenario owned by the caller with the template recorded
as its origin and the template version carried in the topology's recorded variables.

Authorisation: ``catalog.view`` reads the gallery; ``topology.edit`` previews and creates.
Templates are platform content, the same for every tenant; what a template creates is always
for the caller's own tenant (never another's). Variables are validated against the template's
declared, bounded schema; an undeclared, mistyped or out-of-range one is refused without
echoing the value.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, IdempotencyKeyDep, not_found, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, dict_sorts, paginate
from cyberrange.api.routers.scenarios import ScenarioView, SharingRequest, _detail_view
from cyberrange.api.views import diagnostics_view
from cyberrange.catalog import TemplateNotFoundError
from cyberrange.domain import AuditOutcome, PlatformRole, PolicyDeniedError
from cyberrange.policy import Action
from cyberrange.scenarios import Caller

router = APIRouter(tags=["templates"])

_LIST = ListSpec[dict[str, Any]](
    sorts=dict_sorts("id", "display_name", "category", "version", "status"),
    default_sort="display_name",
    search=lambda d: (
        d.get("id"),
        d.get("display_name"),
        d.get("category"),
        d.get("description"),
        " ".join(d.get("definitions", ())),
    ),
)


class TemplateList(m.ListView):
    items: list[dict[str, Any]]


class PreviewRequest(m.StrictRequest):
    variables: dict[str, Any] = Field(default_factory=dict)
    name: str | None = Field(default=None, max_length=200)


class PreviewView(m.View):
    template_id: str
    template_version: int
    topology_hash: str
    node_count: int
    link_count: int
    topology: dict[str, Any]
    validation: m.DiagnosticsView


class TemplateScenarioRequest(m.StrictRequest):
    variables: dict[str, Any] = Field(default_factory=dict)
    title: str | None = Field(default=None, max_length=200)
    summary: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    project: str | None = Field(default=None, max_length=63)
    sharing: SharingRequest | None = None


class TemplateScenarioView(ScenarioView):
    template_id: str
    template_version: int = Field(description="The template version the scenario was made from.")


class DeprecateTemplateRequest(m.StrictRequest):
    reason: str = Field(default="", max_length=500)


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/scenarios/{body['id']}"


@router.get("/templates", response_model=TemplateList, summary="The template gallery")
def list_templates(
    g: GateDep,
    query: ListQueryDep,
    category: Annotated[str | None, Query(max_length=64)] = None,
    include_deprecated: Annotated[bool, Query()] = False,
) -> TemplateList:
    g.require(Action.CATALOG_VIEW, resource_type="template")
    entries = [
        e
        for e in g.s.templates.gallery(include_deprecated=include_deprecated)
        if category in (None, e["category"])
    ]
    page = paginate(entries, query, _LIST)
    return TemplateList(items=list(page.items), **page.meta())


@router.get(
    "/templates/{template_id}",
    response_model=dict[str, Any],
    summary="One template with its variable schema",
)
def get_template(template_id: str, g: GateDep) -> dict[str, Any]:
    g.require(Action.CATALOG_VIEW, resource_type="template", resource_id=template_id)
    try:
        return g.s.templates.entry(template_id)
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None


@router.post(
    "/templates/{template_id}/deprecate",
    response_model=dict[str, Any],
    summary="Retire a platform template (platform administrators only, audited)",
)
def deprecate_template(
    template_id: str,
    g: GateDep,
    body: DeprecateTemplateRequest | None = None,
) -> dict[str, Any]:
    if PlatformRole.PLATFORM_ADMIN.value not in g.principal.roles or not g.s.definitions.can_manage(
        g.principal
    ):
        g.event(
            "template.deprecate",
            "template",
            template_id[:200] or "-",
            AuditOutcome.DENIED,
            details={"role": PlatformRole.PLATFORM_ADMIN.value},
        )
        raise PolicyDeniedError(
            "platform templates may only be deprecated by a platform administrator",
            code="policy_denied",
            details={
                "permission": "definition.manage",
                "rule_ids": ["role.platform_admin"],
            },
        )
    reason = "" if body is None else body.reason
    try:
        entry = g.s.templates.deprecate(
            template_id, actor=g.principal.id, at=g.s.clock.now(), reason=reason
        )
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None
    g.event(
        "template.deprecate",
        "template",
        template_id,
        AuditOutcome.SUCCESS,
        details={"reason": entry["deprecation_reason"]} if entry["deprecation_reason"] else {},
    )
    return entry


@router.post(
    "/templates/{template_id}/preview",
    response_model=PreviewView,
    summary="Expand a template for the caller's tenant and validate it (nothing is stored)",
)
def preview_template(template_id: str, body: PreviewRequest, g: GateDep) -> PreviewView:
    g.require(Action.TOPOLOGY_EDIT, resource_type="template", resource_id=template_id)
    try:
        template = g.s.templates.template(template_id)
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None
    topology, report = g.s.templates.instantiate_validated(
        template_id, body.variables, tenant=g.principal.tenant, name=body.name
    )
    return PreviewView(
        template_id=template.id,
        template_version=template.version,
        topology_hash=topology.compute_hash(),
        node_count=len(topology.nodes),
        link_count=len(topology.links),
        topology=topology.to_data(),
        validation=diagnostics_view(report),
    )


@router.post(
    "/templates/{template_id}/scenarios",
    status_code=201,
    response_model=TemplateScenarioView,
    summary="Create a draft scenario from a template (origin: the template)",
)
def create_scenario_from_template(
    template_id: str,
    body: TemplateScenarioRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    g.require(Action.TOPOLOGY_EDIT, resource_type="template", resource_id=template_id)
    try:
        template = g.s.templates.template(template_id)
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None

    def work() -> TemplateScenarioView:
        caller = Caller.of(g.principal)
        created = g.s.scenarios.create_from_template(
            caller,
            template_id=template_id,
            variables=body.variables,
            title=body.title,
            summary=body.summary,
            tags=tuple(body.tags),
            project=body.project,
            sharing=body.sharing.model() if body.sharing else None,
        )
        view = _detail_view(g.s.scenarios.get(caller, created.id))
        recorded = view.topology.get("variables", {}).get("template_version", template.version)
        return TemplateScenarioView(
            **view.model_dump(), template_id=template.id, template_version=recorded
        )

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)
