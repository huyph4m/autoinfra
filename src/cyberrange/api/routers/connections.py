"""Saved connections to external systems (task T46; decisions D11, D13; invariants 13, 16).

``/connection-types`` describes the kinds of connection (and the non-secret settings each
needs). ``/connections`` stores them: an endpoint and non-secret settings validated by the
type's schema, the credential only as a ``secret://`` reference the operator provisions in the
secret store (no route accepts, returns or echoes a secret value). Rights are two:

* ``connection.manage`` (tenant administrators, platform administrators) creates, changes,
  enables, disables, tests, rotates and deletes connections of the caller's tenant (platform
  connections: platform administrators).
* ``connection.use`` (the roles that launch ranges) selects a connection for a launch and
  reads **only its id, name and type**; every other field of the view is ``null`` for them.

A tenant sees its own connections and the platform connections shared with it; anything else
is the same 404 as a missing one. Test-connection goes through the adapter contract's health
probe (the in-memory mock for the ``simulated`` type; no real system is reached by default)
under a deadline, and answers a status, a latency and a stable reason code.

The service is ``app.state.connection_service`` when a deployment or test sets one; otherwise
it is composed on first use from the application's clock, IDs and audit trail (sqlite under the
data directory when the API uses sqlite storage).
"""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, IdempotencyKeyDep, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.connections import (
    Connection,
    ConnectionScope,
    ConnectionService,
    ConnectionStatus,
    ConnectionUsage,
    build_connection_service,
)
from cyberrange.domain import HealthStatus

router = APIRouter(tags=["connections"])

_BUILD_LOCK = threading.Lock()


def get_connection_service(request: Request) -> ConnectionService:
    state = request.app.state
    existing = getattr(state, "connection_service", None)
    if existing is not None:
        assert isinstance(existing, ConnectionService)
        return existing
    with _BUILD_LOCK:
        existing = getattr(state, "connection_service", None)
        if existing is None:
            services = state.services
            settings = services.settings
            data_dir = (
                Path(settings.data_dir)
                if settings.storage == "sqlite" and settings.data_dir is not None
                else None
            )
            existing = build_connection_service(
                clock=services.clock,
                ids=services.ids,
                audit=services.audit,
                data_dir=data_dir,
                environ=getattr(state, "connection_environ", None),
            )
            services._closers.append(existing.store.close)
            state.connection_service = existing
    assert isinstance(existing, ConnectionService)
    return existing


ConnectionsDep = Annotated[ConnectionService, Depends(get_connection_service)]


# ----------------------------------------------------------------------------- schemas


class SettingView(m.View):
    name: str
    kind: str
    required: bool
    default: str | int | bool | None
    description: str
    choices: list[str]
    is_endpoint: bool


class ConnectionTypeView(m.View):
    connection_type: str
    label: str
    description: str
    requires_credential: bool
    supports_tls: bool
    settings: list[SettingView]


class ConnectionTypeList(m.View):
    types: list[ConnectionTypeView]


class ProbeView(m.View):
    status: HealthStatus
    reason: str = Field(
        description="A stable reason code (ok, timeout, tls_verification_failed, ...)."
    )
    latency_ms: int
    observed_at: datetime


class ConnectionView(m.View):
    """What a caller may see of a connection. Holders of ``connection.use`` only (not manage)
    get ``id``, ``name`` and ``connection_type``; every other field is ``null``."""

    id: str
    name: str
    connection_type: str
    scope: str | None = None
    tenant: str | None = None
    shared_with: list[str] | None = None
    description: str | None = None
    endpoint: str | None = None
    settings: dict[str, str | int | bool] | None = None
    credential_ref: str | None = Field(
        default=None, description="The secret:// reference only; never a value."
    )
    secret_version: int | None = None
    tls_verify: bool | None = None
    ca_ref: str | None = None
    status: str | None = None
    owner: str | None = None
    revision: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    last_probe: ProbeView | None = None
    can_manage: bool = False


class ConnectionList(m.ListView):
    items: list[ConnectionView]


class UsageItem(m.View):
    kind: str
    id: str
    name: str
    tenant: str | None


class UsageView(m.View):
    used_by: list[UsageItem]
    count: int


class LaunchReferenceView(m.View):
    connection_id: str
    connection_type: str
    secret_version: int
    name: str


class CreateConnectionRequest(m.StrictRequest):
    name: str = Field(min_length=1, max_length=100)
    connection_type: str = Field(min_length=1, max_length=40)
    scope: ConnectionScope = ConnectionScope.TENANT
    endpoint: str | None = Field(default=None, max_length=260)
    settings: dict[str, Any] = Field(default_factory=dict, max_length=50)
    credential_ref: str | None = Field(
        default=None,
        max_length=260,
        description="A secret:// reference to the credential in the operator-managed store.",
    )
    tls_verify: bool = True
    ca_ref: str | None = Field(default=None, max_length=260)
    description: str = Field(default="", max_length=1000)
    shared_with: list[str] = Field(default_factory=list, max_length=100)


class UpdateConnectionRequest(m.StrictRequest):
    revision: int | None = Field(default=None, ge=1, description="Optimistic concurrency.")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    endpoint: str | None = Field(default=None, max_length=260)
    settings: dict[str, Any] | None = Field(default=None, max_length=50)
    tls_verify: bool | None = None
    ca_ref: str | None = Field(default=None, max_length=260)
    clear_ca_ref: bool = False
    shared_with: list[str] | None = Field(default=None, max_length=100)


class TestConnectionRequest(m.StrictRequest):
    __test__ = False

    timeout_seconds: float | None = Field(default=None, gt=0, le=30)


class RotateRequest(m.StrictRequest):
    revision: int | None = Field(default=None, ge=1)
    credential_ref: str | None = Field(
        default=None,
        max_length=260,
        description="Rotate to this reference instead of the current one (new version).",
    )


class StatusRequest(m.StrictRequest):
    revision: int | None = Field(default=None, ge=1)


# ------------------------------------------------------------------------------ helpers


def _probe_view(connection: Connection) -> ProbeView | None:
    probe = connection.last_probe
    if probe is None:
        return None
    return ProbeView(
        status=probe.status,
        reason=probe.reason,
        latency_ms=probe.latency_ms,
        observed_at=probe.observed_at,
    )


def _view(connection: Connection, may_manage: bool) -> ConnectionView:
    if not may_manage:
        return ConnectionView(
            id=connection.id, name=connection.name, connection_type=connection.connection_type
        )
    return ConnectionView(
        id=connection.id,
        name=connection.name,
        connection_type=connection.connection_type,
        scope=connection.scope.value,
        tenant=connection.tenant,
        shared_with=list(connection.shared_with),
        description=connection.description,
        endpoint=connection.endpoint,
        settings=dict(connection.settings),
        credential_ref=None if connection.credential is None else str(connection.credential),
        secret_version=connection.secret_version,
        tls_verify=connection.tls_verify,
        ca_ref=None if connection.ca_ref is None else str(connection.ca_ref),
        status=connection.status.value,
        owner=connection.owner,
        revision=connection.revision,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
        last_probe=_probe_view(connection),
        can_manage=True,
    )


_CONNECTIONS = ListSpec[ConnectionView](
    sorts={
        **attr_sorts("connection_type", "status", "created_at", "updated_at"),
        "name": lambda c: c.name.lower(),
    },
    default_sort="name",
    search=lambda c: (c.name, c.connection_type),
)


def _usage_item(u: ConnectionUsage) -> UsageItem:
    return UsageItem(kind=u.kind, id=u.id, name=u.name, tenant=u.tenant)


# ----------------------------------------------------------------------------- routes


@router.get(
    "/connection-types",
    response_model=ConnectionTypeList,
    summary="The kinds of connection and the non-secret settings each needs",
)
def list_connection_types(g: GateDep, service: ConnectionsDep) -> ConnectionTypeList:
    service.require_use(g.principal)
    return ConnectionTypeList(
        types=[
            ConnectionTypeView(
                connection_type=t.connection_type,
                label=t.label,
                description=t.description,
                requires_credential=t.requires_credential,
                supports_tls=t.supports_tls,
                settings=[
                    SettingView(
                        name=s.name,
                        kind=s.kind.value,
                        required=s.required,
                        default=s.default,
                        description=s.description,
                        choices=list(s.choices),
                        is_endpoint=s.is_endpoint,
                    )
                    for s in t.settings
                ],
            )
            for t in service.types.all()
        ]
    )


@router.get(
    "/connections",
    response_model=ConnectionList,
    summary="Connections the caller's tenant may see (name and type only without manage rights)",
)
def list_connections(
    g: GateDep,
    service: ConnectionsDep,
    query: ListQueryDep,
    connection_type: Annotated[str | None, Query(max_length=40)] = None,
    status: ConnectionStatus | None = None,
    scope: ConnectionScope | None = None,
) -> ConnectionList:
    rows = service.list_for(g.principal)
    views = [
        _view(c, manage)
        for c, manage in rows
        if (connection_type is None or c.connection_type == connection_type)
        and (status is None or c.status is status)
        and (scope is None or c.scope is scope)
    ]
    page = paginate(views, query, _CONNECTIONS)
    return ConnectionList(items=list(page.items), **page.meta())


@router.post(
    "/connections",
    response_model=ConnectionView,
    status_code=201,
    summary="Save a connection (credential as a secret:// reference)",
)
def create_connection(
    body: CreateConnectionRequest,
    request: Request,
    g: GateDep,
    service: ConnectionsDep,
    key: IdempotencyKeyDep,
) -> Any:
    def work() -> ConnectionView:
        created = service.create(
            g.principal,
            name=body.name,
            connection_type=body.connection_type,
            scope=body.scope,
            endpoint=body.endpoint,
            settings=body.settings,
            credential=body.credential_ref,
            tls_verify=body.tls_verify,
            ca_ref=body.ca_ref,
            description=body.description,
            shared_with=body.shared_with,
        )
        return _view(created, True)

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/connections/{b['id']}",
    )


@router.get("/connections/{connection_id}", response_model=ConnectionView, summary="One connection")
def get_connection(connection_id: str, g: GateDep, service: ConnectionsDep) -> ConnectionView:
    connection, may_manage = service.get(g.principal, connection_id)
    return _view(connection, may_manage)


@router.patch(
    "/connections/{connection_id}",
    response_model=ConnectionView,
    summary="Change a connection (never its credential: rotate it)",
)
def update_connection(
    connection_id: str, body: UpdateConnectionRequest, g: GateDep, service: ConnectionsDep
) -> ConnectionView:
    updated = service.update(
        g.principal,
        connection_id,
        expected_revision=body.revision,
        name=body.name,
        description=body.description,
        endpoint=body.endpoint,
        settings=body.settings,
        tls_verify=body.tls_verify,
        ca_ref=body.ca_ref,
        clear_ca_ref=body.clear_ca_ref,
        shared_with=body.shared_with,
    )
    return _view(updated, True)


@router.post(
    "/connections/{connection_id}/disable",
    response_model=ConnectionView,
    summary="Disable: new launches fail closed, existing instances can still be torn down",
)
def disable_connection(
    connection_id: str, g: GateDep, service: ConnectionsDep, body: StatusRequest | None = None
) -> ConnectionView:
    revision = None if body is None else body.revision
    return _view(
        service.set_status(
            g.principal, connection_id, ConnectionStatus.DISABLED, expected_revision=revision
        ),
        True,
    )


@router.post(
    "/connections/{connection_id}/enable", response_model=ConnectionView, summary="Enable again"
)
def enable_connection(
    connection_id: str, g: GateDep, service: ConnectionsDep, body: StatusRequest | None = None
) -> ConnectionView:
    revision = None if body is None else body.revision
    return _view(
        service.set_status(
            g.principal, connection_id, ConnectionStatus.ENABLED, expected_revision=revision
        ),
        True,
    )


@router.post(
    "/connections/{connection_id}/test",
    response_model=ProbeView,
    summary="Probe the connection through its adapter (status, latency, stable reason)",
)
def test_connection(
    connection_id: str,
    g: GateDep,
    service: ConnectionsDep,
    body: TestConnectionRequest | None = None,
) -> ProbeView:
    result = service.test(
        g.principal,
        connection_id,
        timeout_seconds=None if body is None else body.timeout_seconds,
    )
    return ProbeView(
        status=result.status,
        reason=result.reason,
        latency_ms=result.latency_ms,
        observed_at=result.observed_at,
    )


@router.post(
    "/connections/{connection_id}/rotate",
    response_model=ConnectionView,
    summary="Move to the next secret version (the new version must already be provisioned)",
)
def rotate_connection(
    connection_id: str, g: GateDep, service: ConnectionsDep, body: RotateRequest | None = None
) -> ConnectionView:
    rotated = service.rotate(
        g.principal,
        connection_id,
        new_ref=None if body is None else body.credential_ref,
        expected_revision=None if body is None else body.revision,
    )
    return _view(rotated, True)


@router.post(
    "/connections/{connection_id}/select",
    response_model=LaunchReferenceView,
    summary="Select the connection for a launch (use rights; fails if disabled)",
)
def select_connection(
    connection_id: str, g: GateDep, service: ConnectionsDep
) -> LaunchReferenceView:
    connection = service.select_for_launch(g.principal, connection_id)
    ref = connection.reference()
    return LaunchReferenceView(
        connection_id=ref.connection_id,
        connection_type=ref.connection_type,
        secret_version=ref.secret_version,
        name=connection.name,
    )


@router.get(
    "/connections/{connection_id}/usage",
    response_model=UsageView,
    summary="What refers to the connection (scenarios, instances, definitions)",
)
def connection_usage(connection_id: str, g: GateDep, service: ConnectionsDep) -> UsageView:
    used = service.usage_of(g.principal, connection_id)
    return UsageView(used_by=[_usage_item(u) for u in used], count=len(used))


@router.delete(
    "/connections/{connection_id}",
    status_code=204,
    summary="Delete (refused with the list of users while the connection is referenced)",
)
def delete_connection(connection_id: str, g: GateDep, service: ConnectionsDep) -> Response:
    service.delete(g.principal, connection_id)
    return Response(status_code=204)
