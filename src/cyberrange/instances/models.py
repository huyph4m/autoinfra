"""Instance records (task T53; vocabulary: an *instance* is one provisioned copy of an approved
scenario revision for an owner and a time window: a reservation plus a range).

The :class:`Instance` is the platform's own record *around* the reservation and the range,
which stay the source of truth for the window and the lifecycle state. It holds what neither
knows: which scenario and revision it was launched from, the launch parameters, who it is
shared with, the policy decision that approved it, and expiry-warning bookkeeping. The state an
instance shows is always derived from the range (``launching`` before one exists), so an
instance torn down through another route still reads ``archived``.

Nothing here can carry a secret: variables go through the same screens as topology variables
(credential-named keys need a ``secret://`` reference), and events hold identifiers, states and
counters only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator

from cyberrange.domain import (
    ConfigMap,
    ContentHash,
    DomainModel,
    FrozenMap,
    InstanceId,
    JsonData,
    Name,
    RevisionId,
    ScenarioId,
    Text,
    UtcDatetime,
)

MAX_SHARED_USERS = 100
LAUNCHING = "launching"
"""The state of an instance whose range does not exist yet."""
ARCHIVED = "archived"
"""The terminal state: torn down (or never provisioned and released); nothing remains."""


class NodeState(StrEnum):
    """Per-node progress of the workflow that is running or ran last."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Instance(DomainModel):
    id: InstanceId
    tenant: Name
    project: Name | None = None
    owner: Name
    created_by: Name
    created_at: UtcDatetime
    updated_at: UtcDatetime
    scenario_id: ScenarioId
    revision_id: RevisionId
    topology_hash: ContentHash
    title: Annotated[str, Field(min_length=1, max_length=200)]
    nodes: tuple[Name, ...] = ()
    """Node IDs of the launched revision (what the per-node status is reported over)."""
    variables: ConfigMap = Field(default_factory=dict)
    connection: str | None = None
    """The saved connection the launch targeted (an integration ID), if any."""
    reservation_id: Annotated[str, Field(pattern=r"^res_[A-Za-z0-9]{1,64}$")]
    range_id: Annotated[str, Field(pattern=r"^rng_[A-Za-z0-9]{1,64}$")] | None = None
    range_state: Name | None = None
    """Latest observed range lifecycle state (maintained by the workflow observer and service
    operations so bulk listings never need N per-range transition reads)."""
    idempotency_key: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    request_hash: ContentHash
    plan_hash: ContentHash | None = None
    """Canonical hash of the compiled plan bound at launch; the plan is re-verified against it
    (and the tenant, reservation and revision) before provisioning."""
    approval_rules: tuple[Name, ...] = ()
    """Rule IDs of the launch decision (``launch.auto_approve.standard_training`` ...)."""
    warnings: tuple[Text, ...] = ()
    """Pre-flight warnings the launch went ahead with (degraded integration)."""
    shared_with: tuple[Name, ...] = ()
    warned_for_end: UtcDatetime | None = None
    """The window end an expiry warning was already emitted for (an extension resets it)."""
    archived_at: UtcDatetime | None = None

    @field_validator("nodes")
    @classmethod
    def _nodes(cls, nodes: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(nodes)))

    @field_validator("shared_with")
    @classmethod
    def _shared(cls, users: tuple[str, ...]) -> tuple[str, ...]:
        unique = tuple(sorted(set(users)))
        if len(unique) > MAX_SHARED_USERS:
            raise ValueError(f"at most {MAX_SHARED_USERS} users")
        return unique


class EventKind(StrEnum):
    LAUNCH = "launch"
    STATE = "state"
    NODE = "node"
    STEP = "step"
    OPERATION = "operation"
    EXPIRY = "expiry"
    SHARING = "sharing"
    ACCESS = "access"


class InstanceEvent(DomainModel):
    """One change, as delivered on the status stream. ``seq`` is per instance, from 1."""

    instance_id: InstanceId
    seq: PositiveInt
    at: UtcDatetime
    kind: EventKind
    name: Name
    data: FrozenMap[str, JsonData] = Field(default_factory=dict)


# ------------------------------------------------------------------------- read models


@dataclass(frozen=True)
class StepLine:
    """One workflow step as the timeline shows it."""

    step_id: str
    stage: str
    operation: str
    target: str | None
    status: str
    attempts: int
    started_at: datetime | None
    updated_at: datetime | None
    error_code: str | None = None
    family: str | None = None
    component_id: str | None = None
    duration_seconds: float | None = None
    operator_action: str | None = None


@dataclass(frozen=True)
class StageProgress:
    """Ordered progress summary for one workflow stage (overall or per component)."""

    stage: str
    order: int
    status: str
    steps: int
    succeeded: int
    running: int
    failed: int
    pending: int
    started_at: datetime | None = None
    updated_at: datetime | None = None
    duration_seconds: float | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ComponentStatus:
    """Detailed status and per-stage progress of one component in the provisioning topology."""

    id: str
    name: str
    kind: str
    state: NodeState
    node_type: str | None = None
    role: str | None = None
    plane: str | None = None
    image: str | None = None
    definition_id: str | None = None
    definition_version: str | None = None
    current_stage: str | None = None
    current_operation: str | None = None
    steps: int = 0
    succeeded: int = 0
    running: int = 0
    failed: int = 0
    pending: int = 0
    progress_percent: int = 0
    started_at: datetime | None = None
    updated_at: datetime | None = None
    duration_seconds: float | None = None
    error_code: str | None = None
    operator_action: str | None = None
    stages: tuple[StageProgress, ...] = ()
    step_ids: tuple[str, ...] = ()
    connected_to: tuple[str, ...] = ()


@dataclass(frozen=True)
class NodeStatus:
    node: str
    state: NodeState
    steps: int
    succeeded: int
    failed: int
    current_stage: str | None = None
    current_operation: str | None = None
    error_code: str | None = None
    node_type: str | None = None
    role: str | None = None
    plane: str | None = None


@dataclass(frozen=True)
class WorkflowRef:
    id: str
    kind: str
    status: str


@dataclass(frozen=True)
class InstanceStatus:
    instance_id: str
    state: str
    window_start: datetime | None
    window_end: datetime | None
    nodes: tuple[NodeStatus, ...]
    timeline: tuple[StepLine, ...]
    workflow: WorkflowRef | None
    operation_in_progress: str | None = None
    stages: tuple[StageProgress, ...] = ()
    components: tuple[ComponentStatus, ...] = ()


@dataclass(frozen=True)
class Execution:
    """One entry of the executions history: a provision, an operation or a teardown."""

    id: str
    kind: str
    status: str
    outcome: str
    actor: str
    started_at: datetime
    finished_at: datetime | None
    duration_seconds: float | None
    steps: int
    error_code: str | None = None
    parameters: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class InstanceSummary:
    """An instance with its derived state and window (what lists show)."""

    instance: Instance
    state: str
    window_start: datetime | None
    window_end: datetime | None
    expires_at: datetime | None
    extensions: NonNegativeInt = 0
