"""Health, policy and audit routes."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Query, Request

from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, get_services
from cyberrange.domain import DomainValidationError
from cyberrange.policy import Action

API_VERSION = "v1"

router = APIRouter(tags=["governance"])


@router.get(
    "/health",
    response_model=m.Health,
    summary="Liveness; the only route that needs no identity",
)
def health(request: Request) -> m.Health:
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
    limit: int = Query(default=100, ge=1),
) -> m.AuditPage:
    g.require(Action.AUDIT_VIEW, resource_type="audit")
    maximum = g.s.settings.audit_page_max
    if limit > maximum:
        raise DomainValidationError(
            f"limit may be at most {maximum}", code="limit_too_large", details={"max": maximum}
        )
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
    page = records[:limit]
    return m.AuditPage(
        items=[
            m.AuditRecordView(
                sequence=r.sequence,
                record_hash=r.record_hash,
                previous_hash=r.previous_hash,
                event=r.event.to_data(),
            )
            for r in page
        ],
        count=len(page),
        next_after_sequence=page[-1].sequence if len(records) > limit else None,
    )
