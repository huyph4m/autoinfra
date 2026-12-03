"""Catalog and template routes (plan §4.1, §7; amendment A2: the designer's palette/gallery)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, not_found
from cyberrange.api.pagination import ListQueryDep, ListSpec, dict_sorts, paginate
from cyberrange.api.views import diagnostics_view
from cyberrange.catalog import ComponentNotFoundError, TemplateNotFoundError
from cyberrange.policy import Action

router = APIRouter(prefix="/catalog", tags=["catalog"])

_COMPONENTS = ListSpec[dict[str, Any]](
    sorts=dict_sorts("id", "display_name", "category", "node_type"),
    default_sort=None,  # the palette's own order is what the designer shows
    search=lambda d: (d.get("id"), d.get("display_name"), d.get("category"), d.get("description")),
)
_TEMPLATES = ListSpec[dict[str, Any]](
    sorts=dict_sorts("id", "display_name", "category"),
    default_sort="id",
    search=lambda d: (d.get("id"), d.get("display_name"), d.get("category"), d.get("description")),
)


@router.get(
    "/components",
    response_model=m.ItemList,
    summary="Approved component palette (designer node creator)",
)
def list_components(g: GateDep, query: ListQueryDep) -> m.ItemList:
    g.require(Action.CATALOG_VIEW, resource_type="catalog")
    page = paginate(list(g.s.components.palette()), query, _COMPONENTS)
    return m.ItemList(items=list(page.items), **page.meta())


@router.get("/components/{component_id}", response_model=dict[str, Any])
def get_component(component_id: str, g: GateDep) -> dict[str, Any]:
    g.require(Action.CATALOG_VIEW, resource_type="catalog", resource_id=component_id)
    try:
        return g.s.components.component(component_id).palette_entry()
    except ComponentNotFoundError:
        raise not_found("component", component_id) from None


@router.get(
    "/templates",
    response_model=m.ItemList,
    summary="Topology template gallery (designer templates page)",
)
def list_templates(g: GateDep, query: ListQueryDep) -> m.ItemList:
    g.require(Action.CATALOG_VIEW, resource_type="catalog")
    page = paginate(list(g.s.templates.gallery()), query, _TEMPLATES)
    return m.ItemList(items=list(page.items), **page.meta())


@router.get("/templates/{template_id}", response_model=dict[str, Any])
def get_template(template_id: str, g: GateDep) -> dict[str, Any]:
    g.require(Action.CATALOG_VIEW, resource_type="catalog", resource_id=template_id)
    try:
        return g.s.templates.template(template_id).gallery_entry()
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None


@router.post(
    "/templates/{template_id}/instantiate",
    response_model=m.InstantiateView,
    summary="Expand a template into a topology for the caller's tenant (nothing is stored)",
)
def instantiate_template(
    template_id: str, body: m.InstantiateRequest, g: GateDep
) -> m.InstantiateView:
    g.require(Action.TOPOLOGY_EDIT, resource_type="template", resource_id=template_id)
    try:
        topology, report = g.s.templates.instantiate_validated(
            template_id, body.variables, tenant=g.principal.tenant, name=body.name
        )
    except TemplateNotFoundError:
        raise not_found("template", template_id) from None
    return m.InstantiateView(topology=topology.to_data(), validation=diagnostics_view(report))
