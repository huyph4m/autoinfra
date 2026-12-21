"""Instance routes (task T53): launch, operate, observe and tear down provisioned scenarios.

``/instances`` - launch an approved scenario revision (variables, window, target connection,
VPN grantees), list with filters (state, owner, scenario, expiring within), read, per-node
status with the step timeline, the change stream (JSON and ``text/event-stream``), the
executions history, access details, revoke a grant, suspend, resume, reset, redeploy one node,
extend, tear down, force clean-up (explicit confirmation) and sharing.

Authorisation reuses the reservation and range permissions of T41 against the instance's
reservation: launching needs ``reservation.create`` and the scenario ``use`` right (and
``range.provision`` on the new reservation), reads need ``range.view`` (or ownership, or the
owner's sharing), suspend, resume, reset and redeploy ``range.reset``, extend
``reservation.extend``, teardown ``range.teardown`` (force clean-up also
``reservation.approve``, the operator right), access ``range.connect`` with a grant of one's
own, or ``access.revoke`` for the instance's managers. A foreign or missing instance is the same
404 (invariant 16). Long operations answer ``202`` with a job, like the range routes.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    domain_key,
    entity_id,
    run_idempotent,
)
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.routes.ranges import job_view, require_idle
from cyberrange.api.routes.reservations import _grantee_specs
from cyberrange.api.views import teardown_result
from cyberrange.domain import (
    DomainValidationError,
    IdPrefix,
    PolicyDeniedError,
    TimeWindow,
)
from cyberrange.instances import (
    AccessDetails,
    Execution,
    Instance,
    InstanceEvent,
    InstanceNotFoundError,
    InstanceService,
    InstanceStatus,
    InstanceSummary,
    LaunchRequest,
)
from cyberrange.policy import Action
from cyberrange.scenarios import Caller
from cyberrange.workflow import OperationResult

router = APIRouter(tags=["instances"])

_STATES = "launching|provisioning|active|suspended|expiring|degraded|failed|archived|all"


# ----------------------------------------------------------------------------- schemas


class LaunchBody(m.StrictRequest):
    scenario_id: str = Field(min_length=1, max_length=100)
    revision_id: str | None = Field(
        default=None, description="An approved revision of the scenario; default: the latest."
    )
    window: m.WindowIn
    variables: dict[str, Any] = Field(
        default_factory=dict,
        description="Values for the variables the scenario declares; other names are refused.",
    )
    connection: str | None = Field(
        default=None, max_length=100, description="The saved connection to launch onto."
    )
    project: str | None = Field(default=None, max_length=63)
    title: str | None = Field(default=None, max_length=200)
    access_grants: list[m.AccessGranteeIn] = Field(default_factory=list, max_length=64)


class ExtendBody(m.StrictRequest):
    new_end: datetime


class TeardownBody(m.StrictRequest):
    reason: str = Field(default="closeout", min_length=1, max_length=200)


class ForceCleanupBody(m.StrictRequest):
    reason: str = Field(min_length=1, max_length=200)
    confirm: str = Field(
        min_length=1, max_length=100, description="Must equal the instance ID, exactly."
    )


class RevokeBody(m.StrictRequest):
    reason: str = Field(default="revoked", min_length=1, max_length=200)


class SharingBody(m.StrictRequest):
    users: list[str] = Field(default_factory=list, max_length=100)


class InstanceView(m.View):
    id: str
    tenant: str
    project: str | None
    owner: str
    title: str
    scenario_id: str
    revision_id: str
    state: str
    window_start: datetime | None
    window_end: datetime | None
    expires_at: datetime | None
    extensions: int
    connection: str | None
    reservation_id: str
    range_id: str | None
    nodes: list[str]
    shared_with: list[str]
    warnings: list[str]
    approval_rules: list[str]
    variables: dict[str, Any]
    created_by: str
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None


class InstanceList(m.ListView):
    items: list[InstanceView]


class LaunchView(m.View):
    instance: InstanceView
    job: m.JobView
    replayed: bool


class StageProgressView(m.View):
    stage: str
    order: int
    status: str = Field(description="pending, running, succeeded or failed.")
    steps: int
    succeeded: int
    running: int
    failed: int
    pending: int
    started_at: datetime | None = None
    updated_at: datetime | None = None
    duration_seconds: float | None = None
    error_code: str | None = None


class ComponentStatusView(m.View):
    id: str
    name: str
    kind: str = Field(description="node, link, access, telemetry, readiness or platform.")
    state: str = Field(description="pending, running, succeeded or failed.")
    node_type: str | None = None
    role: str | None = None
    plane: str | None = None
    image: str | None = None
    definition_id: str | None = None
    definition_version: str | None = None
    current_stage: str | None = None
    current_operation: str | None = None
    steps: int
    succeeded: int
    running: int
    failed: int
    pending: int
    progress_percent: int
    started_at: datetime | None = None
    updated_at: datetime | None = None
    duration_seconds: float | None = None
    error_code: str | None = None
    operator_action: str | None = None
    stages: list[StageProgressView] = Field(default_factory=list)
    step_ids: list[str] = Field(default_factory=list)
    connected_to: list[str] = Field(default_factory=list)


class NodeStatusView(m.View):
    node: str
    state: str = Field(description="pending, running, succeeded or failed.")
    steps: int
    succeeded: int
    failed: int
    current_stage: str | None = None
    current_operation: str | None = None
    error_code: str | None = None
    node_type: str | None = None
    role: str | None = None
    plane: str | None = None


class StepView(m.View):
    step_id: str
    stage: str
    operation: str
    target: str | None
    status: str
    attempts: int
    started_at: datetime | None
    updated_at: datetime | None
    error_code: str | None
    family: str | None = None
    component_id: str | None = None
    duration_seconds: float | None = None
    operator_action: str | None = None


class WorkflowView(m.View):
    id: str
    kind: str
    status: str


class StatusView(m.View):
    instance_id: str
    state: str
    window_start: datetime | None
    window_end: datetime | None
    nodes: list[NodeStatusView]
    timeline: list[StepView]
    workflow: WorkflowView | None
    operation_in_progress: str | None
    stages: list[StageProgressView] = Field(default_factory=list)
    components: list[ComponentStatusView] = Field(default_factory=list)


class EventView(m.View):
    seq: int
    at: datetime
    kind: str
    name: str
    data: dict[str, Any]


class EventList(m.View):
    items: list[EventView]
    count: int
    last_seq: int = Field(description="Pass as `after` (or Last-Event-ID) to resume.")


class ExecutionView(m.View):
    id: str
    kind: str
    status: str
    outcome: str = Field(description="running, succeeded or failed.")
    actor: str
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None
    steps: int
    error_code: str | None
    parameters: dict[str, str]


class ExecutionList(m.ListView):
    items: list[ExecutionView]


class GrantView(m.View):
    id: str
    identity: str
    role: str
    protocol: str
    status: str
    targets: list[str]
    routes: list[dict[str, str]]
    client_address: str
    public_key: str
    credential_refs: dict[str, str] = Field(
        description="`secret://` references only; a credential is never returned."
    )
    issued_at: datetime
    expires_at: datetime
    open_sessions: int


class AddressView(m.View):
    kind: str
    purpose: str
    value: str
    plane: str | None


class ConsoleView(m.View):
    node: str
    reference: str


class AccessView(m.View):
    instance_id: str
    state: str
    expires_at: datetime | None
    grants: list[GrantView]
    jump_hosts: list[str]
    addresses: list[AddressView]
    consoles: list[ConsoleView]


class OperationView(m.View):
    instance: InstanceView
    job: m.JobView


class SharingView(m.View):
    instance: InstanceView


# ------------------------------------------------------------------------------ helpers


def _iid(raw: str) -> str:
    return entity_id("instance", raw, IdPrefix.INSTANCE)


def _view(summary: InstanceSummary) -> InstanceView:
    i = summary.instance
    return InstanceView(
        id=i.id,
        tenant=i.tenant,
        project=i.project,
        owner=i.owner,
        title=i.title,
        scenario_id=i.scenario_id,
        revision_id=i.revision_id,
        state=summary.state,
        window_start=summary.window_start,
        window_end=summary.window_end,
        expires_at=summary.expires_at,
        extensions=summary.extensions,
        connection=i.connection,
        reservation_id=i.reservation_id,
        range_id=i.range_id,
        nodes=list(i.nodes),
        shared_with=list(i.shared_with),
        warnings=list(i.warnings),
        approval_rules=list(i.approval_rules),
        variables=dict(i.variables),
        created_by=i.created_by,
        created_at=i.created_at,
        updated_at=i.updated_at,
        archived_at=i.archived_at,
    )


def _fresh(g: Gate, instance_id: str) -> InstanceView:
    return _view(g.s.instances.get(g.principal.tenant, instance_id))


def _stage_view(st: Any) -> StageProgressView:
    return StageProgressView(
        stage=st.stage,
        order=st.order,
        status=st.status,
        steps=st.steps,
        succeeded=st.succeeded,
        running=st.running,
        failed=st.failed,
        pending=st.pending,
        started_at=st.started_at,
        updated_at=st.updated_at,
        duration_seconds=st.duration_seconds,
        error_code=st.error_code,
    )


def _status_view(s: InstanceStatus) -> StatusView:
    return StatusView(
        instance_id=s.instance_id,
        state=s.state,
        window_start=s.window_start,
        window_end=s.window_end,
        nodes=[
            NodeStatusView(
                node=n.node,
                state=n.state.value,
                steps=n.steps,
                succeeded=n.succeeded,
                failed=n.failed,
                current_stage=n.current_stage,
                current_operation=n.current_operation,
                error_code=n.error_code,
                node_type=n.node_type,
                role=n.role,
                plane=n.plane,
            )
            for n in s.nodes
        ],
        timeline=[
            StepView(
                step_id=t.step_id,
                stage=t.stage,
                operation=t.operation,
                target=t.target,
                status=t.status,
                attempts=t.attempts,
                started_at=t.started_at,
                updated_at=t.updated_at,
                error_code=t.error_code,
                family=t.family,
                component_id=t.component_id,
                duration_seconds=t.duration_seconds,
                operator_action=t.operator_action,
            )
            for t in s.timeline
        ],
        workflow=None
        if s.workflow is None
        else WorkflowView(id=s.workflow.id, kind=s.workflow.kind, status=s.workflow.status),
        operation_in_progress=s.operation_in_progress,
        stages=[_stage_view(st) for st in s.stages],
        components=[
            ComponentStatusView(
                id=c.id,
                name=c.name,
                kind=c.kind,
                state=c.state.value,
                node_type=c.node_type,
                role=c.role,
                plane=c.plane,
                image=c.image,
                definition_id=c.definition_id,
                definition_version=c.definition_version,
                current_stage=c.current_stage,
                current_operation=c.current_operation,
                steps=c.steps,
                succeeded=c.succeeded,
                running=c.running,
                failed=c.failed,
                pending=c.pending,
                progress_percent=c.progress_percent,
                started_at=c.started_at,
                updated_at=c.updated_at,
                duration_seconds=c.duration_seconds,
                error_code=c.error_code,
                operator_action=c.operator_action,
                stages=[_stage_view(st) for st in c.stages],
                step_ids=list(c.step_ids),
                connected_to=list(c.connected_to),
            )
            for c in s.components
        ],
    )


def _event_view(e: InstanceEvent) -> EventView:
    return EventView(seq=e.seq, at=e.at, kind=e.kind.value, name=e.name, data=dict(e.data))


def _execution_view(e: Execution) -> ExecutionView:
    return ExecutionView(
        id=e.id,
        kind=e.kind,
        status=e.status,
        outcome=e.outcome,
        actor=e.actor,
        started_at=e.started_at,
        finished_at=e.finished_at,
        duration_seconds=e.duration_seconds,
        steps=e.steps,
        error_code=e.error_code,
        parameters=dict(e.parameters),
    )


def _access_view(d: AccessDetails, *, own_targets: set[str] | None = None) -> AccessView:
    """``own_targets`` limits a non-manager to the nodes of their own grants."""
    grants = [
        GrantView(
            id=gr.id,
            identity=gr.identity,
            role=gr.role,
            protocol=gr.protocol,
            status=gr.status,
            targets=list(gr.targets),
            routes=[{"target": t, "prefix": p} for t, p in gr.routes],
            client_address=gr.client_address,
            public_key=gr.public_key,
            credential_refs=dict(gr.credential_refs),
            issued_at=gr.issued_at,
            expires_at=gr.expires_at,
            open_sessions=gr.open_sessions,
        )
        for gr in d.grants
    ]
    jump = [j for j in d.jump_hosts if own_targets is None or j in own_targets]
    consoles = [c for c in d.consoles if own_targets is None or c.node in own_targets]
    addresses = [] if own_targets is not None else list(d.addresses)
    return AccessView(
        instance_id=d.instance_id,
        state=d.state,
        expires_at=d.expires_at,
        grants=grants,
        jump_hosts=jump,
        addresses=[
            AddressView(kind=a.kind, purpose=a.purpose, value=a.value, plane=a.plane)
            for a in addresses
        ],
        consoles=[ConsoleView(node=c.node, reference=c.reference) for c in consoles],
    )


def _hidden() -> InstanceNotFoundError:
    """The one answer for a missing instance and for one the caller may not view."""
    return InstanceNotFoundError("instance not found", details={})


def _load_raw(g: Gate, raw: str) -> tuple[Instance, Any]:
    """The instance (tenant-scoped 404) and its reservation record; not yet view-checked."""
    instance = g.s.instances.record(g.principal.tenant, _iid(raw))
    return instance, g.s.instances.reservation_of(instance)


def _may_view(g: Gate, instance: Instance, reservation: Any) -> bool:
    if g.principal.id == instance.owner or g.principal.id in instance.shared_with:
        return True
    return g.allowed(
        Action.RANGE_VIEW,
        resource_type="instance",
        resource_id=instance.id,
        reservation=reservation,
    )


def _load(g: Gate, raw: str) -> tuple[Instance, Any]:
    """The instance and its reservation for a caller who may view it. Anyone who may not gets
    exactly the answer a missing instance gets (invariant 16: no hint it exists)."""
    instance, reservation = _load_raw(g, raw)
    if not _may_view(g, instance, reservation):
        g.s.instances.audit_denied_view(g.principal.tenant, instance.id, actor=g.principal.id)
        raise _hidden()
    return instance, reservation


def _require_view(g: Gate, raw: str) -> Instance:
    return _load(g, raw)[0]


def _require(g: Gate, raw: str, action: Action) -> tuple[Instance, Any]:
    """View first (404 when hidden), then the operation right (403 only for a viewer)."""
    instance, reservation = _load(g, raw)
    g.require(action, resource_type="instance", resource_id=instance.id, reservation=reservation)
    return instance, reservation


def _location(body: dict[str, Any]) -> str | None:
    found = body.get("instance")
    return f"/api/v1/instances/{found['id']}" if isinstance(found, dict) else None


def _operation_result(result: OperationResult) -> dict[str, Any]:
    return {
        "operation_id": result.operation.id,
        "status": result.operation.status.value,
        "state": result.state.value,
        "ok": result.ok,
        "replayed": result.replayed,
    }


_LIST = ListSpec[InstanceView](
    sorts=attr_sorts("title", "state", "owner", "created_at", "updated_at", "expires_at"),
    default_sort="-created_at",
    search=lambda i: (i.id, i.title, i.scenario_id, i.owner),
)
_EXECUTIONS = ListSpec[ExecutionView](
    sorts=attr_sorts("started_at", "kind", "outcome", "duration_seconds"),
    default_sort="started_at",
    search=lambda e: (e.id, e.kind, e.actor),
)


# ------------------------------------------------------------------------------- launch


@router.post(
    "/instances",
    status_code=202,
    response_model=LaunchView,
    summary="Launch an instance of an approved scenario revision (asynchronous: returns a job)",
)
def launch_instance(body: LaunchBody, request: Request, g: GateDep, key: IdempotencyKeyDep):
    g.require(Action.RESERVATION_CREATE, resource_type="instance", project=body.project)
    caller = Caller.of(g.principal)
    revision = g.s.scenarios.approved_revision(caller, body.scenario_id, body.revision_id)
    grantees = _grantee_specs(body, revision.topology)  # type: ignore[arg-type]
    window = TimeWindow.parse({"start": body.window.start, "end": body.window.end})
    launch = LaunchRequest(
        scenario_id=body.scenario_id,
        revision_id=revision.id,
        window=window,
        variables=body.variables,
        connection=body.connection,
        project=body.project,
        grantees=grantees,
        title=body.title,
        idempotency_key=domain_key(g.principal, "instance.launch", key),
    )
    actor = g.principal.id
    tenant = g.principal.tenant

    def work() -> LaunchView:
        ticket = g.s.instances.launch(g.principal, launch)
        instance = ticket.instance
        reservation = g.s.instances.reservation_of(instance)
        try:
            g.require(
                Action.RANGE_PROVISION,
                resource_type="range",
                resource_id=instance.id,
                reservation=reservation,
            )
        except PolicyDeniedError:
            if not ticket.replayed:  # undo what this request accepted
                g.s.instances.cancel_launch(
                    tenant, instance.id, actor=actor, reason="launch not authorised"
                )
            raise

        def provision() -> dict[str, Any]:
            result = g.s.instances.run_launch(tenant, instance.id, actor=actor)
            return {
                "instance_id": instance.id,
                "range_id": result.range.id,
                "state": result.state.value,
                "workflow_id": result.workflow.id,
            }

        job = g.s.jobs.submit(
            g.principal,
            kind="instance.launch",
            subject_type="instance",
            subject_id=instance.id,
            reservation_id=reservation.id,
            view_action=Action.RANGE_VIEW.value,
            work=provision,
        )
        return LaunchView(
            instance=_fresh(g, instance.id), job=job_view(job), replayed=ticket.replayed
        )

    return run_idempotent(g.s, g.principal, request, key, body, 202, work, location=_location)


# --------------------------------------------------------------------------------- reads


@router.get("/instances", response_model=InstanceList, summary="The caller's view of instances")
def list_instances(
    g: GateDep,
    query: ListQueryDep,
    state: Annotated[str | None, Query(pattern=f"^({_STATES})$")] = None,
    owner: str | None = None,
    scenario_id: str | None = None,
    expiring_within_minutes: Annotated[int | None, Query(ge=0, le=525_600)] = None,
) -> InstanceList:
    """Tenant-scoped and limited to instances the caller may view. Archived instances are
    hidden unless ``state`` is ``archived`` or ``all``."""
    rows = g.s.instances.list_instances(
        g.principal.tenant,
        state=None if state in (None, "all") else state,
        owner=owner,
        scenario_id=scenario_id,
        expiring_within=None
        if expiring_within_minutes is None
        else timedelta(minutes=expiring_within_minutes),
    )
    if state is None:
        rows = tuple(r for r in rows if r.state != "archived")
    views = []
    for row in rows:
        reservation = g.s.instances.reservation_of(row.instance)
        if _may_view(g, row.instance, reservation):
            views.append(_view(row))
    page = paginate(views, query, _LIST)
    return InstanceList(items=list(page.items), **page.meta())


@router.get("/instances/{instance_id}", response_model=InstanceView, summary="One instance")
def get_instance(instance_id: str, g: GateDep) -> InstanceView:
    instance = _require_view(g, instance_id)
    return _fresh(g, instance.id)


@router.get(
    "/instances/{instance_id}/status",
    response_model=StatusView,
    summary="State, per-node status and the step timeline of the running (or latest) workflow",
)
def instance_status(instance_id: str, g: GateDep) -> StatusView:
    instance = _require_view(g, instance_id)
    return _status_view(g.s.instances.status(g.principal.tenant, instance.id))


@router.get(
    "/instances/{instance_id}/customizations",
    response_model=dict[str, Any],
    summary="In-OS customization execution reports (Pre-Script / AI Agent) for this instance's VMs",
)
def instance_customizations(instance_id: str, g: GateDep) -> dict[str, Any]:
    instance = _require_view(g, instance_id)
    reports = g.s.os_customizations.store.list_by_reservation(
        instance.reservation_id, tenant=g.principal.tenant
    )
    items = [r.to_data() for r in reports]
    return {
        "instance_id": instance.id,
        "reservation_id": instance.reservation_id,
        "items": items,
        "count": len(items),
    }


@router.get(
    "/instances/{instance_id}/events",
    response_model=EventList,
    summary="Changes after a sequence number, in order (poll with `after`)",
)
def instance_events(
    instance_id: str,
    g: GateDep,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> EventList:
    instance = _require_view(g, instance_id)
    found = g.s.instances.events(g.principal.tenant, instance.id, after=after, limit=limit)
    items = [_event_view(e) for e in found]
    return EventList(items=items, count=len(items), last_seq=items[-1].seq if items else after)


@router.get(
    "/instances/{instance_id}/stream",
    summary="The change stream as server-sent events (resume with Last-Event-ID or `after`)",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def instance_stream(
    instance_id: str,
    g: GateDep,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Delivers every change after the resume point, then ends; the client reconnects with
    ``Last-Event-ID`` (the standard ``EventSource`` behaviour, paced by ``retry``) and receives
    what happened meanwhile. Nothing is lost between connections."""
    instance = _require_view(g, instance_id)
    start = after
    if last_event_id is not None:
        if not last_event_id.isdigit() or len(last_event_id) > 12:
            raise DomainValidationError(
                "Last-Event-ID must be a sequence number", code="last_event_id_invalid"
            )
        start = max(start, int(last_event_id))
    tenant, iid = g.principal.tenant, instance.id
    events = g.s.instances.events(tenant, iid, after=start, limit=1000)

    def frames() -> Iterator[str]:
        yield "retry: 2000\n\n"
        for event in events:
            data = json.dumps(_event_view(event).model_dump(mode="json"), separators=(",", ":"))
            yield f"id: {event.seq}\nevent: {event.kind.value}\ndata: {data}\n\n"

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/instances/{instance_id}/executions",
    response_model=ExecutionList,
    summary="Every provision, operation and teardown with status and duration",
)
def instance_executions(instance_id: str, g: GateDep, query: ListQueryDep) -> ExecutionList:
    instance = _require_view(g, instance_id)
    rows = [_execution_view(e) for e in g.s.instances.executions(g.principal.tenant, instance.id)]
    page = paginate(rows, query, _EXECUTIONS)
    return ExecutionList(items=list(page.items), **page.meta())


# -------------------------------------------------------------------------------- access


@router.get(
    "/instances/{instance_id}/access",
    response_model=AccessView,
    summary="Grants, jump hosts, addresses and console references (references, never secrets)",
)
def instance_access(instance_id: str, g: GateDep) -> AccessView:
    instance, reservation = _load_raw(g, instance_id)
    tenant = g.principal.tenant
    viewable = _may_view(g, instance, reservation)
    if viewable and g.allowed(
        Action.ACCESS_REVOKE,
        resource_type="instance",
        resource_id=instance.id,
        reservation=reservation,
    ):
        return _access_view(g.s.instances.access_details(tenant, instance.id))
    own = g.s.instances.access_details(tenant, instance.id, identity=g.principal.id)
    if not viewable and not own.grants:
        g.s.instances.audit_denied_view(g.principal.tenant, instance.id, actor=g.principal.id)
        raise _hidden()  # not a viewer and no grant of their own: no hint it exists
    g.require(
        Action.RANGE_CONNECT,
        resource_type="instance",
        resource_id=instance.id,
        reservation=reservation,
    )
    if not own.grants:
        raise PolicyDeniedError(
            "you hold no access grant on this instance", code="access_grant_required"
        )
    targets = {t for grant in own.grants for t in grant.targets}
    return _access_view(own, own_targets=targets)


@router.post(
    "/instances/{instance_id}/access/{grant_id}/revoke",
    response_model=GrantView,
    summary="Revoke one grant: its VPN sessions end first (audited)",
)
def revoke_instance_grant(
    instance_id: str, grant_id: str, body: RevokeBody, g: GateDep
) -> GrantView:
    instance, _ = _require(g, instance_id, Action.ACCESS_REVOKE)
    gid = entity_id("access_grant", grant_id, IdPrefix.ACCESS_GRANT)
    g.s.instances.revoke_grant(
        g.principal.tenant, instance.id, gid, actor=g.principal.id, reason=body.reason
    )
    details = g.s.instances.access_details(g.principal.tenant, instance.id)
    shown = _access_view(details).grants
    return next(x for x in shown if x.id == gid)


# ----------------------------------------------------------------------------- operations


def _operation(
    g: Gate,
    request: Request,
    key: str | None,
    instance: Instance,
    reservation: Any,
    *,
    kind: str,
    body: Any,
    run: Any,
):
    """Queue ``run(domain_key)`` as a job on the instance (idempotent per key and per active
    kind) and answer 202 with the job and the instance as it is now."""
    dkey = domain_key(g.principal, kind, key)
    operation = kind.removeprefix("instance.")

    def work() -> dict[str, Any]:
        require_idle(g, reservation.id, kind=kind, subject=instance.id)
        return run(dkey)

    def submit() -> OperationView:
        # refuse a wrong state now, not in the job; a replay never reaches this check
        if operation in InstanceService._ALLOWED:
            g.s.instances.precheck(g.principal.tenant, instance.id, operation)
        require_idle(g, reservation.id, kind=kind, subject=instance.id)
        job = g.s.jobs.submit(
            g.principal,
            kind=kind,
            subject_type="instance",
            subject_id=instance.id,
            reservation_id=reservation.id,
            view_action=Action.RANGE_VIEW.value,
            work=work,
        )
        return OperationView(instance=_fresh(g, instance.id), job=job_view(job))

    return run_idempotent(g.s, g.principal, request, key, body, 202, submit, location=_location)


@router.post(
    "/instances/{instance_id}/suspend",
    status_code=202,
    response_model=OperationView,
    summary="Suspend an active instance (addresses are kept)",
)
def suspend_instance(instance_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    instance, reservation = _require(g, instance_id, Action.RANGE_RESET)
    tenant, actor = g.principal.tenant, g.principal.id
    return _operation(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.suspend",
        body=None,
        run=lambda dkey: _operation_result(
            g.s.instances.suspend(tenant, instance.id, actor=actor, idempotency_key=dkey)
        ),
    )


@router.post(
    "/instances/{instance_id}/resume",
    status_code=202,
    response_model=OperationView,
    summary="Resume a suspended instance (same addresses)",
)
def resume_instance(instance_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    instance, reservation = _require(g, instance_id, Action.RANGE_RESET)
    tenant, actor = g.principal.tenant, g.principal.id
    return _operation(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.resume",
        body=None,
        run=lambda dkey: _operation_result(
            g.s.instances.resume(tenant, instance.id, actor=actor, idempotency_key=dkey)
        ),
    )


@router.post(
    "/instances/{instance_id}/reset",
    status_code=202,
    response_model=OperationView,
    summary="Revert an active instance to its checkpoint",
)
def reset_instance(instance_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    instance, reservation = _require(g, instance_id, Action.RANGE_RESET)
    tenant, actor = g.principal.tenant, g.principal.id
    return _operation(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.reset",
        body=None,
        run=lambda dkey: _operation_result(
            g.s.instances.reset(tenant, instance.id, actor=actor, idempotency_key=dkey)
        ),
    )


@router.post(
    "/instances/{instance_id}/nodes/{node}/redeploy",
    status_code=202,
    response_model=OperationView,
    summary="Remove and re-create one node (only its recorded resources are touched)",
)
def redeploy_instance_node(
    instance_id: str, node: str, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    instance, reservation = _require(g, instance_id, Action.RANGE_RESET)
    tenant, actor = g.principal.tenant, g.principal.id
    if node not in instance.nodes:
        raise DomainValidationError(
            "the instance has no such node", code="node_not_found", details={}
        )
    return _operation(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.redeploy",
        body={"node": node},
        run=lambda dkey: _operation_result(
            g.s.instances.redeploy_node(
                tenant, instance.id, node, actor=actor, idempotency_key=dkey
            )
        ),
    )


@router.post(
    "/instances/{instance_id}/extend",
    response_model=InstanceView,
    summary="Move the window end later; refused naming the conflict when capacity is taken",
)
def extend_instance(
    instance_id: str, body: ExtendBody, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    instance, _ = _require(g, instance_id, Action.RESERVATION_EXTEND)
    tenant, actor = g.principal.tenant, g.principal.id
    dkey = domain_key(g.principal, "instance.extend", key)

    def work() -> InstanceView:
        g.s.instances.extend(
            tenant, instance.id, new_end=body.new_end, actor=actor, idempotency_key=dkey
        )
        return _fresh(g, instance.id)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


def _end(
    g: Gate,
    request: Request,
    key: str | None,
    instance: Instance,
    reservation: Any,
    *,
    kind: str,
    body: Any,
    reason: str,
    force: bool,
    confirm: str | None,
):
    tenant, actor = g.principal.tenant, g.principal.id

    def run(_dkey: str | None) -> dict[str, Any]:
        result = g.s.instances.teardown(
            tenant, instance.id, actor=actor, reason=reason, force=force, confirm=confirm
        )
        if result is None:
            return {"state": g.s.instances.get(tenant, instance.id).state}
        return teardown_result(result)

    return _operation(g, request, key, instance, reservation, kind=kind, body=body, run=run)


@router.post(
    "/instances/{instance_id}/teardown",
    status_code=202,
    response_model=OperationView,
    summary="Tear the instance down and archive it (acts only on what it recorded)",
)
def teardown_instance(
    instance_id: str, body: TeardownBody, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    instance, reservation = _require(g, instance_id, Action.RANGE_TEARDOWN)
    return _end(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.teardown",
        body=body,
        reason=body.reason,
        force=False,
        confirm=None,
    )


@router.post(
    "/instances/{instance_id}/force-cleanup",
    status_code=202,
    response_model=OperationView,
    summary="Operator clean-up of a stuck instance; needs the instance ID as confirmation",
)
def force_cleanup_instance(
    instance_id: str,
    body: ForceCleanupBody,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    instance, reservation = _require(g, instance_id, Action.RANGE_TEARDOWN)
    g.require(
        Action.RESERVATION_APPROVE,  # the operator right: a trainer owner may not force
        resource_type="instance",
        resource_id=instance.id,
        reservation=reservation,
    )
    return _end(
        g,
        request,
        key,
        instance,
        reservation,
        kind="instance.force_cleanup",
        body=body,
        reason=body.reason,
        force=True,
        confirm=body.confirm,
    )


# ------------------------------------------------------------------------------- sharing


@router.put(
    "/instances/{instance_id}/sharing",
    response_model=SharingView,
    summary="Name who else may view the instance (owner or administrator)",
)
def share_instance(instance_id: str, body: SharingBody, g: GateDep) -> SharingView:
    instance = _require_view(g, instance_id)
    g.s.instances.set_sharing(
        Caller.of(g.principal),
        instance.id,
        body.users,
        members=_members(g),
    )
    return SharingView(instance=_fresh(g, instance.id))


def _members(g: Gate) -> Any:
    from cyberrange.api.routers.scenarios import _IdentityMembers

    return _IdentityMembers(g.s.identity, g.principal.id)
