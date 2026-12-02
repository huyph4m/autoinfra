"""Builders from domain objects to API response models (task T16).

These functions choose what leaves the API: filesystem paths, key references and server-side
configuration never do, and everything is derived from recorded domain facts.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from cyberrange.access import AccessGrant
from cyberrange.api import schemas as m
from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import RangeState, TransitionRecord
from cyberrange.inventory import Allocation, ReservationRecord
from cyberrange.runs import RunRecord
from cyberrange.topology import TopologyRevision, ValidationReport
from cyberrange.workflow import (
    ProvisionResult,
    RangeRecord,
    ReconciliationReport,
    TeardownResult,
)


def diagnostics_view(report: ValidationReport) -> m.DiagnosticsView:
    return m.DiagnosticsView(
        ok=report.ok,
        error_count=len(report.errors),
        warning_count=len(report.warnings),
        topology_hash=report.topology_hash,
        diagnostics=[d.to_data() for d in report.diagnostics],
    )


def revision_view(revision: TopologyRevision, *, detail: bool = False) -> m.RevisionView:
    return m.RevisionView(
        id=revision.id,
        topology_id=revision.topology_id,
        tenant=revision.tenant,
        status=revision.status.value,
        number=revision.number,
        content_hash=revision.content_hash,
        parent_revision_id=revision.parent_revision_id,
        submitted_by=revision.submitted_by,
        submitted_at=revision.submitted_at,
        updated_at=revision.updated_at,
        comment=revision.comment,
        decided_by=revision.decided_by,
        decided_at=revision.decided_at,
        decision_comment=revision.decision_comment,
        validation=diagnostics_view(revision.validation) if revision.validation else None,
        topology=revision.topology.to_data() if detail else None,
    )


def plan_summary(plan: ExecutionPlan) -> m.PlanSummary:
    return m.PlanSummary(
        plan_id=plan.id,
        plan_hash=plan.compute_hash(),
        site=plan.site,
        provider=plan.provider,
        source_revision=plan.source_revision.to_data(),
        steps=len(plan.steps),
        stages=dict(sorted(Counter(s.stage.value for s in plan.steps).items())),
        adapters=[a.to_data() for a in plan.adapters],
    )


def allocation_data(allocation: Allocation) -> dict[str, Any]:
    return {
        "id": allocation.id,
        "kind": allocation.kind.value,
        "purpose": allocation.purpose,
        "value": allocation.value,
        "plane": allocation.plane.value if allocation.plane else None,
        "released": allocation.released_at is not None,
    }


def reservation_view(
    record: ReservationRecord,
    *,
    plan: ExecutionPlan | None = None,
    allocations: tuple[Allocation, ...] | None = None,
) -> m.ReservationView:
    res = record.reservation
    return m.ReservationView(
        id=res.id,
        tenant=res.tenant,
        owner=res.owner,
        project=res.project,
        site=res.site,
        topology_revision_id=res.topology_revision_id,
        window=res.window.to_data(),
        state=record.state.value,
        approval_status=res.approval_status.value,
        quota=res.quota.to_data(),
        locks=[lock.to_data() for lock in res.locks],
        extensions=record.extensions,
        correlation_id=res.correlation_id,
        created_at=res.created_at,
        closed_at=record.closed_at,
        close_reason=record.close_reason,
        plan=plan_summary(plan) if plan is not None else None,
        allocations=None if allocations is None else [allocation_data(a) for a in allocations],
    )


def transition_data(record: TransitionRecord) -> dict[str, Any]:
    return record.to_data()


def range_view(
    record: RangeRecord, state: RangeState, transitions: tuple[TransitionRecord, ...]
) -> m.RangeView:
    return m.RangeView(
        id=record.id,
        tenant=record.tenant,
        site=record.site,
        reservation_id=record.reservation_id,
        state=state.value,
        plan_id=record.plan_id,
        provision_workflow_id=record.provision_workflow_id,
        teardown_workflow_id=record.teardown_workflow_id,
        checkpoint=record.checkpoint.to_data() if record.checkpoint else None,
        transitions=[transition_data(t) for t in transitions],
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def provision_result(result: ProvisionResult) -> dict[str, Any]:
    return {
        "range_id": result.range.id,
        "state": result.state.value,
        "workflow_status": result.workflow.status.value,
        "readiness": result.readiness.to_data() if result.readiness is not None else None,
        "operator_actions": [a.to_data() for a in result.workflow.operator_actions],
    }


def reconcile_data(range_id: str, report: ReconciliationReport) -> dict[str, Any]:
    return {
        "range_id": range_id,
        "clean": report.clean,
        "site": report.site,
        "orphans": [f.to_data() for f in report.orphans],
        "missing": [f.to_data() for f in report.missing],
        "matched": len(report.matched),
    }


def teardown_result(result: TeardownResult) -> dict[str, Any]:
    """Every ``TeardownResult`` field, as recorded (nothing is summarised away)."""
    return {
        "range_id": result.range.id,
        "state": result.state.value,
        "workflow_status": result.workflow.status.value,
        "reservation_released": result.reservation_released,
        "already_absent": [
            {"operation": n.operation, "target": n.target} for n in result.already_absent
        ],
        "empty_evidence_exports": list(result.empty_evidence_exports),
        "unverified_steps": [
            {"operation": n.operation, "target": n.target} for n in result.unverified_steps
        ],
        "reconciliation": reconcile_data(result.range.id, result.reconciliation),
        "operator_actions": [a.to_data() for a in result.workflow.operator_actions],
        "residual_resource_ids": list(result.workflow.residual_resource_ids),
    }


def run_view(record: RunRecord, required_roles: list[str]) -> m.RunView:
    manifest = record.manifest
    request = record.request
    result = None
    if record.result is not None:
        result = record.result.to_data()
        result.pop("package_dir", None)  # a server path is not for clients
    return m.RunView(
        id=record.id,
        tenant=record.tenant,
        state=record.state,
        reservation_id=record.reservation_id,
        range_id=request.range_id,
        requested_by=request.requested_by.id,
        test_case=request.plan.test_case.to_data(),
        safety_class=request.plan.safety_class.value,
        manifest_hash=manifest.compute_hash(),
        signed=manifest.signature is not None,
        approval_required_roles=required_roles,
        approvals=[a.to_data() for a in manifest.approvals],
        engines=[e.to_data() for e in record.engines],
        end_condition=record.end_condition.value if record.end_condition else None,
        stop=record.stop.to_data() if record.stop else None,
        failures=[f.to_data() for f in record.failures],
        result=result,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def grant_view(grant: AccessGrant) -> m.AccessGrantView:
    return m.AccessGrantView(
        id=grant.id,
        reservation_id=grant.reservation_id,
        identity=grant.identity,
        role=grant.role.value,
        kind=grant.kind.value,
        protocol=grant.protocol.value,
        targets=list(grant.targets),
        routes=[r.to_data() for r in grant.routes],
        client_address=grant.client_address,
        status=grant.status.value,
        issued_at=grant.issued_at,
        expires_at=grant.expires_at,
        revoked_at=grant.revoked_at,
        bandwidth_limit_mbps=grant.bandwidth_limit_mbps,
    )
