"""Health, policy and audit routes."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query, Request

from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, PublicDep, get_services
from cyberrange.api.pagination import ListQueryDep, ListSpec, paginate
from cyberrange.audit import AuditRecord
from cyberrange.policy import Action

API_VERSION = "v1"

router = APIRouter(tags=["governance"])


@router.get(
    "/health",
    response_model=m.Health,
    summary="Liveness; the only route that needs no identity",
)
def health(request: Request, _public: PublicDep) -> m.Health:
    services = get_services(request)
    return m.Health(
        status="ok", api_version=API_VERSION, policy_version=services.policy.ref.version
    )


@router.get(
    "/policy",
    response_model=m.PolicyView,
    summary="The active policy bundle version and content hash",
)
def get_policy(g: GateDep) -> m.PolicyView:
    g.require(Action.POLICY_VIEW, resource_type="policy")
    ref = g.s.policy.ref
    return m.PolicyView(
        version=ref.version,
        content_hash=ref.content_hash,
        description=g.s.policy.bundle.description,
    )


_AUDIT = ListSpec[AuditRecord](
    sorts={"sequence": lambda r: r.sequence, "at": lambda r: r.event.timestamp},
    default_sort="sequence",
    search=lambda r: (r.event.action, r.event.actor, r.event.subject_id, r.event.subject_type),
)


@router.get(
    "/audit",
    response_model=m.AuditPage,
    summary="Query the caller tenant's audit trail (never another tenant's events)",
)
def query_audit(
    g: GateDep,
    correlation_id: str | None = None,
    subject_type: str | None = None,
    subject_id: str | None = None,
    actor: str | None = None,
    action: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    after_sequence: int = Query(default=0, ge=0),
    *,
    query: ListQueryDep,
) -> m.AuditPage:
    g.require(Action.AUDIT_VIEW, resource_type="audit")
    records = [
        r
        for r in g.s.audit.query(
            correlation_id=correlation_id,
            tenant=g.principal.tenant,  # always the caller's tenant, never a parameter
            subject_type=subject_type,
            subject_id=subject_id,
            actor=actor,
            action=action,
            start=start,
            end=end,
        )
        if r.sequence > after_sequence
    ]
    page = paginate(records, query, _AUDIT, max_limit=g.s.settings.audit_page_max)
    return m.AuditPage(
        items=[
            m.AuditRecordView(
                sequence=r.sequence,
                record_hash=r.record_hash,
                previous_hash=r.previous_hash,
                event=r.event.to_data(),
            )
            for r in page.items
        ],
        next_after_sequence=page.items[-1].sequence if page.next_offset is not None else None,
        **page.meta(),
    )
