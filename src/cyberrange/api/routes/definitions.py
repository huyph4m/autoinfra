"""Node definition routes (task T43; plan §4.1, §4.4; decision D7(a)).

Register, list / palette, get, submit, approve, deprecate, export and import of definition
packages. Every route needs ``catalog.view`` (through the policy engine) or a definition
permission, and is scoped to the caller's tenant plus platform built-ins: another tenant's
definition is a 404 identical to a missing one. Writes also need ``definition.manage`` (approval:
``definition.approve``), which the T41 permission catalog grants to platform_admin,
scenario_author and template_owner (approval: platform_admin and security_approver); the
registry checks them after the tenant-scoped lookup, and the approver is never the author.
``iac/`` content is only ever returned to a caller with ``definition.manage``: the palette
never includes it, ``get`` lists files only for managers and export is manage-only.

The registry is created on first use from the application's services (sqlite under the data
directory when the API uses sqlite storage, else in memory) and seeded with the eight starter
definitions; a deployment or test may set ``app.state.definition_registry`` beforehand.
"""

from __future__ import annotations

import base64
import binascii
import threading
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, entity_id
from cyberrange.api.pagination import ListQueryDep, ListSpec, dict_sorts, paginate
from cyberrange.api.services import Services
from cyberrange.catalog import (
    InMemoryDefinitionStore,
    PackageRejectedError,
    SqliteDefinitionStore,
    install_starters,
    record_view,
)
from cyberrange.catalog.definition_store import DefinitionStore
from cyberrange.catalog.package import ICON_FILE, README_FILE
from cyberrange.catalog.registry import DefinitionRegistry, RolePermissions
from cyberrange.domain import DefinitionStatus, IdPrefix, Visibility
from cyberrange.policy import Action, RoleResolver

router = APIRouter(prefix="/definitions", tags=["definitions"])

_BUILD_LOCK = threading.Lock()


def _custom_roles(services: Services) -> RoleResolver | None:
    """The role source's custom-role resolver (task T48), so a custom role holding
    ``definition.manage`` works here as it does in the policy engine."""
    source = services.role_source
    return source if isinstance(source, RoleResolver) else None


def _build_registry(services: Services, permissions: Any) -> DefinitionRegistry:
    store: DefinitionStore
    settings = services.settings
    if settings.storage == "sqlite" and settings.data_dir is not None:
        root = settings.data_dir
        store = SqliteDefinitionStore(root / "definitions.db", root / "definition-blobs")
        services._closers.append(store.close)
    else:
        store = InMemoryDefinitionStore()
    registry = DefinitionRegistry(
        store=store,
        clock=services.clock,
        ids=services.ids,
        audit=services.audit,
        permissions=permissions or RolePermissions(_custom_roles(services)),
    )
    install_starters(registry)
    return registry


def get_registry(request: Request) -> DefinitionRegistry:
    state = request.app.state
    registry = getattr(state, "definition_registry", None)
    if registry is None:
        with _BUILD_LOCK:
            registry = getattr(state, "definition_registry", None)
            if registry is None:
                registry = _build_registry(
                    state.services, getattr(state, "definition_permissions", None)
                )
                state.definition_registry = registry
    assert isinstance(registry, DefinitionRegistry)
    return registry


RegistryDep = Annotated[DefinitionRegistry, Depends(get_registry)]


class RegisterRequest(BaseModel):
    """A package as JSON: the manifest, text files by path, and an optional base64 icon."""

    model_config = ConfigDict(extra="forbid")

    manifest: dict[str, Any]
    files: dict[str, str] = Field(default_factory=dict, description="Text files by path.")
    icon_base64: str | None = Field(default=None, description="The icon.png content, base64.")
    visibility: Visibility = Visibility.TENANT
    shared_with: list[str] = Field(default_factory=list, max_length=100)


class DeprecateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


def _gate(g: Gate, registry: DefinitionRegistry) -> None:
    """Entry check of every route: the caller holds a definition permission (so a reviewer
    who may approve can open what they review) or may view the catalog. Otherwise the policy
    engine refuses, audited, with its rule IDs."""
    if registry.can_manage(g.principal) or registry.can_approve(g.principal):
        return
    g.require(Action.CATALOG_VIEW, resource_type="definition")


def _record_id(raw: str) -> str:
    return entity_id("definition", raw, IdPrefix.NODE_DEFINITION)


def _files(body: RegisterRequest, registry: DefinitionRegistry) -> dict[str, bytes]:
    files = {path: text.encode("utf-8") for path, text in body.files.items()}
    if body.icon_base64 is not None:
        if len(body.icon_base64) > registry.limits.max_icon_bytes * 2:
            raise PackageRejectedError(
                "the icon exceeds the size limit",
                code="package_file_too_large",
                details={"path": ICON_FILE, "limit": registry.limits.max_icon_bytes},
            )
        try:
            files[ICON_FILE] = base64.b64decode(body.icon_base64, validate=True)
        except (binascii.Error, ValueError):
            raise PackageRejectedError(
                "the icon is not valid base64",
                code="package_content_invalid",
                details={"path": ICON_FILE},
            ) from None
    return files


# ---------------------------------------------------------------------------- reads


_DEFINITIONS = ListSpec[dict[str, Any]](
    sorts=dict_sorts("definition_id", "version", "display_name", "category", "status"),
    default_sort=None,  # the registry's own order
    search=lambda d: (d.get("definition_id"), d.get("display_name"), d.get("category")),
)


@router.get("", response_model=m.ItemList, summary="Definitions visible to the caller")
def list_definitions(
    g: GateDep,
    registry: RegistryDep,
    query: ListQueryDep,
    status: Annotated[DefinitionStatus | None, Query()] = None,
) -> m.ItemList:
    _gate(g, registry)
    items = [record_view(r) for r in registry.list(g.principal, status=status)]
    page = paginate(items, query, _DEFINITIONS)
    return m.ItemList(items=list(page.items), **page.meta())


@router.get(
    "/palette",
    response_model=dict[str, Any],
    summary="Approved definitions by category, searchable (designer node creator)",
)
def palette(
    g: GateDep,
    registry: RegistryDep,
    category: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    _gate(g, registry)
    groups = registry.palette(g.principal, category=category, query=q)
    return {
        "categories": [{"category": name, "items": list(items)} for name, items in groups.items()],
        "count": sum(len(items) for items in groups.values()),
    }


@router.get("/{record_id}", response_model=dict[str, Any], summary="One definition version")
def get_definition(record_id: str, g: GateDep, registry: RegistryDep) -> dict[str, Any]:
    _gate(g, registry)
    return registry.detail(g.principal, _record_id(record_id))


@router.get(
    "/{record_id}/icon",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
    summary="The definition's icon (PNG)",
)
def get_icon(record_id: str, g: GateDep, registry: RegistryDep) -> Response:
    _gate(g, registry)
    data = registry.read_file(g.principal, _record_id(record_id), ICON_FILE)
    return Response(
        data,
        media_type="image/png",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"},
    )


@router.get(
    "/{record_id}/readme",
    response_class=Response,
    responses={200: {"content": {"text/plain": {}}}},
    summary="The definition's readme (served as plain text, never rendered)",
)
def get_readme(record_id: str, g: GateDep, registry: RegistryDep) -> Response:
    _gate(g, registry)
    data = registry.read_file(g.principal, _record_id(record_id), README_FILE)
    return Response(
        data,
        media_type="text/plain; charset=utf-8",
        headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
    )


# --------------------------------------------------------------------------- writes


@router.post("", status_code=201, response_model=dict[str, Any], summary="Register a draft")
def register(
    body: RegisterRequest, g: GateDep, registry: RegistryDep, response: Response
) -> dict[str, Any]:
    _gate(g, registry)
    record = registry.register(
        g.principal,
        body.manifest,
        _files(body, registry),
        visibility=body.visibility,
        shared_with=body.shared_with,
    )
    response.headers["Location"] = f"/api/v1/definitions/{record.id}"
    return registry.detail(g.principal, record.id)


@router.post(
    "/import",
    status_code=201,
    response_model=dict[str, Any],
    summary="Import a package exported as a zip (the request body is the zip)",
)
async def import_package(
    request: Request,
    g: GateDep,
    registry: RegistryDep,
    response: Response,
    visibility: Annotated[Visibility, Query()] = Visibility.TENANT,
) -> dict[str, Any]:
    _gate(g, registry)
    limit = registry.limits.max_archive_bytes
    if not registry.can_manage(g.principal):
        registry.import_archive(g.principal, b"")  # refused and audited, nothing is read
    declared = request.headers.get("content-length", "")
    too_large = PackageRejectedError(
        "the archive exceeds the size limit", code="package_too_large", details={"limit": limit}
    )
    if declared.isdigit() and int(declared) > limit:
        raise too_large
    data = bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data) > limit:
            raise too_large
    record = registry.import_archive(g.principal, bytes(data), visibility=visibility)
    response.headers["Location"] = f"/api/v1/definitions/{record.id}"
    return registry.detail(g.principal, record.id)


@router.post("/{record_id}/submit", response_model=dict[str, Any], summary="Submit for review")
def submit(record_id: str, g: GateDep, registry: RegistryDep) -> dict[str, Any]:
    _gate(g, registry)
    record = registry.submit(g.principal, _record_id(record_id))
    return registry.detail(g.principal, record.id)


@router.post("/{record_id}/approve", response_model=dict[str, Any], summary="Approve a version")
def approve(record_id: str, g: GateDep, registry: RegistryDep) -> dict[str, Any]:
    _gate(g, registry)
    record = registry.approve(g.principal, _record_id(record_id))
    return registry.detail(g.principal, record.id)


@router.post("/{record_id}/deprecate", response_model=dict[str, Any], summary="Deprecate a version")
def deprecate(
    record_id: str, g: GateDep, registry: RegistryDep, body: DeprecateRequest | None = None
) -> dict[str, Any]:
    _gate(g, registry)
    record = registry.deprecate(
        g.principal, _record_id(record_id), reason="" if body is None else body.reason
    )
    return registry.detail(g.principal, record.id)


@router.get(
    "/{record_id}/export",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}}},
    summary="Export the package as a zip (needs definition.manage)",
)
def export(record_id: str, g: GateDep, registry: RegistryDep) -> Response:
    _gate(g, registry)
    rid = _record_id(record_id)
    data = registry.export_archive(g.principal, rid)
    record = registry.get(g.principal, rid)
    name = f"{record.definition_id}-{record.version}"
    return Response(
        data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.zip"',
            "X-Content-Type-Options": "nosniff",
        },
    )
