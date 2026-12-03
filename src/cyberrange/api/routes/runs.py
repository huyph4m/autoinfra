"""Run routes: create, approve, start, state, timeline, emergency stop (plan §9, §10.3).

A run executes a stimulus plan the resolver produced (``POST /testcases/{id}/resolve``) on an
active range. The run controller (T14) owns the lifecycle and re-verifies everything: this
layer authorises, builds the request from server-side facts only (the caller supplies a plan
ID, a range ID and a seed, never a plan, manifest or snapshot receipt), and runs ``start`` as
a background job because a run lasts as long as its phases.

* **Approval** is bound to the manifest hash the approver names (``manifest_hash``); the
  approval service refuses self-approval, wrong roles and changed content.
* **Emergency stop** is synchronous and never queued behind a job: ``run.emergency_stop``
  is authorised for the stop roles and the controller halts the adapters at once.
* **POC ranges.** A reservation bound to a POC charter is refused here
  (``poc_session_required``, 409; task T29): its runs are requested and started through
  ``/poc/...``, which uses ``PocSessionService``. The run controller refuses it as well, so
  the guard holds for any caller. A plan or topology that can only belong to a POC (live-fire
  safety class, external enclave nodes, encrypted site-to-site links) is additionally refused
  with ``poc_run_requires_session_service`` even before any charter is bound.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    domain_key,
    not_found,
    run_idempotent,
)
from cyberrange.api.errors import ServiceUnavailableError
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.routes.ranges import job_location, job_view
from cyberrange.api.views import run_view
from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    IdPrefix,
    LinkType,
    NodeType,
    NotFoundError,
    Plane,
    RangeState,
    Role,
    RunState,
    SafetyClass,
    derive_key,
)
from cyberrange.evidence import EvidenceStoreUnavailableError, PackageVerificationError
from cyberrange.inventory import ReservationState
from cyberrange.policy import Action
from cyberrange.runs import RunNotApprovedError, RunRecord, RunRequest
from cyberrange.testcases import StimulusPlan
from cyberrange.topology import TopologyRevision

EVIDENCE_RETRY_AFTER_SECONDS = 30

router = APIRouter(tags=["runs"])


def _required_roles(g: Gate, record: RunRecord) -> list[str]:
    """Approver roles still missing for a draft run (empty once approved or none needed)."""
    if record.state is not RunState.DRAFT:
        return []
    decision = g.s.controller.approval_decision(record.id)
    if decision is None or decision.allowed:
        return []
    return [r.value for r in decision.required_approver_roles]


def render_run(g: Gate, record: RunRecord) -> m.RunView:
    return run_view(record, _required_roles(g, record))


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/runs/{body['id']}"


def refuse_poc(plan: StimulusPlan, revision: TopologyRevision) -> None:
    """Refuse what can only be a POC range (see the module docstring)."""
    topology = revision.topology
    poc = (
        plan.safety_class is SafetyClass.LIVE_FIRE_POC
        or any(
            n.type is NodeType.EXTERNAL_ENCLAVE or n.plane is Plane.EXTERNAL_POC
            for n in topology.nodes
        )
        or any(link.type is LinkType.ENCRYPTED_SITE_TO_SITE for link in topology.links)
    )
    if poc:
        raise ConflictError(
            "runs on a POC range go through the POC session service, not this endpoint",
            code="poc_run_requires_session_service",
        )


def snapshot_receipts(g: Gate, plan: StimulusPlan, revision: TopologyRevision, rid: str) -> dict:
    """The provisioning snapshot receipt of every endpoint, for snapshot-before techniques.

    Built from the compute adapter's receipt store (the controller verifies each one against
    the range's reset checkpoint); a missing snapshot is left missing so the controller
    refuses the run rather than this layer guessing."""
    case = g.s.test_cases.get(plan.test_case.test_case_id, plan.test_case.number).test_case
    if not any(q.snapshot_required for q in case.requirements):
        return {}
    wanted = {n.id for n in revision.topology.nodes if n.role.value == "endpoint"}
    found: dict[str, str] = {}
    for receipt in g.s.compute_receipts.receipts(reservation_id=rid):
        if receipt.operation == "compute.workload.snapshot" and receipt.target in wanted:
            found[receipt.target] = receipt.id
    return found


@router.post(
    "/runs",
    status_code=201,
    response_model=m.RunView,
    summary="Request a run of a resolved stimulus plan on an active range (state: draft)",
)
def create_run(body: m.RunCreateRequest, request: Request, g: GateDep, key: IdempotencyKeyDep):
    ctx = lookups.range_(g, body.range_id)
    stored = g.s.api_store.get_stimulus_plan(body.stimulus_plan_id)
    if stored is None or stored[0].tenant != g.principal.tenant:
        raise not_found("stimulus_plan", body.stimulus_plan_id)
    plan, plan_reservation = stored
    g.require(
        Action.RUN_CREATE,
        resource_type="run",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )
    if plan_reservation != ctx.reservation.id:
        raise ConflictError(
            "the plan was resolved for another reservation", code="plan_reservation_mismatch"
        )
    if ctx.reservation.state is not ReservationState.HELD:
        raise ConflictError("the reservation is closed", code="reservation_closed")
    state = g.s.lifecycle.range_state(ctx.record.id)
    if state is not RangeState.ACTIVE:
        raise ConflictError(
            f"range {ctx.record.id} is {state.value}, not active",
            code="range_not_active",
            details={"state": state.value},
        )
    g.refuse_charter_bound(ctx.reservation.id)
    revision = g.s.revisions.get(plan.topology_revision.id)
    refuse_poc(plan, revision)
    starts_at = body.starts_at or g.s.clock.now()
    if starts_at < g.s.clock.now() and body.starts_at is not None:
        raise DomainValidationError("starts_at is in the past", code="starts_at_in_past")

    def work() -> m.RunView:
        run_key = domain_key(g.principal, "POST /runs", key) or derive_key(
            "api-run", g.s.ids.new_id(IdPrefix.CORRELATION)
        )
        run_request = RunRequest(
            idempotency_key=run_key,
            requested_by=g.principal,
            plan=plan,
            topology_revision=revision,
            reservation_id=ctx.reservation.id,
            site=ctx.record.site,
            seed=body.seed,
            starts_at=starts_at,
            range_id=ctx.record.id,
            snapshot_receipts=snapshot_receipts(g, plan, revision, ctx.reservation.id),
        )
        return render_run(g, g.s.controller.request_run(run_request))

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


_RUNS = ListSpec[m.RunView](
    sorts=attr_sorts("created_at", "updated_at", "state", "safety_class"),
    default_sort="created_at",
    search=lambda v: (v.id, v.requested_by, v.reservation_id),
)


@router.get("/runs", response_model=m.RunList)
def list_runs(g: GateDep, query: ListQueryDep, state: str | None = None) -> m.RunList:
    items = []
    for record in g.s.controller.list_runs(g.principal.tenant):
        reservation = lookups.reservation_of(g, record.reservation_id)
        if g.allowed(
            Action.RUN_VIEW,
            resource_type="run",
            resource_id=record.id,
            reservation=reservation,
        ):
            items.append(render_run(g, record))
    if state is not None:
        items = [i for i in items if i.state.value == state]
    page = paginate(items, query, _RUNS)
    return m.RunList(items=list(page.items), **page.meta())


@router.get("/runs/{run_id}", response_model=m.RunView)
def get_run(run_id: str, g: GateDep) -> m.RunView:
    ctx = lookups.run(g, run_id)
    g.require(
        Action.RUN_VIEW,
        resource_type="run",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )
    return render_run(g, ctx.record)


@router.post(
    "/runs/{run_id}/approve",
    response_model=m.RunView,
    summary="Give an approval for the run's manifest hash; the run is approved once complete",
)
def approve_run(
    run_id: str,
    body: m.RunApproveRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    ctx = lookups.run(g, run_id)
    g.require(Action.RUN_APPROVE, resource_type="run", resource_id=ctx.record.id)
    try:
        role = Role(body.role)
    except ValueError:
        raise DomainValidationError("unknown role", code="unknown_role") from None

    def work() -> m.RunView:
        record = g.s.controller.get(ctx.record.id)
        if record.approval_request_id is not None:
            g.s.approvals.approve(
                record.approval_request_id,
                approver=g.principal,
                role=role,
                subject_hash=body.manifest_hash,
            )
        return render_run(g, g.s.controller.refresh_approvals(record.id))

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post(
    "/runs/{run_id}/start",
    status_code=202,
    response_model=m.JobView,
    summary="Start an approved run (asynchronous: returns a job that ends when the run closes)",
)
def start_run(run_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    ctx = lookups.run(g, run_id)
    g.require(
        Action.RUN_START,
        resource_type="run",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )
    g.refuse_charter_bound(ctx.reservation.id)
    if ctx.record.state is RunState.DRAFT:
        missing = _required_roles(g, ctx.record)
        raise RunNotApprovedError(
            "the run has not been approved: required approvals bound to the manifest hash "
            "are missing",
            details={"run_id": ctx.record.id, "missing_roles": missing},
        )
    actor = g.principal.id

    def work() -> dict[str, Any]:
        record = g.s.controller.start(ctx.record.id, actor=actor)
        return {
            "run_id": record.id,
            "state": record.state.value,
            "end_condition": record.end_condition.value if record.end_condition else None,
            "validity": record.result.validity.value if record.result else None,
        }

    def submit() -> m.JobView:
        return job_view(
            g.s.jobs.submit(
                g.principal,
                kind="run.start",
                subject_type="run",
                subject_id=ctx.record.id,
                reservation_id=ctx.reservation.id,
                view_action=Action.RUN_VIEW.value,
                work=work,
            )
        )

    return run_idempotent(g.s, g.principal, request, key, None, 202, submit, location=job_location)


@router.post(
    "/runs/{run_id}/stop",
    response_model=m.RunView,
    summary="Emergency stop: halts the run now (synchronous; restricted to stop authorities)",
)
def stop_run(
    run_id: str,
    body: m.RunStopRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    ctx = lookups.run(g, run_id)
    g.require(
        Action.RUN_EMERGENCY_STOP,
        resource_type="run",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )

    def work() -> m.RunView:
        record = g.s.controller.emergency_stop(
            ctx.record.id,
            principal=g.principal,
            reason=body.reason,
            reservation=ctx.reservation.reservation,
        )
        return render_run(g, record)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.get(
    "/runs/{run_id}/timeline",
    response_model=m.TimelineView,
    summary="State transitions, phase timeline, monitor events and the stop record",
)
def run_timeline(run_id: str, g: GateDep) -> m.TimelineView:
    ctx = lookups.run(g, run_id)
    g.require(
        Action.RUN_VIEW,
        resource_type="run",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )
    record = ctx.record
    return m.TimelineView(
        run_id=record.id,
        state=record.state,
        transitions=[t.to_data() for t in record.history],
        phases=[p.to_data() for p in record.phases],
        monitor_events=[e.to_data() for e in record.monitor_events],
        stop=record.stop.to_data() if record.stop else None,
    )


@router.post(
    "/runs/{run_id}/evidence/recover",
    response_model=m.EvidenceRecoverView,
    summary="Re-ingest into the evidence store what it refused during this closed run (audited)",
)
def recover_evidence(
    run_id: str,
    body: m.EvidenceRecoverRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    """Recovery restores storage, never validity: the run stays ``invalid``.

    The package, its ID and its digest come from the run record alone; the caller supplies
    only a ``reason``. Statuses: 404 for a run that is missing or another tenant's (identical
    bodies), 409 for a run that is not closed (``run_state_invalid``), a run with no package
    (``run_precondition_failed``), a package that is missing or not the run's
    (``evidence_package_unavailable``), a package that fails verification
    (``evidence_integrity_failed``), a package that is not the one the run recorded
    (``recovery_package_mismatch``) and a store that holds different bytes
    (``recovery_conflict``); a package that names no reservation is 409
    ``recovery_unbound``; a store that is down is 503 ``evidence_store_unavailable`` with
    ``Retry-After`` (audited, nothing written, recoverable once the store is back).

    One failed call writes two audit events: this route's ``evidence.recover.request`` and
    the ``evidence.package.recover`` event from ``evidence/recovery.py`` (which the controller
    emits for the failures it detects). A refused request (403, 404, 422 body) writes neither."""
    ctx = lookups.run(g, run_id)
    g.require(
        Action.EVIDENCE_RECOVER,
        resource_type="evidence",
        resource_id=ctx.record.id,
        reservation=ctx.reservation,
    )
    record = ctx.record

    def audit(outcome: AuditOutcome, details: dict[str, Any]) -> None:
        g.event(
            "evidence.recover.request",
            "run",
            record.id,
            outcome,
            correlation_id=record.correlation_id,
            details={"reason": body.reason, **details},
        )

    def work() -> m.EvidenceRecoverView:
        try:
            result = g.s.controller.recover_evidence(
                record.id, tenant=g.principal.tenant, actor=g.principal.id
            )
        except PackageVerificationError as exc:
            problems = list(exc.details.get("problems", []))
            audit(AuditOutcome.FAILURE, {"result": "evidence_integrity_failed"})
            raise ConflictError(
                "the evidence package failed verification; nothing was recovered",
                code="evidence_integrity_failed",
                details={"problems": problems},
            ) from exc
        except (OSError, EvidenceStoreUnavailableError) as exc:
            # The store is down: nothing was written (recovery plans before it writes and
            # the controller keeps the package untouched). Audited, then 503 so the caller
            # retries once the store is back.
            audit(AuditOutcome.FAILURE, {"result": "evidence_store_unavailable"})
            raise ServiceUnavailableError(
                "the evidence store is unavailable; retry once it is back",
                code="evidence_store_unavailable",
                retry_after_seconds=EVIDENCE_RETRY_AFTER_SECONDS,
            ) from exc
        except (NotFoundError, DomainValidationError) as exc:
            if exc.code != "package_not_found":
                audit(AuditOutcome.FAILURE, {"result": exc.code})
                raise
            audit(AuditOutcome.FAILURE, {"result": "evidence_package_unavailable"})
            raise ConflictError(
                "the run's evidence package is missing or is not this run's",
                code="evidence_package_unavailable",
            ) from exc
        except Exception as exc:
            audit(AuditOutcome.FAILURE, {"result": getattr(exc, "code", type(exc).__name__)})
            raise
        audit(
            AuditOutcome.SUCCESS,
            {
                "result": "recovered",
                "package_id": result.package_id,
                "recovered": list(result.recovered),
                "already_present": list(result.already_present),
            },
        )
        return m.EvidenceRecoverView(
            run_id=result.run_id,
            package_id=result.package_id,
            recovered=list(result.recovered),
            already_present=list(result.already_present),
            artifact_ids=list(result.artifact_ids),
        )

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)
