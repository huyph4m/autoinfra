"""The instance service (task T53; plan §4.3, §10.2; decisions D14, D15).

An instance is one provisioned copy of an approved scenario revision for an owner and a time
window: a reservation plus a range, built on the existing compiler, reservation, workflow and
access services. This service adds what none of them has: the launch (rights, pre-flight,
policy decision, compile, approval by rule, provision), the instance record and its derived
state, day-two operations, per-node status and a change stream, an executions history, access
details, sharing, expiry warnings and the expiry sweep.

Safety properties
    * A launch is refused **before any allocation** when the scenario revision is not approved,
      the caller lacks the scenario ``use`` right, an integration it depends on is not shown to
      be available (fail closed), or the policy denies it. The reservation service's own tenant
      and project quota check runs before the compiler allocates anything; the role limit is
      checked on the compiled request and a refusal there releases what the compile reserved.
    * Teardown, cancel and clean-up act only on what the range's receipts and the reservation
      record (invariant 3), revoke access before addresses are released (invariant 7; the
      lifecycle does it, and the cancel path below does it explicitly), and are refused while a
      run on the instance is open (invariant 5: evidence is never cut off by a teardown).
    * Every operation is idempotent per key: a repeat returns the first operation and starts no
      second workflow (invariant 4). The launch key also identifies the reservation.
    * Reads are tenant-scoped; another tenant's instance is the single
      :class:`InstanceNotFoundError` (invariant 16). Nothing returned carries a secret: access
      details hold public keys and ``secret://`` references only (invariant 13).

Seams
    ``provisioner`` runs the provision workflow (default: the range lifecycle service). A later
    task that routes definition nodes through the IaC runner replaces it without touching the
    launch. ``runs`` answers which runs on a reservation are still open; ``plans`` keeps the
    compiled plan between launch and provision.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, ClassVar, Protocol, runtime_checkable

from cyberrange.access import AccessGrant, AccessService
from cyberrange.compiler import ExecutionPlan, TopologyCompiler
from cyberrange.connections import ConnectionUsage
from cyberrange.domain import (
    AccessGrantSpec,
    ApprovalStatus,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConfigMap,
    CyberRangeError,
    DomainModel,
    DomainValidationError,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    NotFoundError,
    PlatformRole,
    PolicyDeniedError,
    Principal,
    QuotaRequest,
    RangeState,
    SecretRef,
    TimeWindow,
    Topology,
    canonical_hash,
    derive_key,
    ensure_utc,
)
from cyberrange.instances.errors import (
    ConfirmationRequiredError,
    InstanceBusyError,
    InstanceNotFoundError,
    InstanceStateError,
    LaunchRefusedError,
    LaunchVariablesError,
)
from cyberrange.instances.launch import APPROVAL_ACTOR, LaunchGate, preflight
from cyberrange.instances.models import (
    ARCHIVED,
    LAUNCHING,
    EventKind,
    Execution,
    Instance,
    InstanceEvent,
    InstanceStatus,
    InstanceSummary,
    NodeStatus,
    StepLine,
    WorkflowRef,
)
from cyberrange.instances.observer import node_of, node_state
from cyberrange.instances.store import InstanceStore
from cyberrange.integrations import IntegrationHealthService
from cyberrange.inventory import (
    AllocationService,
    ReservationRecord,
    ReservationService,
    ReservationState,
)
from cyberrange.policy import Action, PolicyEngine, ResourceContext
from cyberrange.scenarios import Caller, InstanceRef, ScenarioService
from cyberrange.topology import RevisionService
from cyberrange.workflow import (
    OperationRecord,
    OperationResult,
    ProvisionResult,
    RangeLifecycleService,
    RangeRecord,
    StepRecord,
    TeardownResult,
    WorkflowKind,
    WorkflowRecord,
    WorkflowStatus,
    WorkflowStore,
)

LOG = logging.getLogger("cyberrange.instances")

SYSTEM_ACTOR = "system.instances"
_TERMINAL_WORKFLOW = frozenset(
    {WorkflowStatus.SUCCEEDED, WorkflowStatus.COMPENSATED, WorkflowStatus.STOPPED}
)
_EXPIRING_STATES = frozenset({RangeState.ACTIVE, RangeState.SUSPENDED, RangeState.EXPIRING})
_CONSOLE_KINDS = frozenset({"vm", "container", "endpoint"})


# --------------------------------------------------------------------------------- ports


@runtime_checkable
class Provisioner(Protocol):
    """Runs the provision workflow of a compiled plan (the seam for the IaC runner)."""

    def provision(
        self, plan: ExecutionPlan, *, actor: str, idempotency_key: str | None = None
    ) -> ProvisionResult: ...


@runtime_checkable
class PlanStore(Protocol):
    """Keeps the compiled plan between the launch and the provision."""

    def put(self, plan: ExecutionPlan) -> None: ...

    def get(self, reservation_id: str) -> ExecutionPlan | None: ...

    def delete(self, reservation_id: str) -> None:
        """Forget the plan (idempotent): called once the instance is archived."""
        ...


@runtime_checkable
class RunGuard(Protocol):
    def open_runs(self, tenant: str, reservation_id: str) -> tuple[str, ...]:
        """IDs of runs on the reservation that are not closed (their evidence is still being
        produced)."""
        ...


class NoRuns:
    def open_runs(self, tenant: str, reservation_id: str) -> tuple[str, ...]:
        return ()


class InMemoryPlanStore:
    def __init__(self) -> None:
        self._plans: dict[str, ExecutionPlan] = {}

    def put(self, plan: ExecutionPlan) -> None:
        self._plans[plan.reservation_id] = plan

    def get(self, reservation_id: str) -> ExecutionPlan | None:
        return self._plans.get(reservation_id)

    def delete(self, reservation_id: str) -> None:
        self._plans.pop(reservation_id, None)


@runtime_checkable
class MemberDirectory(Protocol):
    def is_member(self, user_id: str, tenant: str) -> bool: ...


# ------------------------------------------------------------------------------ requests


@dataclass(frozen=True)
class LaunchRequest:
    scenario_id: str
    window: TimeWindow
    revision_id: str | None = None
    variables: Mapping[str, Any] = field(default_factory=dict)
    connection: str | None = None
    project: str | None = None
    grantees: tuple[AccessGrantSpec, ...] = ()
    title: str | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class LaunchTicket:
    """An accepted launch: the instance exists, its reservation is approved and held, and
    nothing is provisioned yet (:meth:`InstanceService.run_launch` does that)."""

    instance: Instance
    replayed: bool = False


@dataclass(frozen=True)
class GrantDetail:
    id: str
    identity: str
    role: str
    protocol: str
    status: str
    targets: tuple[str, ...]
    routes: tuple[tuple[str, str], ...]
    client_address: str
    public_key: str
    credential_refs: tuple[tuple[str, str], ...]
    issued_at: datetime
    expires_at: datetime
    open_sessions: int


@dataclass(frozen=True)
class ConsoleRef:
    node: str
    reference: str


@dataclass(frozen=True)
class AddressDetail:
    kind: str
    purpose: str
    value: str
    plane: str | None


@dataclass(frozen=True)
class AccessDetails:
    instance_id: str
    state: str
    expires_at: datetime | None
    grants: tuple[GrantDetail, ...]
    jump_hosts: tuple[str, ...]
    addresses: tuple[AddressDetail, ...]
    consoles: tuple[ConsoleRef, ...]


@dataclass(frozen=True)
class SweepReport:
    warned: tuple[str, ...] = ()
    torn_down: tuple[str, ...] = ()
    expiring: tuple[str, ...] = ()


class _Variables(DomainModel):
    values: ConfigMap


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, SecretRef):
        return "secret"
    return "list"


class DefaultProvisioner:
    """The range lifecycle service as the provisioner."""

    def __init__(self, lifecycle: RangeLifecycleService) -> None:
        self._lifecycle = lifecycle

    def provision(
        self, plan: ExecutionPlan, *, actor: str, idempotency_key: str | None = None
    ) -> ProvisionResult:
        return self._lifecycle.provision(plan, actor=actor, idempotency_key=idempotency_key)


# ------------------------------------------------------------------------------ service


class InstanceService:
    def __init__(
        self,
        *,
        store: InstanceStore,
        scenarios: ScenarioService,
        revisions: RevisionService,
        compiler: TopologyCompiler,
        reservations: ReservationService,
        allocations: AllocationService,
        lifecycle: RangeLifecycleService,
        workflow: WorkflowStore,
        access: AccessService,
        integrations: IntegrationHealthService,
        gate: LaunchGate,
        plans: PlanStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        runs: RunGuard | None = None,
        provisioner: Provisioner | None = None,
        expiry: Any = None,
    ) -> None:
        self._store = store
        self._scenarios = scenarios
        self._revisions = revisions
        self._compiler = compiler
        self._reservations = reservations
        self._allocations = allocations
        self._lifecycle = lifecycle
        self._workflow = workflow
        self._access = access
        self._integrations = integrations
        self._gate = gate
        self._plans = plans
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._runs: RunGuard = runs or NoRuns()
        self._provisioner: Provisioner = provisioner or DefaultProvisioner(lifecycle)
        self._expiry = expiry

    # ================================================================== lookups

    def _get(self, tenant: str, instance_id: str) -> Instance:
        """The instance of ``tenant``; another tenant's is exactly a missing one."""
        try:
            found = self._store.get(instance_id)
        except InstanceNotFoundError:
            raise InstanceNotFoundError("instance not found", details={}) from None
        if found.tenant != tenant:
            raise InstanceNotFoundError("instance not found", details={})
        return found

    def get(self, tenant: str, instance_id: str) -> InstanceSummary:
        return self._summary(self._get(tenant, instance_id))

    def record(self, tenant: str, instance_id: str) -> Instance:
        return self._get(tenant, instance_id)

    def reservation_of(self, instance: Instance) -> ReservationRecord:
        return self._reservations.get(instance.reservation_id)

    def _range(self, instance: Instance) -> RangeRecord | None:
        if instance.range_id is not None:
            return self._workflow.get_range(instance.range_id)
        for record in self._workflow.list_ranges():
            if record.reservation_id == instance.reservation_id:
                self._bind_range(instance, record.id)
                return record
        return None

    def _bind_range(
        self, instance: Instance, range_id: str, *, range_state: str | None = None
    ) -> Instance:
        wanted_state = range_state if range_state is not None else instance.range_state
        if instance.range_id == range_id and instance.range_state == wanted_state:
            return instance
        updated = instance.evolve(
            range_id=range_id, range_state=wanted_state, updated_at=self._clock.now()
        )
        self._store.update(updated)
        return updated

    def range_id_of(self, instance: Instance) -> str | None:
        record = self._range(instance)
        return None if record is None else record.id

    def state_of(self, instance: Instance) -> str:
        """The instance's state: the range's, ``launching`` before one exists, and
        ``archived`` when the reservation is gone and no range was ever created."""
        record = self._range(instance)
        if record is None:
            held = self._reservations.get(instance.reservation_id).state
            return LAUNCHING if held is ReservationState.HELD else ARCHIVED
        state = self._lifecycle.range_state(record.id).value
        if instance.range_id != record.id or instance.range_state != state:
            self._bind_range(self._store.get(instance.id), record.id, range_state=state)
        return state

    def _summary(self, instance: Instance) -> InstanceSummary:
        reservation = self._reservations.get(instance.reservation_id)
        window = reservation.reservation.window
        return InstanceSummary(
            instance=instance,
            state=self.state_of(instance),
            window_start=window.start,
            window_end=window.end,
            expires_at=reservation.reservation.expires_at,
            extensions=reservation.extensions,
        )

    def _batch_summaries(
        self, instances: Sequence[Instance], *, tenant: str | None
    ) -> list[tuple[InstanceSummary, ReservationRecord]]:
        """Resolve summaries for ``instances`` in a fixed budget of store calls (1 reservation
        list + 1 range list), independent of ``len(instances)``."""
        if not instances:
            return []
        reservations = {r.id: r for r in self._reservations.list(tenant=tenant)}
        ranges = {
            r.reservation_id: r
            for r in self._workflow.list_ranges()
            if tenant is None or r.tenant == tenant
        }
        out: list[tuple[InstanceSummary, ReservationRecord]] = []
        for instance in instances:
            reservation = reservations.get(instance.reservation_id)
            if reservation is None:
                reservation = self._reservations.get(instance.reservation_id)
            range_rec = ranges.get(instance.reservation_id)
            if range_rec is None:
                state = LAUNCHING if reservation.state is ReservationState.HELD else ARCHIVED
            elif instance.range_state is not None and instance.range_id == range_rec.id:
                state = instance.range_state
            else:
                state = self._lifecycle.range_state(range_rec.id).value
                instance = self._bind_range(instance, range_rec.id, range_state=state)
            window = reservation.reservation.window
            out.append(
                (
                    InstanceSummary(
                        instance=instance,
                        state=state,
                        window_start=window.start,
                        window_end=window.end,
                        expires_at=reservation.reservation.expires_at,
                        extensions=reservation.extensions,
                    ),
                    reservation,
                )
            )
        return out

    def list_instances(
        self,
        tenant: str,
        *,
        state: str | None = None,
        owner: str | None = None,
        scenario_id: str | None = None,
        expiring_within: timedelta | None = None,
    ) -> tuple[InstanceSummary, ...]:
        """The tenant's instances, filtered. ``expiring_within`` keeps instances that are not
        archived and whose expiry (window end plus grace) is at most that far ahead,
        including ones already past it."""
        now = self._clock.now()
        candidates = [
            i
            for i in self._store.list(tenant=tenant, scenario_id=scenario_id)
            if owner is None or i.owner == owner
        ]
        found: list[InstanceSummary] = []
        for summary, _ in self._batch_summaries(candidates, tenant=tenant):
            if state is not None and summary.state != state:
                continue
            if expiring_within is not None and (
                summary.state == ARCHIVED
                or summary.expires_at is None
                or summary.expires_at - now > expiring_within
            ):
                continue
            found.append(summary)
        return tuple(found)

    def list_visible(
        self,
        principal: Principal,
        policy: PolicyEngine,
        *,
        tenant: str | None = None,
    ) -> tuple[InstanceSummary, ...]:
        """Every instance visible to ``principal`` (for ``tenant``, or across all tenants when
        ``tenant`` is ``None`` and ``principal`` is a platform administrator), resolved in a
        constant number of store calls regardless of instance count."""
        is_platform_admin = PlatformRole.PLATFORM_ADMIN.value in principal.roles
        if tenant is None and not is_platform_admin:
            tenant = principal.tenant
        if not is_platform_admin and tenant != principal.tenant:
            return ()
        instances = self._store.all() if tenant is None else self._store.list(tenant=tenant)
        now = self._clock.now()
        visible: list[InstanceSummary] = []
        for summary, reservation in self._batch_summaries(instances, tenant=tenant):
            inst = summary.instance
            if is_platform_admin or principal.id == inst.owner or principal.id in inst.shared_with:
                visible.append(summary)
                continue
            context = ResourceContext(
                tenant=inst.tenant,
                resource_type="instance",
                resource_id=inst.id[:200],
                reservation=reservation.reservation,
                reservation_state=reservation.state.value,
            )
            if policy.authorize(principal, Action.RANGE_VIEW, context, at=now).allowed:
                visible.append(summary)
        return tuple(visible)

    def known_tenants(self) -> tuple[str, ...]:
        """Distinct tenant identifiers that own at least one instance, sorted."""
        return tuple(sorted({i.tenant for i in self._store.all()}))

    def audit_denied_view(self, tenant: str, instance_id: str, *, actor: str) -> None:
        """Audit a denied read when a same-tenant caller lacks view rights on an existing
        instance (callers still receive the uniform ``instance_not_found`` 404)."""
        instance = self._get(tenant, instance_id)
        self._emit(
            "instance.access_denied",
            actor=actor,
            tenant=tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            outcome=AuditOutcome.DENIED,
            details={"reason": "not_visible"},
        )

    def unarchived(self, scenario_id: str, *, tenant: str) -> tuple[InstanceRef, ...]:
        """``InstanceLookup`` for the scenario service: instances of the scenario that are not
        archived, whatever route ended or advanced them."""
        refs = []
        for instance in self._store.list(tenant=tenant, scenario_id=scenario_id):
            state = self.state_of(instance)
            if state != ARCHIVED:
                refs.append(InstanceRef(id=instance.id, state=state))
        return tuple(refs)

    def connection_usages(self, connection_id: str) -> Iterable[ConnectionUsage]:
        """``UsageIndex`` provider for the connection service: live instances launched on it
        (a connection in use cannot be deleted)."""
        found = []
        for tenant in sorted({i.tenant for i in self._store.all()}):
            for instance in self._store.list(tenant=tenant):
                if instance.connection == connection_id and self.state_of(instance) != ARCHIVED:
                    found.append(
                        ConnectionUsage(
                            kind="instance",
                            id=instance.id,
                            name=instance.title,
                            tenant=instance.tenant,
                        )
                    )
        return found

    # ================================================================== audit and events

    def _correlation(self, instance: Instance) -> str:
        try:
            return self._reservations.get(instance.reservation_id).reservation.correlation_id
        except CyberRangeError:
            return self._ids.new_id(IdPrefix.CORRELATION)

    def _emit(
        self,
        action: str,
        *,
        actor: str,
        tenant: str,
        subject_id: str,
        correlation_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
        subject_type: str = "instance",
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type=subject_type,
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )

    def _event(
        self, instance: Instance, kind: EventKind, name: str, data: dict[str, Any] | None = None
    ) -> InstanceEvent:
        return self._store.append_event(
            instance.id, at=self._clock.now(), kind=kind, name=name, data=data
        )

    def events(
        self, tenant: str, instance_id: str, *, after: int = 0, limit: int = 500
    ) -> tuple[InstanceEvent, ...]:
        """The change stream: events after ``after`` (a client resumes from the last ``seq``
        it saw), in order."""
        instance = self._get(tenant, instance_id)
        return self._store.events(instance.id, after=max(0, after), limit=min(max(1, limit), 1000))

    # ================================================================== launch

    def launch(self, principal: Principal, request: LaunchRequest) -> LaunchTicket:
        """Accept a launch: check, decide, compile, approve by rule. Nothing is provisioned.

        Raises before any allocation for an unapproved or invisible scenario, a missing ``use``
        right, variables the scenario does not declare, an unavailable integration, or a policy
        denial; the refusal is audited with its reason."""
        tenant = principal.tenant
        correlation = self._ids.new_id(IdPrefix.CORRELATION)
        try:
            return self._launch(principal, request, correlation)
        except CyberRangeError as exc:
            self._emit(
                "instance.launch",
                actor=principal.id,
                tenant=tenant,
                subject_id=request.scenario_id,
                subject_type="scenario",
                correlation_id=correlation,
                outcome=AuditOutcome.DENIED
                if isinstance(exc, PolicyDeniedError)
                else AuditOutcome.FAILURE,
                details={"error": exc.code},
            )
            raise

    def _launch(
        self, principal: Principal, request: LaunchRequest, correlation: str
    ) -> LaunchTicket:
        tenant, owner = principal.tenant, principal.id
        caller = Caller.of(principal)
        key = request.idempotency_key
        request_hash = canonical_hash(
            {
                "scenario_id": request.scenario_id,
                "revision_id": request.revision_id,
                "window": [request.window.start.isoformat(), request.window.end.isoformat()],
                "variables": dict(request.variables),
                "connection": request.connection,
                "project": request.project,
                "grantees": list(request.grantees),
            }
        )
        if key is not None:
            first = self._store.find_by_key(tenant=tenant, owner=owner, key=key)
            if first is not None:
                if first.request_hash != request_hash:
                    raise IdempotencyConflictError(
                        "the idempotency key was already used for a different launch",
                        details={"instance_id": first.id},
                    )
                return LaunchTicket(first, replayed=True)

        # 1. rights and content: only an approved revision, only with the scenario use right
        revision = self._scenarios.approved_revision(
            caller, request.scenario_id, request.revision_id
        )
        scenario = self._scenarios.get(caller, request.scenario_id).scenario
        variables = self._variables(revision.topology, request.variables)

        # 2. pre-flight: what the launch depends on must be shown available (fail closed)
        warnings = preflight(self._integrations, tenant=tenant, connection=request.connection)

        # 3. the policy decision, before anything is allocated
        instance_id = self._ids.new_id(IdPrefix.INSTANCE)
        now = self._clock.now()
        decision = self._gate.decide(
            principal,
            instance_id=instance_id,
            topology_hash=revision.content_hash,
            requested=_ZERO_QUOTA,
            project=request.project,
            at=now,
        )
        self._require_allowed(decision, principal, correlation, instance_id)

        # 4. compile (reserves and allocates; the reservation service checks the tenant and
        #    project quota before it allocates anything)
        result = self._compiler.compile(
            revision,
            window=request.window,
            actor=owner,
            owner=owner,
            project=request.project,
            idempotency_key=derive_key("instance", tenant, owner, key) if key else None,
            access_grants=request.grantees,
            expiry=self._expiry,
            connection=request.connection,
        )
        reservation = result.reservation
        try:
            # 5. the role limit on what was actually compiled; a refusal releases the hold
            final = self._gate.decide(
                principal,
                instance_id=instance_id,
                topology_hash=revision.content_hash,
                requested=reservation.reservation.quota,
                project=request.project,
                at=self._clock.now(),
            )
            self._require_allowed(final, principal, correlation, instance_id)
            # 6. approve by rule (recorded), keep the plan, record the instance
            if reservation.reservation.approval_status is ApprovalStatus.PENDING:
                self._reservations.approve(reservation.id, actor=APPROVAL_ACTOR)
            self._plans.put(result.plan)
            instance = Instance(
                id=instance_id,
                tenant=tenant,
                project=request.project,
                owner=owner,
                created_by=owner,
                created_at=now,
                updated_at=now,
                scenario_id=scenario.id,
                revision_id=revision.id,
                topology_hash=revision.content_hash,
                title=(request.title or scenario.title)[:200],
                nodes=tuple(n.id for n in revision.topology.nodes),
                variables=variables,
                connection=request.connection,
                reservation_id=reservation.id,
                idempotency_key=key,
                request_hash=request_hash,
                plan_hash=result.plan.compute_hash(),
                approval_rules=tuple(final.rule_ids),
                warnings=warnings,
            )
            stored = self._store.add(instance)
        except BaseException:
            self._rollback(reservation, owner)
            raise
        if stored.id != instance.id:  # a concurrent launch with the same key won
            return LaunchTicket(stored, replayed=True)
        self._event(
            stored,
            EventKind.LAUNCH,
            "accepted",
            {"reservation_id": reservation.id, "rules": list(stored.approval_rules)},
        )
        self._emit(
            "instance.launch",
            actor=owner,
            tenant=tenant,
            subject_id=stored.id,
            correlation_id=reservation.reservation.correlation_id,
            details={
                "scenario_id": scenario.id,
                "revision_id": revision.id,
                "reservation_id": reservation.id,
                "rule_ids": list(stored.approval_rules),
                "warnings": len(warnings),
                "connection": request.connection or "",
            },
        )
        return LaunchTicket(stored)

    def _require_allowed(
        self, decision: Any, principal: Principal, correlation: str, instance_id: str
    ) -> None:
        if decision.allowed:
            return
        self._emit(
            "instance.launch_policy",
            actor=principal.id,
            tenant=principal.tenant,
            subject_id=instance_id,
            correlation_id=correlation,
            outcome=AuditOutcome.DENIED,
            details={"rule_ids": list(decision.rule_ids), "effect": decision.effect.value},
        )
        raise LaunchRefusedError(
            "the policy does not allow this launch",
            details={
                "effect": decision.effect.value,
                "reasons": list(decision.reasons),
                "rule_ids": list(decision.rule_ids),
                "required_approver_roles": [r.value for r in decision.required_approver_roles],
            },
        )

    def _rollback(self, reservation: ReservationRecord, actor: str) -> None:
        """Release what the compile reserved when the launch fails after it. A failed release
        is logged: the reservation then still holds its resources and expires on its own."""
        try:
            current = self._reservations.get(reservation.id)
            if current.state is ReservationState.HELD:
                self._reservations.release(
                    reservation.id, actor=actor, reason="launch did not complete"
                )
        except Exception:
            LOG.exception("could not release reservation %s after a failed launch", reservation.id)

    def cancel_launch(self, tenant: str, instance_id: str, *, actor: str, reason: str) -> None:
        """Undo an accepted launch that cannot proceed (for example the caller turned out not
        to hold ``range.provision``): the instance is torn down through the cancel path."""
        self.teardown(tenant, instance_id, actor=actor, reason=reason)

    def _variables(self, topology: Topology, values: Mapping[str, Any]) -> dict[str, Any]:
        declared = topology.variables
        unknown = sorted(set(values) - set(declared))
        if unknown:
            raise LaunchVariablesError(
                "the scenario does not declare these variables",
                details={"unknown": unknown[:20]},
            )
        parsed = _Variables.parse({"values": dict(values)}).values
        mismatched = sorted(k for k, v in parsed.items() if _kind(v) != _kind(declared[k]))
        if mismatched:
            raise LaunchVariablesError(
                "variable values must be of the kind the scenario declares",
                details={"mismatched": mismatched[:20]},
            )
        return dict(parsed)

    # ================================================================== provision

    def run_launch(self, tenant: str, instance_id: str, *, actor: str) -> ProvisionResult:
        """Provision the instance's range (idempotent: a repeat resumes or replays)."""
        instance = self._get(tenant, instance_id)
        plan = self._plans.get(instance.reservation_id)
        if plan is None:
            raise InstanceStateError(
                "the instance has no compiled plan to provision", code="plan_not_found"
            )
        self._verify_plan(instance, plan, actor)
        result = self._provisioner.provision(
            plan, actor=actor, idempotency_key=derive_key("instance-provision", instance.id)
        )
        instance = self._bind_range(instance, result.range.id, range_state=result.state.value)
        ok = result.state is RangeState.ACTIVE
        self._event(
            instance,
            EventKind.LAUNCH,
            "provisioned" if ok else "provision_failed",
            {"state": result.state.value, "workflow_id": result.workflow.id},
        )
        self._emit(
            "instance.provision",
            actor=actor,
            tenant=tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            outcome=AuditOutcome.SUCCESS if ok else AuditOutcome.FAILURE,
            details={"state": result.state.value, "workflow_id": result.workflow.id},
        )
        return result

    def _verify_plan(self, instance: Instance, plan: ExecutionPlan, actor: str) -> None:
        """Refuse, before any side effect and audited, a stored plan that is not the one compiled
        for this instance: its hash, tenant, reservation and revision must all match."""
        ok = (
            instance.plan_hash is not None
            and plan.compute_hash() == instance.plan_hash
            and plan.tenant == instance.tenant
            and plan.reservation_id == instance.reservation_id
            and plan.source_revision.id == instance.revision_id
            and plan.source_revision.content_hash == instance.topology_hash
        )
        if ok:
            return
        self._emit(
            "instance.provision",
            actor=actor,
            tenant=instance.tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            outcome=AuditOutcome.DENIED,
            details={"reason": "plan_corrupt"},
        )
        raise InvariantViolationError(
            "the stored plan does not match the instance it was compiled for",
            code="plan_corrupt",
            details={},
        )

    # ================================================================== day-two operations

    def _live(
        self,
        instance: Instance,
        allowed: Iterable[RangeState],
        op: str,
        key: str | None = None,
    ) -> RangeRecord:
        """The instance's range, if the operation is allowed in its state. A repeat of an
        operation already recorded under ``key`` skips the state check: it replays that
        operation and starts nothing (invariant 4)."""
        record = self._range(instance)
        if (
            record is not None
            and key is not None
            and self._workflow.find_operation(range_id=record.id, idempotency_key=key) is not None
        ):
            return record
        if record is None:
            raise InstanceStateError(
                f"the instance has no range yet; cannot {op}",
                code="instance_not_provisioned",
                details={"state": LAUNCHING},
            )
        state = self._lifecycle.range_state(record.id)
        if state not in set(allowed):
            raise InstanceStateError(
                f"the instance is {state.value}; cannot {op}",
                code="instance_state",
                details={"state": state.value, "operation": op},
            )
        return record

    def _is_replay(self, record: RangeRecord, key: str | None) -> bool:
        return (
            key is not None
            and self._workflow.find_operation(range_id=record.id, idempotency_key=key) is not None
        )

    def _require_no_open_runs(self, instance: Instance) -> None:
        open_runs = self._runs.open_runs(instance.tenant, instance.reservation_id)
        if open_runs:
            raise InstanceBusyError(
                "a run on this instance is not closed: wait for it or stop it first",
                details={"runs": sorted(open_runs)[:20]},
            )

    def _finished(
        self, instance: Instance, actor: str, op: str, result: OperationResult
    ) -> OperationResult:
        fresh = self._store.get(instance.id)
        if fresh.range_state != result.state.value:
            fresh = fresh.evolve(range_state=result.state.value, updated_at=self._clock.now())
            self._store.update(fresh)
        self._event(
            fresh,
            EventKind.OPERATION,
            f"{op}_{'succeeded' if result.ok else 'failed'}",
            {
                "operation_id": result.operation.id,
                "status": result.operation.status.value,
                "state": result.state.value,
                "replayed": result.replayed,
            },
        )
        self._emit(
            f"instance.{op}",
            actor=actor,
            tenant=instance.tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            outcome=AuditOutcome.SUCCESS if result.ok else AuditOutcome.FAILURE,
            details={
                "operation_id": result.operation.id,
                "status": result.operation.status.value,
                "replayed": result.replayed,
            },
        )
        return result

    _ALLOWED: ClassVar[dict[str, tuple[RangeState, ...]]] = {
        "suspend": (RangeState.ACTIVE,),
        "resume": (RangeState.SUSPENDED,),
        "reset": (RangeState.ACTIVE,),
        "redeploy": (RangeState.ACTIVE, RangeState.DEGRADED),
        "extend": tuple(_EXPIRING_STATES),
    }

    def precheck(self, tenant: str, instance_id: str, operation: str) -> None:
        """Raise now (``instance_state``, ``instance_not_provisioned``) when ``operation`` is
        not allowed in the instance's state, so an API route can refuse before it queues a job.
        The operation itself checks again when it runs."""
        instance = self._get(tenant, instance_id)
        self._live(instance, self._ALLOWED[operation], operation)

    def suspend(
        self, tenant: str, instance_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        instance = self._get(tenant, instance_id)
        record = self._live(instance, (RangeState.ACTIVE,), "suspend", idempotency_key)
        if not self._is_replay(record, idempotency_key):
            self._require_no_open_runs(instance)
        result = self._lifecycle.suspend(record.id, actor=actor, idempotency_key=idempotency_key)
        return self._finished(instance, actor, "suspend", result)

    def resume(
        self, tenant: str, instance_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        instance = self._get(tenant, instance_id)
        record = self._live(instance, (RangeState.SUSPENDED,), "resume", idempotency_key)
        result = self._lifecycle.resume(record.id, actor=actor, idempotency_key=idempotency_key)
        return self._finished(instance, actor, "resume", result)

    def reset(
        self, tenant: str, instance_id: str, *, actor: str, idempotency_key: str | None = None
    ) -> OperationResult:
        instance = self._get(tenant, instance_id)
        record = self._live(instance, (RangeState.ACTIVE,), "reset", idempotency_key)
        if not self._is_replay(record, idempotency_key):
            self._require_no_open_runs(instance)
        result = self._lifecycle.reset_operation(
            record.id, actor=actor, idempotency_key=idempotency_key
        )
        return self._finished(instance, actor, "reset", result)

    def redeploy_node(
        self,
        tenant: str,
        instance_id: str,
        node: str,
        *,
        actor: str,
        idempotency_key: str | None = None,
    ) -> OperationResult:
        """Remove and re-create one node (only that node's recorded resources are touched)."""
        instance = self._get(tenant, instance_id)
        if node not in instance.nodes:
            raise InstanceStateError(
                "the instance has no such node", code="node_not_found", details={}
            )
        record = self._live(
            instance, (RangeState.ACTIVE, RangeState.DEGRADED), "redeploy", idempotency_key
        )
        if not self._is_replay(record, idempotency_key):
            self._require_no_open_runs(instance)
        result = self._lifecycle.redeploy_node(
            record.id, node, actor=actor, idempotency_key=idempotency_key
        )
        return self._finished(instance, actor, "redeploy", result)

    def extend(
        self,
        tenant: str,
        instance_id: str,
        *,
        new_end: datetime,
        actor: str,
        idempotency_key: str | None = None,
    ) -> OperationResult:
        """Move the instance's window end later. Capacity, quota and locks are re-checked over
        the added time; a conflict is refused naming the holder and leaves the window as it
        was. Extending an expiring instance returns it to active and cancels the expiry."""
        instance = self._get(tenant, instance_id)
        record = self._live(instance, _EXPIRING_STATES, "extend", idempotency_key)
        before = self._lifecycle.range_state(record.id)
        reservation = self._reservations.get(instance.reservation_id).reservation
        end = ensure_utc(new_end)
        replay = (
            idempotency_key is not None
            and self._workflow.find_operation(range_id=record.id, idempotency_key=idempotency_key)
            is not None
        )
        if end <= reservation.window.end and not replay:
            raise DomainValidationError(
                "the new end must be later than the current end",
                code="extension_not_later",
                details={"current_end": reservation.window.end.isoformat()},
            )
        try:
            result = self._lifecycle.extend(
                record.id, new_end=end, actor=actor, idempotency_key=idempotency_key
            )
        except CyberRangeError as exc:
            self._event(instance, EventKind.OPERATION, "extend_refused", {"error": exc.code})
            self._emit(
                "instance.extend",
                actor=actor,
                tenant=tenant,
                subject_id=instance.id,
                correlation_id=reservation.correlation_id,
                outcome=AuditOutcome.DENIED
                if isinstance(exc, PolicyDeniedError)
                else AuditOutcome.FAILURE,
                details={"error": exc.code},
            )
            raise
        fresh = self._get(tenant, instance_id)
        self._store.update(fresh.evolve(warned_for_end=None, updated_at=self._clock.now()))
        self._event(
            fresh,
            EventKind.EXPIRY,
            "cancelled" if before is RangeState.EXPIRING else "extended",
            {"new_end": end.isoformat(), "state": result.state.value},
        )
        return self._finished(fresh, actor, "extend", result)

    # ================================================================== teardown

    def teardown(
        self,
        tenant: str,
        instance_id: str,
        *,
        actor: str,
        reason: str = "closeout",
        force: bool = False,
        confirm: str | None = None,
    ) -> TeardownResult | None:
        """Tear the instance down and release its reservation, to ``archived``.

        Acts only on what the range recorded (invariant 3), revokes access before addresses
        are released (invariant 7) and refuses while a run is open (invariant 5), force or
        not. ``force`` is the operator's clean-up: it needs ``confirm`` equal to the instance
        ID. An instance whose range was never created is cancelled: its access is revoked and
        its reservation released, and ``None`` is returned (there is no teardown workflow)."""
        instance = self._get(tenant, instance_id)
        if force and confirm != instance.id:
            raise ConfirmationRequiredError(
                "force clean-up needs the instance ID as the confirmation", details={}
            )
        self._require_no_open_runs(instance)
        record = self._range(instance)
        action = "force_cleanup" if force else "teardown"
        correlation = self._correlation(instance)
        if record is None:
            self._cancel(instance, actor, reason)
            result = None
            archived = True
        else:
            result = self._lifecycle.teardown(record.id, actor=actor, reason=reason)
            archived = result.state is RangeState.ARCHIVED
        fresh = self._get(tenant, instance_id)
        if archived and (fresh.archived_at is None or fresh.range_state != ARCHIVED):
            fresh = fresh.evolve(
                archived_at=fresh.archived_at or self._clock.now(),
                range_state=ARCHIVED,
                updated_at=self._clock.now(),
            )
            self._store.update(fresh)
        if archived:
            self._plans.delete(fresh.reservation_id)
        self._event(
            fresh,
            EventKind.OPERATION,
            f"{action}_{'succeeded' if archived else 'incomplete'}",
            {"state": ARCHIVED if archived else self.state_of(fresh)},
        )
        self._emit(
            f"instance.{action}",
            actor=actor,
            tenant=tenant,
            subject_id=fresh.id,
            correlation_id=correlation,
            outcome=AuditOutcome.SUCCESS if archived else AuditOutcome.FAILURE,
            details={
                "reason_given": bool(reason),
                "state": ARCHIVED if archived else self.state_of(fresh),
            },
        )
        return result

    def _cancel(self, instance: Instance, actor: str, reason: str) -> None:
        """No range was created: revoke access first, then release the reservation."""
        reservation = self._reservations.get(instance.reservation_id)
        self._access.revoke_reservation(
            instance.reservation_id,
            correlation_id=reservation.reservation.correlation_id,
            actor=actor,
        )
        if reservation.state is ReservationState.HELD:
            self._reservations.release(instance.reservation_id, actor=actor, reason=reason)

    # ================================================================== expiry

    def sweep(self, *, actor: str = SYSTEM_ACTOR) -> SweepReport:
        """One expiry pass: warn instances whose warning time has come, then expire and tear
        down every instance (and range) past its window and grace.

        The warning precedes teardown by the reservation's ``warn_before_seconds``; one is
        emitted per window end, and an extension resets it. Raises what the lifecycle raises
        (a failed access revocation stops the expiry and nothing is removed)."""
        now = self._clock.now()
        warned: list[str] = []
        for tenant in sorted({i.tenant for i in self._store.all()}):
            for instance in self._store.list(tenant=tenant):
                if self._warn_if_due(instance, now, actor):
                    warned.append(instance.id)
        expiring_before = {
            i.id: self.state_of(i)
            for i in self._store.all()
            if self.state_of(i) != ARCHIVED and i.archived_at is None
        }
        results = self._lifecycle.expire_due(actor=actor)
        torn: list[str] = []
        expiring: list[str] = []
        for instance in self._store.all():
            if instance.id not in expiring_before:
                continue
            state = self.state_of(instance)
            if state == ARCHIVED:
                fresh = self._store.get(instance.id)
                if fresh.archived_at is None:
                    self._store.update(
                        fresh.evolve(archived_at=self._clock.now(), updated_at=self._clock.now())
                    )
                    self._plans.delete(fresh.reservation_id)
                    self._event(fresh, EventKind.EXPIRY, "torn_down", {"state": ARCHIVED})
                    self._emit(
                        "instance.expire",
                        actor=actor,
                        tenant=instance.tenant,
                        subject_id=instance.id,
                        correlation_id=self._correlation(instance),
                        details={"state": ARCHIVED},
                    )
                    torn.append(instance.id)
            elif state == RangeState.EXPIRING.value and expiring_before[instance.id] != state:
                self._event(instance, EventKind.EXPIRY, "expiring", {"state": state})
                expiring.append(instance.id)
        del results
        return SweepReport(tuple(warned), tuple(torn), tuple(expiring))

    def _warn_if_due(self, instance: Instance, now: datetime, actor: str) -> bool:
        if instance.archived_at is not None:
            return False
        reservation = self._reservations.get(instance.reservation_id)
        if reservation.state is not ReservationState.HELD:
            return False
        window_end = reservation.reservation.window.end
        warn_before = timedelta(seconds=reservation.reservation.expiry.warn_before_seconds)
        if instance.warned_for_end == window_end:
            return False
        if not (window_end - warn_before <= now < reservation.reservation.expires_at):
            return False
        if self.state_of(instance) not in {s.value for s in _EXPIRING_STATES}:
            return False
        self._store.update(instance.evolve(warned_for_end=window_end, updated_at=now))
        self._event(
            instance,
            EventKind.EXPIRY,
            "warning",
            {
                "window_end": window_end.isoformat(),
                "expires_at": reservation.reservation.expires_at.isoformat(),
                "seconds_left": max(0, int((window_end - now).total_seconds())),
            },
        )
        self._emit(
            "instance.expiry_warning",
            actor=actor,
            tenant=instance.tenant,
            subject_id=instance.id,
            correlation_id=reservation.reservation.correlation_id,
            details={"window_end": window_end.isoformat()},
        )
        return True

    # ================================================================== status and history

    def _workflows(self, instance: Instance) -> list[WorkflowRecord]:
        found = []
        for kind in (WorkflowKind.PROVISION, WorkflowKind.TEARDOWN):
            workflow = self._workflow.find_workflow(
                reservation_id=instance.reservation_id, kind=kind
            )
            if workflow is not None:
                found.append(workflow)
        return found

    def _operations(self, instance: Instance) -> tuple[OperationRecord, ...]:
        record = self._range(instance)
        return () if record is None else self._workflow.list_operations(range_id=record.id)

    @staticmethod
    def _line(step: StepRecord) -> StepLine:
        return StepLine(
            step_id=step.step_id,
            stage=step.stage,
            operation=step.operation,
            target=step.target,
            status=step.status.value,
            attempts=step.attempts,
            started_at=step.started_at,
            updated_at=step.updated_at,
            error_code=step.error_code,
        )

    def status(self, tenant: str, instance_id: str) -> InstanceStatus:
        """The state, the per-node states of the workflow that is running (else the latest
        provision or teardown) and its step timeline."""
        instance = self._get(tenant, instance_id)
        summary = self._summary(instance)
        running = next((op for op in self._operations(instance) if not op.status.terminal), None)
        workflows = self._workflows(instance)
        chosen: WorkflowRecord | OperationRecord | None = running
        if chosen is None:
            live = [w for w in workflows if w.status not in _TERMINAL_WORKFLOW]
            pool = live or workflows
            chosen = max(pool, key=lambda w: (w.created_at, w.id)) if pool else None
        steps = self._workflow.steps(chosen.id) if chosen is not None else ()
        nodes = []
        for node in instance.nodes:
            mine = [s for s in steps if node_of(s.target, instance.nodes) == node]
            nodes.append(
                NodeStatus(
                    node=node,
                    state=node_state(mine),
                    steps=len(mine),
                    succeeded=sum(1 for s in mine if s.status.value == "succeeded"),
                    failed=sum(1 for s in mine if s.status.failed),
                )
            )
        ref = None
        if chosen is not None:
            kind = chosen.kind.value
            ref = WorkflowRef(id=chosen.id, kind=kind, status=chosen.status.value)
        return InstanceStatus(
            instance_id=instance.id,
            state=summary.state,
            window_start=summary.window_start,
            window_end=summary.window_end,
            nodes=tuple(nodes),
            timeline=tuple(self._line(s) for s in steps),
            workflow=ref,
            operation_in_progress=running.kind.value if running is not None else None,
        )

    def executions(self, tenant: str, instance_id: str) -> tuple[Execution, ...]:
        """Every provision, operation and teardown of the instance with status and duration,
        oldest first."""
        instance = self._get(tenant, instance_id)
        rows: list[Execution] = []
        for workflow in self._workflows(instance):
            rows.append(
                self._execution(
                    workflow.id,
                    workflow.kind.value,
                    workflow.status,
                    workflow.actor,
                    workflow.created_at,
                    workflow.updated_at,
                    len(self._workflow.steps(workflow.id)),
                    None,
                    {},
                )
            )
        for op in self._operations(instance):
            rows.append(
                self._execution(
                    op.id,
                    op.kind.value,
                    op.status,
                    op.actor,
                    op.created_at,
                    op.updated_at,
                    len(op.steps),
                    op.error_code,
                    {k: v for k, v in op.parameters.items() if k != "base_end"},
                )
            )
        return tuple(sorted(rows, key=lambda e: (e.started_at, e.id)))

    @staticmethod
    def _execution(
        exec_id: str,
        kind: str,
        status: WorkflowStatus,
        actor: str,
        started: datetime,
        updated: datetime,
        steps: int,
        error_code: str | None,
        parameters: dict[str, str],
    ) -> Execution:
        finished = updated if status.terminal else None
        outcome = (
            "running"
            if not status.terminal
            else "succeeded"
            if status is WorkflowStatus.SUCCEEDED
            else "failed"
        )
        return Execution(
            id=exec_id,
            kind=kind,
            status=status.value,
            outcome=outcome,
            actor=actor,
            started_at=started,
            finished_at=finished,
            duration_seconds=(finished - started).total_seconds() if finished else None,
            steps=steps,
            error_code=error_code,
            parameters=parameters,
        )

    # ================================================================== access

    def access_details(
        self, tenant: str, instance_id: str, *, identity: str | None = None
    ) -> AccessDetails:
        """Access to the instance: grants (all of them, or only ``identity``'s), jump hosts,
        live addresses and console references. Only public keys and ``secret://`` references
        appear; never a private key, a pre-shared key or a rendered client config."""
        instance = self._get(tenant, instance_id)
        summary = self._summary(instance)
        topology = self._revisions.get(instance.revision_id).topology
        sessions: dict[str, int] = {}
        for session in self._access.active_sessions(instance.reservation_id):
            sessions[session.grant_id] = sessions.get(session.grant_id, 0) + 1
        grants = [
            self._grant(g, sessions.get(g.id, 0))
            for g in self._access.grants(instance.reservation_id)
            if identity is None or g.identity == identity
        ]
        addresses = [
            AddressDetail(
                kind=a.kind.value,
                purpose=a.purpose,
                value=a.value,
                plane=a.plane.value if a.plane is not None else None,
            )
            for a in self._reservations.allocations(instance.reservation_id)
        ]
        jump = sorted(n.id for n in topology.nodes if n.type.value == "jump_host")
        consoles = [
            ConsoleRef(node=n.id, reference=f"console://{instance.id}/{n.id}")
            for n in topology.nodes
            if n.type.value in _CONSOLE_KINDS or n.type.value == "jump_host"
        ]
        return AccessDetails(
            instance_id=instance.id,
            state=summary.state,
            expires_at=summary.expires_at,
            grants=tuple(sorted(grants, key=lambda g: (g.identity, g.id))),
            jump_hosts=tuple(jump),
            addresses=tuple(sorted(addresses, key=lambda a: (a.purpose, a.kind, a.value))),
            consoles=tuple(consoles),
        )

    @staticmethod
    def _grant(grant: AccessGrant, open_sessions: int) -> GrantDetail:
        refs = [("private_key_ref", grant.private_key_ref)]
        if grant.psk_ref:
            refs.append(("psk_ref", grant.psk_ref))
        if grant.cert_ref:
            refs.append(("cert_ref", grant.cert_ref))
        return GrantDetail(
            id=grant.id,
            identity=grant.identity,
            role=str(grant.role),
            protocol=grant.protocol.value,
            status=grant.status.value,
            targets=tuple(grant.targets),
            routes=tuple((r.target, r.prefix) for r in grant.routes),
            client_address=grant.client_address,
            public_key=grant.public_key,
            credential_refs=tuple(refs),
            issued_at=grant.issued_at,
            expires_at=grant.expires_at,
            open_sessions=open_sessions,
        )

    def revoke_grant(
        self, tenant: str, instance_id: str, grant_id: str, *, actor: str, reason: str
    ) -> AccessGrant:
        """Revoke one grant of the instance: its VPN sessions end first, then the grant, then
        its credentials. A grant of another instance is not found."""
        instance = self._get(tenant, instance_id)
        grant = next(
            (g for g in self._access.grants(instance.reservation_id) if g.id == grant_id), None
        )
        if grant is None:
            raise NotFoundError("access grant not found", code="access_grant_not_found")
        revoked = self._access.revoke_grant(grant.id, actor=actor, reason=reason)
        self._event(
            instance,
            EventKind.ACCESS,
            "grant_revoked",
            {"grant_id": grant.id, "identity": grant.identity},
        )
        self._emit(
            "instance.access_revoke",
            actor=actor,
            tenant=tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            details={"grant_id": grant.id, "identity": grant.identity},
        )
        return revoked

    # ================================================================== sharing

    def set_sharing(
        self,
        caller: Caller,
        instance_id: str,
        users: Sequence[str],
        *,
        members: MemberDirectory | None = None,
    ) -> Instance:
        """Name the users (besides the owner and administrators) who may view the instance, its
        status, history and their own access. Only the owner or an administrator may change
        it; every named user must be a member of the tenant (when a directory is given)."""
        instance = self._get(caller.tenant, instance_id)
        if not (caller.administrator or caller.id == instance.owner):
            raise PolicyDeniedError(
                "only the owner or an administrator may change who an instance is shared with",
                code="instance_manage_required",
            )
        wanted = tuple(sorted(set(users)))
        if members is not None:
            strangers = [u for u in wanted if not members.is_member(u, instance.tenant)]
            if strangers:
                raise DomainValidationError(
                    "every user must be a member of the tenant",
                    code="sharing_invalid",
                    details={"not_members": len(strangers)},
                )
        try:
            updated = instance.evolve(shared_with=wanted, updated_at=self._clock.now())
        except Exception:
            raise DomainValidationError(
                "the sharing settings are not valid", code="sharing_invalid"
            ) from None
        self._store.update(updated)
        self._event(updated, EventKind.SHARING, "changed", {"users": len(wanted)})
        self._emit(
            "instance.share",
            actor=caller.id,
            tenant=caller.tenant,
            subject_id=instance.id,
            correlation_id=self._correlation(instance),
            details={"users": list(wanted)},
        )
        return updated


_ZERO_QUOTA = QuotaRequest()
