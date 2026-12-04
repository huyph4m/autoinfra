"""Integration health (task T50; decisions D11, D13; invariants 13, 16).

``/integrations`` lists the health of the integrations the caller's tenant may see: its own
connections, platform connections shared with it, and (platform administrators only) the
platform's own parts. Each carries the damped status, the latest raw outcome, a stable reason
code, latency, last and next check, consecutive failures and a small numeric detail; never an
endpoint, an exception text or a credential. History is trimmed to the retention.

* ``integration.view`` reads. ``integration.manage`` checks now and sets maintenance mode
  (tenant connections of the caller's tenant; everything else platform administrators). Both
  are audited. A foreign or missing integration is the same 404.

Checks run when the scheduler ticks (``Services.integration_health``, driven by the injected
clock) and on demand.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, authorizes
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import HealthStatus
from cyberrange.integrations import (
    HealthSample,
    IntegrationHealthService,
    IntegrationKind,
    IntegrationSummary,
)
from cyberrange.policy.catalog import INTEGRATION_MANAGE, INTEGRATION_VIEW
from cyberrange.rbac import requires_permission

router = APIRouter(tags=["integrations"])


def get_health_service(request: Request) -> IntegrationHealthService:
    """The one service of the application (``Services.integration_health``); a deployment or
    test may set ``app.state.integration_health_service``."""
    state = request.app.state
    service = (
        getattr(state, "integration_health_service", None) or state.services.integration_health
    )
    assert isinstance(service, IntegrationHealthService)
    return service


HealthDep = Annotated[IntegrationHealthService, Depends(get_health_service)]


@authorizes
def view_gate(g: GateDep, service: HealthDep) -> Gate:
    """The caller holds ``integration.view`` (or manage); refused and audited otherwise."""
    service.require_view(g.principal)
    return g


@authorizes
def manage_gate(g: GateDep, service: HealthDep) -> Gate:
    """The caller holds ``integration.manage``; refused and audited otherwise."""
    service.require_manage(g.principal)
    return g


@authorizes
def list_gate(g: GateDep) -> Gate:
    """No refusal: a caller without rights lists nothing (the service filters)."""
    return g


requires_permission(view_gate, INTEGRATION_VIEW)
requires_permission(manage_gate, INTEGRATION_MANAGE)
requires_permission(list_gate, INTEGRATION_VIEW)
ViewDep = Annotated[Gate, Depends(view_gate)]
ManageDep = Annotated[Gate, Depends(manage_gate)]
ListDep = Annotated[Gate, Depends(list_gate)]


class MaintenanceView(m.View):
    enabled: bool
    reason: str | None
    since: datetime | None
    by: str | None = Field(default=None, description="Only shown to callers who may manage.")


class IntegrationView(m.View):
    id: str
    kind: IntegrationKind
    name: str
    connection_type: str | None
    scope: str | None
    status: HealthStatus = Field(description="The damped status.")
    availability: str = Field(description="`maintenance` while in maintenance, else the status.")
    reason: str = Field(description="A stable reason code.")
    observed_status: HealthStatus = Field(description="Raw outcome of the latest check.")
    observed_reason: str
    latency_ms: int
    last_checked_at: datetime | None
    next_check_at: datetime | None
    status_since: datetime | None
    consecutive_failures: int
    detail: dict[str, str | int | bool]
    maintenance: MaintenanceView
    can_manage: bool


class IntegrationList(m.ListView):
    items: list[IntegrationView]


class SampleView(m.View):
    seq: int
    observed_at: datetime
    observed_status: HealthStatus
    status: HealthStatus
    reason: str
    latency_ms: int


class HistoryView(m.View):
    items: list[SampleView]
    count: int


class MaintenanceRequest(m.StrictRequest):
    enabled: bool
    reason: str | None = Field(default=None, max_length=500)


def _view(summary: IntegrationSummary) -> IntegrationView:
    s, h = summary.subject, summary.health
    return IntegrationView(
        id=s.id,
        kind=s.kind,
        name=s.name,
        connection_type=s.connection_type,
        scope=s.scope,
        status=h.status,
        availability=h.availability,
        reason=h.reason,
        observed_status=h.observed_status,
        observed_reason=h.observed_reason,
        latency_ms=h.latency_ms,
        last_checked_at=h.last_checked_at,
        next_check_at=h.next_check_at,
        status_since=h.status_since,
        consecutive_failures=h.consecutive_failures,
        detail=dict(h.detail),
        maintenance=MaintenanceView(
            enabled=h.maintenance,
            reason=h.maintenance_reason,
            since=h.maintenance_since,
            by=h.maintenance_by if summary.may_manage else None,
        ),
        can_manage=summary.may_manage,
    )


def _sample(sample: HealthSample) -> SampleView:
    return SampleView(
        seq=sample.seq,
        observed_at=sample.observed_at,
        observed_status=sample.observed_status,
        status=sample.status,
        reason=sample.reason,
        latency_ms=sample.latency_ms,
    )


_INTEGRATIONS = ListSpec[IntegrationView](
    sorts={
        **attr_sorts("kind", "status", "last_checked_at", "consecutive_failures"),
        "name": lambda i: i.name.lower(),
    },
    default_sort="name",
    search=lambda i: (i.name, i.connection_type or "", i.reason),
)


@router.get(
    "/integrations",
    response_model=IntegrationList,
    summary="Health of the integrations the caller's tenant may see",
)
def list_integrations(
    g: ListDep,
    service: HealthDep,
    query: ListQueryDep,
    kind: IntegrationKind | None = None,
    status: HealthStatus | None = None,
    maintenance: Annotated[bool | None, Query()] = None,
) -> IntegrationList:
    views = [
        _view(row)
        for row in service.list_for(g.principal)
        if (kind is None or row.subject.kind is kind)
        and (status is None or row.health.status is status)
        and (maintenance is None or row.health.maintenance is maintenance)
    ]
    page = paginate(views, query, _INTEGRATIONS)
    return IntegrationList(items=list(page.items), **page.meta())


@router.get(
    "/integrations/{integration_id}", response_model=IntegrationView, summary="One integration"
)
def get_integration(integration_id: str, g: ViewDep, service: HealthDep) -> IntegrationView:
    return _view(service.get(g.principal, integration_id))


@router.get(
    "/integrations/{integration_id}/history",
    response_model=HistoryView,
    summary="Recent checks, newest first (trimmed to the retention)",
)
def integration_history(
    integration_id: str,
    g: ViewDep,
    service: HealthDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> HistoryView:
    rows = service.history(g.principal, integration_id, limit=limit)
    return HistoryView(items=[_sample(r) for r in rows], count=len(rows))


@router.post(
    "/integrations/{integration_id}/check",
    response_model=IntegrationView,
    summary="Check now (audited); damping still applies to the status",
)
def check_integration(integration_id: str, g: ManageDep, service: HealthDep) -> Any:
    return _view(service.check_now(g.principal, integration_id))


@router.put(
    "/integrations/{integration_id}/maintenance",
    response_model=IntegrationView,
    summary="Set or clear maintenance mode (audited); launches are refused while it is on",
)
def set_maintenance(
    integration_id: str, body: MaintenanceRequest, g: ManageDep, service: HealthDep
) -> Any:
    return _view(
        service.set_maintenance(
            g.principal, integration_id, enabled=body.enabled, reason=body.reason
        )
    )
