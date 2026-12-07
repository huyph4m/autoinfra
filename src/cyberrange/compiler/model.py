"""Frozen, hashable output models of the compiler (plan §4.3 steps 2, 4, 6; §10.1).

The compiler turns an approved topology revision into:

* an :class:`ExecutionPlan` - a dependency-aware DAG of :class:`PlanStep`, each a single
  normalized adapter command bound to an :class:`~cyberrange.domain.AdapterPin`, with a
  deterministic idempotency key, a timeout, a retry budget and its compensating action
  (plan §4.3 step 4);
* a :class:`TeardownPlan` - the reverse-dependency-order :class:`TeardownStep` DAG that
  stops, collects evidence, detaches, removes workloads and releases networks, in the
  order of §4.3 step 6 / §10.1 step 7;
* a :class:`ConnectivityMatrix` - the expected allowed and prohibited paths used by the
  readiness gate (plan §10.1 step 6);
* a :class:`SitePlacement` - the selected site with per-candidate accept/reject reasons
  and, for a vCenter site, each workload's chosen cluster and datastore.

Everything here is a frozen :class:`~cyberrange.domain.DomainModel`. Two compiles of the
same revision against the same inventory state produce byte-identical plans: the step IDs
and idempotency keys are derived from the revision content (not from a clock or an ID
factory), and the only non-content fields - the plan's own ID, the reservation and
correlation IDs it is bound to, and the compile timestamp - are excluded from the content
hash (:attr:`ExecutionPlan.hash_exclude`).
"""

from __future__ import annotations

import heapq
from enum import StrEnum
from typing import Annotated, Any, ClassVar

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.adapters import AdapterRequest, ConnectionRef, Effect, LifecyclePhase, is_operation
from cyberrange.domain import (
    AdapterPin,
    CorrelationId,
    DomainModel,
    EntryPoint,
    FrozenMap,
    JsonData,
    Name,
    NodeDefinitionPin,
    ReservationId,
    RevisionRef,
    UtcDatetime,
    check_no_secrets,
    prefixed_id,
)
from cyberrange.domain import IdPrefix as _IdPrefix

ScreenedMap = Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)]
"""Immutable JSON-like map screened for secrets and commands (credentials only as
``secret://`` strings)."""

PlanId = prefixed_id(_IdPrefix.EXECUTION_PLAN)
PlanStepId = prefixed_id(_IdPrefix.PLAN_STEP)
TeardownStepId = prefixed_id(_IdPrefix.TEARDOWN_RECORD)

Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
"""A stable snake_case code (a prohibited-path reason, a candidate rejection code)."""

Reason = Annotated[str, StringConstraints(max_length=400)]
PortNumber = Annotated[int, Field(ge=1, le=65535)]


class PlanStage(StrEnum):
    """The provisioning stages, in the dependency order of plan §4.3 step 4.

    reserve -> create segments -> deploy compute -> configure appliances -> attach access
    and tools -> start telemetry -> bootstrap services -> run readiness checks.
    """

    RESERVE = "reserve"
    SEGMENTS = "segments"
    COMPUTE = "compute"
    APPLIANCES = "appliances"
    ACCESS_AND_TOOLS = "access_and_tools"
    TELEMETRY = "telemetry"
    BOOTSTRAP = "bootstrap"
    READINESS = "readiness"

    @property
    def order(self) -> int:
        return list(type(self)).index(self)


class TeardownStage(StrEnum):
    """The teardown stages, in the reverse-dependency order of plan §4.3 step 6 / §10.1
    step 7: stop stimuli -> revoke access -> collect evidence -> detach tools -> remove
    workloads -> release networks and addresses -> revoke secrets -> reconcile."""

    STOP_STIMULI = "stop_stimuli"
    REVOKE_ACCESS = "revoke_access"
    COLLECT_EVIDENCE = "collect_evidence"
    DETACH_TOOLS = "detach_tools"
    REMOVE_WORKLOADS = "remove_workloads"
    RELEASE_NETWORKS = "release_networks"
    REVOKE_SECRETS = "revoke_secrets"
    RECONCILE = "reconcile"

    @property
    def order(self) -> int:
        return list(type(self)).index(self)


class DefinitionBinding(DomainModel):
    """What a plan step realises for a node that pins a node definition (T44).

    ``definition`` is the exact pin (ID, version, digest) the plan was compiled against and
    ``engine``/``entry_point`` the IaC engine descriptor copied from that definition, so a
    plan compiled earlier is unaffected by a later definition version. For a provisioning
    step ``parameters`` are the validated parameter values (schema defaults filled in;
    credentials only as ``secret://`` references) and ``context`` the compiler context
    (``names``, ``attachments``, ``addresses``, ``placement``, ``connection``).
    ``expected_outputs`` are the output names the definition declares (management address,
    console reference, credential references). A teardown step carries the same pin and
    engine - the node is removed by the engine that created it - and no parameters.
    """

    node: Name
    definition: NodeDefinitionPin
    engine: Name
    entry_point: EntryPoint
    parameters: ScreenedMap = Field(default_factory=dict)
    context: ScreenedMap = Field(default_factory=dict)
    expected_outputs: tuple[Name, ...] = ()


class ExpectedNodeResult(DomainModel):
    """The outputs the plan expects from realising one definition-backed node."""

    node: Name
    definition: NodeDefinitionPin
    engine: Name
    outputs: tuple[Name, ...] = ()


class PlanStep(DomainModel):
    """One normalized adapter command in the execution plan.

    ``request`` is exactly what the workflow engine (T13) hands to
    ``adapter.execute(context, request)``: the operation, the logical ``target`` (a
    topology node or link ID, named before the resource exists), the parameters and the
    per-step timeout. ``adapter`` pins the exact adapter version to run it on.
    ``depends_on`` lists the steps that must succeed first; ``compensation`` is the
    normalized operation that undoes this one (``None`` for read/mutate steps that create
    nothing). ``retry_max_attempts``/``retry_backoff_seconds`` come from the adapter's
    capability manifest.
    """

    id: PlanStepId  # type: ignore[valid-type]
    stage: PlanStage
    adapter: AdapterPin
    request: AdapterRequest
    effect: Effect
    phase: LifecyclePhase
    depends_on: tuple[PlanStepId, ...] = ()  # type: ignore[valid-type]
    compensation: str | None = None
    retry_max_attempts: PositiveInt = 1
    retry_backoff_seconds: NonNegativeInt = 0
    summary: Reason = ""
    realisation: DefinitionBinding | None = None
    """Set for the step that creates (or, in teardown, removes) a definition-backed node."""
    connections: FrozenMap[Name, ConnectionRef] = Field(default_factory=dict)
    """Connection references carried by this step into ``WorkloadContext.connections``."""

    @model_validator(mode="after")
    def _check(self) -> PlanStep:
        if self.compensation is not None and not is_operation(self.compensation):
            raise PydanticCustomError(
                "unknown_compensation", "compensation is not a normalized operation"
            )
        if self.id in self.depends_on:
            raise PydanticCustomError("self_dependency", "a step cannot depend on itself")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise PydanticCustomError("duplicate_dependency", "a dependency is listed twice")
        return self

    @property
    def operation(self) -> str:
        return self.request.operation

    @property
    def target(self) -> str | None:
        return self.request.target

    @property
    def idempotency_key(self) -> str:
        return self.request.idempotency_key

    @property
    def timeout_seconds(self) -> int | None:
        return self.request.timeout_seconds


class TeardownStep(PlanStep):
    """One teardown command. Same shape as a :class:`PlanStep` but tagged with a
    :class:`TeardownStage`; teardown steps are the compensations, so they carry no further
    ``compensation`` of their own."""

    id: TeardownStepId  # type: ignore[valid-type,assignment]
    stage: TeardownStage  # type: ignore[assignment]
    depends_on: tuple[TeardownStepId, ...] = ()  # type: ignore[valid-type,assignment]
    compensation: None = None  # type: ignore[assignment]


def _acyclic(steps: tuple[PlanStep, ...] | tuple[TeardownStep, ...]) -> None:
    """Raise unless ``steps`` form a DAG whose every dependency precedes its dependent (by
    stage order) and resolves to a real step."""
    ids = {s.id for s in steps}
    if len(ids) != len(steps):
        raise PydanticCustomError("duplicate_step_id", "plan step ids must be unique")
    stage_of = {s.id: s.stage.order for s in steps}
    for step in steps:
        for dep in step.depends_on:
            if dep not in ids:
                raise PydanticCustomError(
                    "dangling_dependency",
                    "step {step} depends on unknown step {dep}",
                    {"step": step.id, "dep": dep},
                )
            if stage_of[dep] > stage_of[step.id]:
                raise PydanticCustomError(
                    "stage_inversion",
                    "step {step} depends on {dep} from a later stage",
                    {"step": step.id, "dep": dep},
                )
    indegree = {s.id: len(s.depends_on) for s in steps}
    dependents: dict[str, list[str]] = {s.id: [] for s in steps}
    for step in steps:
        for dep in step.depends_on:
            dependents[dep].append(step.id)
    ready = sorted(sid for sid, d in indegree.items() if d == 0)
    seen = 0
    while ready:
        current = ready.pop()
        seen += 1
        for nxt in dependents[current]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
        ready.sort()
    if seen != len(steps):
        raise PydanticCustomError("dependency_cycle", "plan steps contain a dependency cycle")


def topological_order(
    steps: tuple[PlanStep, ...] | tuple[TeardownStep, ...],
) -> tuple[PlanStep, ...] | tuple[TeardownStep, ...]:
    """A deterministic topological order: every dependency before its dependent, ties
    broken by ``(stage order, id)`` so the same steps always store in the same order."""
    by_id = {s.id: s for s in steps}
    indegree = {s.id: len(s.depends_on) for s in steps}
    dependents: dict[str, list[str]] = {s.id: [] for s in steps}
    for step in steps:
        for dep in step.depends_on:
            dependents[dep].append(step.id)
    heap: list[tuple[int, str]] = [
        (by_id[sid].stage.order, sid) for sid, d in indegree.items() if d == 0
    ]
    heapq.heapify(heap)
    ordered: list[Any] = []
    while heap:
        _, sid = heapq.heappop(heap)
        ordered.append(by_id[sid])
        for nxt in dependents[sid]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                heapq.heappush(heap, (by_id[nxt].stage.order, nxt))
    return tuple(ordered)


class WorkloadPlacement(DomainModel):
    """Where one compute workload is placed (vCenter sites only)."""

    node: Name
    cluster: Name | None = None
    datastore: Name | None = None


class SiteCandidate(DomainModel):
    """One site that was considered, with why it was accepted or rejected."""

    site: Name
    accepted: bool
    reasons: tuple[Reason, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> SiteCandidate:
        if not self.accepted and not self.reasons:
            raise PydanticCustomError(
                "reason_required", "a rejected candidate must give at least one reason"
            )
        return self


class SitePlacement(DomainModel):
    """The selected site, the candidates considered, and per-workload placement."""

    site: Name
    provider: Name
    candidates: tuple[SiteCandidate, ...] = Field(min_length=1)
    workloads: tuple[WorkloadPlacement, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> SitePlacement:
        chosen = [c for c in self.candidates if c.site == self.site]
        if not chosen or not chosen[0].accepted:
            raise PydanticCustomError(
                "placement_mismatch", "the selected site must be an accepted candidate"
            )
        return self


class AllowedPath(DomainModel):
    """A declared flow that provisioning must make reachable (and the readiness gate
    verifies), crossing its required inspection point."""

    flow: Name
    source: Name
    target: Name
    inspection: Name | None = None
    protocol: str = "any"
    ports: tuple[PortNumber, ...] = ()


class ProhibitedPath(DomainModel):
    """A path the readiness gate must prove does NOT forward traffic.

    ``reason`` says why: ``cross_zone`` (the endpoints are in different security planes),
    ``collector_no_forward`` or ``oob_no_forward`` (two lab-data hosts on opposite sides of
    an inspection node must not reach each other through the evidence collector or the
    out-of-band management network - the T04 validator deliberately does not flag these
    shared out-of-band paths, so readiness must)."""

    source: Name
    target: Name
    reason: Code
    via: Name | None = None


class ConnectivityMatrix(DomainModel):
    """Expected allowed and prohibited paths for the readiness gate (plan §10.1 step 6)."""

    allowed: tuple[AllowedPath, ...] = ()
    prohibited: tuple[ProhibitedPath, ...] = ()


class TeardownPlan(DomainModel):
    """The reverse-dependency-order teardown DAG (plan §4.3 step 6 / §10.1 step 7).

    ``reservation_id`` is released by the workflow engine after the ``release_networks``
    stage to return IP space, VLANs, VRFs and DNS names to their pools (those allocations
    have no adapter command; releasing the reservation frees them, T05)."""

    reservation_id: ReservationId
    steps: tuple[TeardownStep, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> TeardownPlan:
        _acyclic(self.steps)
        if self.steps and self.steps != topological_order(self.steps):
            raise PydanticCustomError(
                "teardown_unordered", "teardown steps must be in topological (stage, id) order"
            )
        return self

    def steps_in_stage(self, stage: TeardownStage) -> tuple[TeardownStep, ...]:
        return tuple(s for s in self.steps if s.stage is stage)


class ExecutionPlan(DomainModel):
    """A dependency-aware provisioning plan for one approved revision (plan §4.3 step 4).

    The plan is a DAG of :class:`PlanStep`. ``source_revision`` pins the revision (its
    number and content hash); ``adapters`` are the exact adapter versions the steps bind
    to. Two compiles of the same revision against the same inventory state have the same
    :meth:`compute_hash`: ``id``, ``reservation_id``, ``correlation_id`` and
    ``compiled_at`` are the only non-deterministic fields and are excluded from the hash.
    """

    hash_exclude: ClassVar[frozenset[str]] = frozenset(
        {"id", "reservation_id", "correlation_id", "compiled_at"}
    )

    id: PlanId  # type: ignore[valid-type]
    source_revision: RevisionRef
    tenant: Name
    site: Name
    provider: Name
    reservation_id: ReservationId
    correlation_id: CorrelationId
    placement: SitePlacement
    adapters: tuple[AdapterPin, ...]
    steps: tuple[PlanStep, ...] = Field(min_length=1)
    teardown: TeardownPlan
    connectivity: ConnectivityMatrix
    compiled_at: UtcDatetime
    expected_results: tuple[ExpectedNodeResult, ...] = ()
    """Declared outputs of every definition-backed node, sorted by node (T44)."""
    connections: FrozenMap[Name, ConnectionRef] = Field(default_factory=dict)
    """Scenario/instance connection references carried into ``WorkloadContext.connections``."""

    @model_validator(mode="after")
    def _check(self) -> ExecutionPlan:
        _acyclic(self.steps)
        if self.steps != topological_order(self.steps):
            raise PydanticCustomError(
                "steps_unordered", "steps must be in topological (stage, id) order"
            )
        known = {p.manifest_hash for p in self.adapters}
        for step in self.steps:
            if step.adapter.manifest_hash not in known:
                raise PydanticCustomError(
                    "unlisted_adapter", "a step binds an adapter not listed in the plan"
                )
        return self

    def step(self, step_id: str) -> PlanStep:
        for step in self.steps:
            if step.id == step_id:
                return step
        raise PydanticCustomError("no_step", "no such plan step")

    def steps_in_stage(self, stage: PlanStage) -> tuple[PlanStep, ...]:
        return tuple(s for s in self.steps if s.stage is stage)

    @property
    def idempotency_keys(self) -> tuple[str, ...]:
        return tuple(s.idempotency_key for s in self.steps)
