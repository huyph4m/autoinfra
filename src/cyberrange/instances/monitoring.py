"""Per-component and per-stage provisioning monitoring projections for instances.

Projects a topology revision together with the active (or latest) workflow's durable
:class:`~cyberrange.workflow.StepRecord` sequence into:

* ordered overall workflow :class:`StageProgress` rows;
* per-node :class:`NodeStatus` summaries (preserving backwards compatibility);
* full per-component :class:`ComponentStatus` records covering every topology node,
  every realised link/segment/tunnel/mirror, and non-topology platform steps (VPN access
  grants, readiness probes, teardown housekeeping), each with its own ordered stage
  breakdown;
* enriched :class:`StepLine` entries linking each timeline row to its component ID and
  duration.

Pure, deterministic, and secret-free (safety invariants 8 & 13): only structural topology
identifiers/metadata (IDs, labels, node/link types, roles, planes, image names, pinned
definition ID/version) and workflow step metadata (stage, operation, status, timestamps,
error codes, plain-language operator actions) are projected. Never reads node ``config``,
instance ``variables``, step ``params``, or credentials.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from cyberrange.compiler.model import PlanStage, TeardownStage
from cyberrange.domain import Link, LinkType, Node, NodeRole, Plane, Topology
from cyberrange.instances.models import (
    ComponentStatus,
    NodeState,
    NodeStatus,
    StageProgress,
    StepLine,
)
from cyberrange.instances.observer import node_of, node_state
from cyberrange.workflow import StepRecord, StepStatus

_FAILED_STATUSES = frozenset(
    {
        StepStatus.FAILED,
        StepStatus.TIMED_OUT,
        StepStatus.COMPENSATED,
        StepStatus.COMPENSATION_FAILED,
    }
)

_PROVISION_STAGE_ORDER: dict[str, int] = {stage.value: i for i, stage in enumerate(PlanStage)}
_TEARDOWN_STAGE_ORDER: dict[str, int] = {stage.value: i for i, stage in enumerate(TeardownStage)}

_COMPONENT_KIND_ORDER: dict[str, int] = {
    "node": 0,
    "link": 1,
    "access": 2,
    "telemetry": 3,
    "readiness": 4,
    "platform": 5,
}


def _step_duration(step: StepRecord) -> float | None:
    if step.started_at is None or step.updated_at is None:
        return None
    return max(0.0, (step.updated_at - step.started_at).total_seconds())


def _span_timing(
    steps: Sequence[StepRecord],
) -> tuple[datetime | None, datetime | None, float | None]:
    starts = [s.started_at for s in steps if s.started_at is not None]
    updates = [s.updated_at for s in steps if s.updated_at is not None]
    started_at = min(starts) if starts else None
    updated_at = max(updates) if updates else None
    duration = (
        max(0.0, (updated_at - started_at).total_seconds())
        if started_at is not None and updated_at is not None
        else None
    )
    return started_at, updated_at, duration


def _stage_rank(stage: str, workflow_kind: str | None) -> tuple[int, str]:
    if workflow_kind == "provision" and stage in _PROVISION_STAGE_ORDER:
        return (_PROVISION_STAGE_ORDER[stage], stage)
    if workflow_kind == "teardown" and stage in _TEARDOWN_STAGE_ORDER:
        return (_TEARDOWN_STAGE_ORDER[stage], stage)
    if stage in _PROVISION_STAGE_ORDER:
        return (_PROVISION_STAGE_ORDER[stage], stage)
    if stage in _TEARDOWN_STAGE_ORDER:
        return (_TEARDOWN_STAGE_ORDER[stage] + 100, stage)
    return (1000, stage)


def _stage_status(steps: Sequence[StepRecord]) -> str:
    if not steps:
        return NodeState.PENDING.value
    if any(s.status in _FAILED_STATUSES for s in steps):
        return NodeState.FAILED.value
    if all(s.status is StepStatus.SUCCEEDED for s in steps):
        return NodeState.SUCCEEDED.value
    if any(s.status is not StepStatus.PENDING for s in steps):
        return NodeState.RUNNING.value
    return NodeState.PENDING.value


def build_stage_progress(
    steps: Sequence[StepRecord], workflow_kind: str | None
) -> tuple[StageProgress, ...]:
    """Group ``steps`` by stage in canonical workflow order and summarise each stage."""
    grouped: dict[str, list[StepRecord]] = {}
    for step in steps:
        grouped.setdefault(step.stage, []).append(step)

    ordered_stages = sorted(grouped, key=lambda st: _stage_rank(st, workflow_kind))
    result: list[StageProgress] = []
    for idx, stage_name in enumerate(ordered_stages, start=1):
        bucket = grouped[stage_name]
        succeeded = sum(1 for s in bucket if s.status is StepStatus.SUCCEEDED)
        running = sum(1 for s in bucket if s.status is StepStatus.RUNNING)
        failed = sum(1 for s in bucket if s.status in _FAILED_STATUSES)
        pending = sum(1 for s in bucket if s.status is StepStatus.PENDING)
        started_at, updated_at, duration = _span_timing(bucket)
        err = next((s.error_code for s in bucket if s.error_code), None)
        result.append(
            StageProgress(
                stage=stage_name,
                order=idx,
                status=_stage_status(bucket),
                steps=len(bucket),
                succeeded=succeeded,
                running=running,
                failed=failed,
                pending=pending,
                started_at=started_at,
                updated_at=updated_at,
                duration_seconds=duration,
                error_code=err,
            )
        )
    return tuple(result)


def _active_step_focus(
    steps: Sequence[StepRecord],
) -> tuple[str | None, str | None, str | None, str | None]:
    """Select the most informative ``(stage, operation, error_code, operator_action)`` for a
    component: prefer a running step, then a failed step, then the first pending step, else
    the last succeeded step."""
    if not steps:
        return None, None, None, None
    running = next((s for s in steps if s.status is StepStatus.RUNNING), None)
    if running is not None:
        return running.stage, running.operation, running.error_code, running.operator_action
    failed = next((s for s in steps if s.status in _FAILED_STATUSES), None)
    if failed is not None:
        return failed.stage, failed.operation, failed.error_code, failed.operator_action
    pending = next((s for s in steps if s.status is StepStatus.PENDING), None)
    if pending is not None:
        return pending.stage, pending.operation, None, None
    last = steps[-1]
    return last.stage, last.operation, last.error_code, last.operator_action


def _image_summary(node: Node) -> str | None:
    if node.image is not None:
        return f"{node.image.name}:{node.image.version}"
    if node.component is not None:
        return node.component
    return None


def _topology_maps(
    topology: Topology | None,
) -> tuple[
    dict[str, Node],
    dict[str, Link],
    dict[str, str],
    dict[str, str],
    dict[str, tuple[str, ...]],
]:
    if topology is None:
        return {}, {}, {}, {}, {}
    nodes_by_id = {n.id: n for n in topology.nodes}
    links_by_id = {lk.id: lk for lk in topology.links}
    physical_device_to_node: dict[str, str] = {}
    for n in topology.nodes:
        if n.placement.physical:
            dev = n.placement.device or n.id
            physical_device_to_node[dev] = n.id
    collectors = {n.id for n in topology.nodes if n.role is NodeRole.COLLECTOR}
    telemetry_pair_to_link: dict[str, str] = {}
    neighbors: dict[str, set[str]] = {n.id: set() for n in topology.nodes}
    for lk in topology.links:
        ep_nodes = [ep.node for ep in lk.endpoints]
        for ep_node in ep_nodes:
            for other in ep_nodes:
                if other != ep_node and ep_node in neighbors:
                    neighbors[ep_node].add(other)
        if lk.type is not LinkType.TAP_MIRROR and lk.plane is Plane.EVIDENCE:
            ends = set(ep_nodes)
            collector = next((c for c in sorted(collectors) if c in ends), None)
            if collector is not None:
                source = next((x for x in sorted(ends - {collector})), None)
                if source is not None:
                    telemetry_pair_to_link[f"{collector}-{source}"] = lk.id
    connected = {nid: tuple(sorted(peers)) for nid, peers in neighbors.items()}
    return (
        nodes_by_id,
        links_by_id,
        physical_device_to_node,
        telemetry_pair_to_link,
        connected,
    )


def _classify_step_component(
    step: StepRecord,
    node_ids: set[str],
    links_by_id: dict[str, Link],
    physical_device_to_node: dict[str, str],
    telemetry_pair_to_link: dict[str, str],
) -> tuple[str, str, str]:
    """Return ``(component_id, component_name, component_kind)`` for one workflow step."""
    target = step.target
    if target is not None:
        direct_node = node_of(target, node_ids)
        if direct_node is not None:
            return direct_node, direct_node, "node"
        if target.endswith("-host") and target[:-5] in node_ids:
            nid = target[:-5]
            return nid, nid, "node"
        if target in physical_device_to_node:
            nid = physical_device_to_node[target]
            return nid, nid, "node"
        for dev, nid in physical_device_to_node.items():
            if target.startswith(f"{dev}-"):
                return nid, nid, "node"
        if target in links_by_id:
            return target, target, "link"
        if "-route-" in target:
            base = target.split("-route-", 1)[0]
            if base in links_by_id:
                return base, base, "link"
        if target in telemetry_pair_to_link:
            lid = telemetry_pair_to_link[target]
            return lid, lid, "link"

    if step.operation.startswith("access.grant.") or step.stage == PlanStage.ACCESS_AND_TOOLS.value:
        label = target or step.family.value
        return f"access:{label}", f"VPN Access ({label})", "access"
    if step.stage == PlanStage.READINESS.value or step.operation == "lifecycle.observe":
        return f"readiness:{step.family.value}", f"Readiness ({step.family.value})", "readiness"
    if step.stage == PlanStage.TELEMETRY.value:
        label = target or step.family.value
        return f"telemetry:{label}", f"Telemetry ({label})", "telemetry"
    suffix = target or step.family.value
    return f"platform:{step.stage}:{suffix}", f"Platform ({step.stage}: {suffix})", "platform"


def build_topology_monitoring(
    instance_nodes: Iterable[str],
    topology: Topology | None,
    steps: Sequence[StepRecord],
    workflow_kind: str | None,
) -> tuple[
    tuple[NodeStatus, ...],
    tuple[ComponentStatus, ...],
    tuple[StageProgress, ...],
    tuple[StepLine, ...],
]:
    """Build enriched per-node, per-component, overall stage, and timeline read models."""
    ordered_instance_nodes = tuple(instance_nodes)
    nodes_by_id, links_by_id, phys_to_node, tele_to_link, connected = _topology_maps(topology)
    known_node_ids = set(ordered_instance_nodes) | set(nodes_by_id)

    comp_steps: dict[str, list[StepRecord]] = {}
    comp_meta: dict[str, tuple[str, str]] = {}  # id -> (name, kind)
    step_component: dict[str, str] = {}

    for step in steps:
        cid, cname, ckind = _classify_step_component(
            step, known_node_ids, links_by_id, phys_to_node, tele_to_link
        )
        step_component[step.step_id] = cid
        comp_steps.setdefault(cid, []).append(step)
        comp_meta.setdefault(cid, (cname, ckind))

    # 1. Enriched NodeStatus list (preserves T53 node_of semantics for backwards compatibility)
    node_statuses: list[NodeStatus] = []
    for nid in ordered_instance_nodes:
        mine = [s for s in steps if node_of(s.target, ordered_instance_nodes) == nid]
        # Fall back to component-mapped steps for physical devices whose target is device_id
        effective = mine if mine else comp_steps.get(nid, [])
        cur_stage, cur_op, err, _ = _active_step_focus(effective)
        topo_node = nodes_by_id.get(nid)
        node_statuses.append(
            NodeStatus(
                node=nid,
                state=node_state(effective),
                steps=len(effective),
                succeeded=sum(1 for s in effective if s.status is StepStatus.SUCCEEDED),
                failed=sum(1 for s in effective if s.status.failed),
                current_stage=cur_stage,
                current_operation=cur_op,
                error_code=err,
                node_type=topo_node.type.value if topo_node is not None else None,
                role=topo_node.role.value if topo_node is not None else None,
                plane=topo_node.plane.value if topo_node is not None else None,
            )
        )

    # 2. Full ComponentStatus list: all topology nodes + active links + platform/access/readiness
    components: list[ComponentStatus] = []

    def _make_component(
        *,
        cid: str,
        name: str,
        kind: str,
        bucket: Sequence[StepRecord],
        node_type: str | None = None,
        role: str | None = None,
        plane: str | None = None,
        image: str | None = None,
        definition_id: str | None = None,
        definition_version: str | None = None,
        peers: tuple[str, ...] = (),
    ) -> ComponentStatus:
        succeeded = sum(1 for s in bucket if s.status is StepStatus.SUCCEEDED)
        running = sum(1 for s in bucket if s.status is StepStatus.RUNNING)
        failed = sum(1 for s in bucket if s.status in _FAILED_STATUSES)
        pending = sum(1 for s in bucket if s.status is StepStatus.PENDING)
        total = len(bucket)
        progress = round((succeeded / total) * 100) if total > 0 else 0
        cur_stage, cur_op, err, op_action = _active_step_focus(bucket)
        started_at, updated_at, duration = _span_timing(bucket)
        return ComponentStatus(
            id=cid,
            name=name,
            kind=kind,
            state=node_state(bucket),
            node_type=node_type,
            role=role,
            plane=plane,
            image=image,
            definition_id=definition_id,
            definition_version=definition_version,
            current_stage=cur_stage,
            current_operation=cur_op,
            steps=total,
            succeeded=succeeded,
            running=running,
            failed=failed,
            pending=pending,
            progress_percent=progress,
            started_at=started_at,
            updated_at=updated_at,
            duration_seconds=duration,
            error_code=err,
            operator_action=op_action,
            stages=build_stage_progress(bucket, workflow_kind),
            step_ids=tuple(s.step_id for s in bucket),
            connected_to=peers,
        )

    # All topology nodes (deterministic ID order)
    for nid in sorted(known_node_ids):
        topo_node = nodes_by_id.get(nid)
        bucket = comp_steps.get(nid, [])
        components.append(
            _make_component(
                cid=nid,
                name=(topo_node.label or nid) if topo_node is not None else nid,
                kind="node",
                bucket=bucket,
                node_type=topo_node.type.value if topo_node is not None else None,
                role=topo_node.role.value if topo_node is not None else None,
                plane=topo_node.plane.value if topo_node is not None else None,
                image=_image_summary(topo_node) if topo_node is not None else None,
                definition_id=(
                    topo_node.definition.id
                    if topo_node is not None and topo_node.definition is not None
                    else None
                ),
                definition_version=(
                    topo_node.definition.version
                    if topo_node is not None and topo_node.definition is not None
                    else None
                ),
                peers=connected.get(nid, ()),
            )
        )

    # All non-node components that have steps in this workflow
    extra_ids = [cid for cid in comp_steps if cid not in known_node_ids]
    extra_ids.sort(key=lambda cid: (_COMPONENT_KIND_ORDER.get(comp_meta[cid][1], 99), cid))
    for cid in extra_ids:
        cname, ckind = comp_meta[cid]
        bucket = comp_steps[cid]
        if ckind == "link" and cid in links_by_id:
            lk = links_by_id[cid]
            components.append(
                _make_component(
                    cid=cid,
                    name=cid,
                    kind="link",
                    bucket=bucket,
                    node_type=lk.type.value,
                    plane=lk.plane.value,
                    peers=tuple(sorted({ep.node for ep in lk.endpoints})),
                )
            )
        else:
            components.append(
                _make_component(
                    cid=cid,
                    name=cname,
                    kind=ckind,
                    bucket=bucket,
                )
            )

    # 3. Overall workflow stages
    overall_stages = build_stage_progress(steps, workflow_kind)

    # 4. Enriched StepLine timeline
    timeline = tuple(
        StepLine(
            step_id=s.step_id,
            stage=s.stage,
            operation=s.operation,
            target=s.target,
            status=s.status.value,
            attempts=s.attempts,
            started_at=s.started_at,
            updated_at=s.updated_at,
            error_code=s.error_code,
            family=s.family.value,
            component_id=step_component.get(s.step_id),
            duration_seconds=_step_duration(s),
            operator_action=s.operator_action,
        )
        for s in steps
    )

    return tuple(node_statuses), tuple(components), overall_stages, timeline
