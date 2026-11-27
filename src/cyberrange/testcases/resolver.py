"""The stimulus resolver (plan §6.2, §10.3 steps 1-5).

:class:`StimulusResolver` turns a selected test-case revision and an *approved* topology
revision into an explainable :class:`Resolution`. It:

1. confirms the topology provides every required role and inspection path (via T04's
   :class:`~cyberrange.topology.TopologyGraph` and the approved revision's validation);
2. evaluates the topology's egress allowances with the merged policy engine
   (``PolicyEngine.evaluate_egress_rules``) - a denial is an explained rejection, not an
   exception (T03 review nit 1);
3. matches each requirement to a binding rule, then filters the rule's preferred engine
   and fallbacks by approval, capability, capacity, role/interface mapping, licence,
   target OS and safety class, selecting the most preferred eligible adapter (or an
   authorized compatible override);
4. evaluates the test case's safety class with the policy engine, attaching the decision
   and flagging approval when required;
5. emits a frozen :class:`StimulusPlan` with the per-choice rationale and every rejected
   candidate.

**Safety caps:** the safety class's rate and duration ceilings are policy, not adapter
eligibility. A variant rate above the class cap is refused as ``safety_denied`` (REJECTED,
with the policy decision), not ``NEEDS_AUTHORING``; adapter range/capacity limits, by
contrast, filter candidates and can yield ``NEEDS_AUTHORING``.

**No silent fallback:** if any requirement has no eligible approved binding the result is
``NEEDS_AUTHORING`` naming the gap; no plan is produced and nothing is substituted.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from cyberrange.adapters import AdapterRegistry, CapabilityManifest, RegisteredAdapter
from cyberrange.domain import (
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CorrelationId,
    DomainModel,
    FrozenMap,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    Name,
    Node,
    NodeRole,
    NodeType,
    NullAuditSink,
    RevisionRef,
    RunLimits,
    RunPhase,
    SafetyClass,
    Topology,
    UtcDatetime,
)
from cyberrange.policy import EgressContext, PolicyEngine, SafetyContext
from cyberrange.testcases.catalog import TestCaseCatalog
from cyberrange.testcases.models import (
    BindingRule,
    EnforcementMode,
    StimulusRequirement,
    TestCase,
    TestCaseVariant,
)
from cyberrange.testcases.plan import (
    PhaseWindow,
    RejectedCandidate,
    Rejection,
    RequirementBinding,
    Resolution,
    ResolutionStatus,
    StimulusPlan,
    UnmetRequirement,
)
from cyberrange.testcases.revisions import TestCaseRevision
from cyberrange.testcases.volume import implied_volume_bytes
from cyberrange.topology import (
    ApprovalLookup,
    RevisionStatus,
    Severity,
    StaticApprovalLookup,
    TopologyGraph,
    TopologyRevision,
    validate_topology,
)

BASELINE_SECONDS = 60
RECOVERY_SECONDS = 60
COOLDOWN_SECONDS = 60
DEFAULT_STIMULUS_SECONDS = 120


class _OverrideRejected(Exception):
    """Internal: an override was refused; converted to a REJECTED resolution in resolve()."""

    def __init__(self, rejection: Rejection) -> None:
        super().__init__(rejection.reason)
        self.rejection = rejection


class ResolveRequest(DomainModel):
    """One request to resolve a test case against a topology."""

    test_case_id: Name
    topology_revision: TopologyRevision
    version: int | None = None
    """Test-case revision number; ``None`` selects the latest."""
    variant_id: Name | None = None
    """``None`` selects the test case's default (first) variant."""
    enforcement_mode: EnforcementMode = EnforcementMode.OBSERVATION
    overrides: FrozenMap[Name, Name] = Field(default_factory=dict)
    """Requirement id -> chosen adapter name (an authorized compatible override)."""
    requested_by: Name = "resolver"
    site: Name | None = None
    """Site to resolve adapters for; ``None`` uses site-independent catalogue entries."""
    egress_context: EgressContext | None = None
    at: UtcDatetime | None = None
    correlation_id: CorrelationId | None = None


class StimulusResolver:
    """Resolves test cases to stimulus plans against a registry and policy bundle."""

    def __init__(
        self,
        *,
        catalog: TestCaseCatalog,
        registry: AdapterRegistry,
        policy: PolicyEngine,
        clock: Clock,
        ids: IdFactory,
        approvals: ApprovalLookup | None = None,
        audit: AuditSink | None = None,
    ) -> None:
        self._catalog = catalog
        self._registry = registry
        self._policy = policy
        self._clock = clock
        self._ids = ids
        # Fail closed: with no lookup supplied nothing is approved, so validation rejects.
        self._approvals: ApprovalLookup = approvals or StaticApprovalLookup()
        self._audit = audit or NullAuditSink()

    # -- entry point -------------------------------------------------------------------

    def resolve(self, request: ResolveRequest) -> Resolution:
        revision = self._catalog.get(request.test_case_id, request.version)
        test_case = revision.test_case
        variant_id = request.variant_id or test_case.default_variant.id
        variant = test_case.variant(variant_id)
        topology_rev = request.topology_revision
        topology = topology_rev.topology
        correlation = request.correlation_id or self._ids.new_id(IdPrefix.CORRELATION)
        at = request.at or self._clock.now()

        rejections = self._topology_rejections(test_case, topology_rev, request)
        rejections.extend(self._override_key_rejections(test_case, request))
        if rejections:
            return self._audited(
                Resolution(status=ResolutionStatus.REJECTED, rejections=tuple(rejections)),
                test_case,
                topology_rev.tenant,
                correlation,
            )

        if test_case.safety_class is SafetyClass.PROHIBITED:
            # Refuse prohibited content as prohibited before any binding is attempted.
            denial = self._prohibited_denial(revision, request, at)
            return self._audited(
                Resolution(status=ResolutionStatus.REJECTED, rejections=(denial,)),
                test_case,
                topology_rev.tenant,
                correlation,
            )

        graph = TopologyGraph(topology)
        stimulus_seconds = self._plan_stimulus_seconds(test_case, variant)
        bindings: list[RequirementBinding] = []
        unmet: list[UnmetRequirement] = []
        for req in test_case.requirements:
            try:
                binding, gap = self._bind(
                    req, test_case, variant, topology, graph, request, stimulus_seconds
                )
            except _OverrideRejected as refused:
                return self._audited(
                    Resolution(status=ResolutionStatus.REJECTED, rejections=(refused.rejection,)),
                    test_case,
                    topology_rev.tenant,
                    correlation,
                )
            if binding is not None:
                bindings.append(binding)
            else:
                assert gap is not None
                unmet.append(gap)
        if unmet:
            return self._audited(
                Resolution(status=ResolutionStatus.NEEDS_AUTHORING, unmet=tuple(unmet)),
                test_case,
                topology_rev.tenant,
                correlation,
            )

        plan, denial = self._build_plan(
            revision,
            variant_id,
            topology_rev,
            test_case,
            variant,
            bindings,
            correlation,
            request,
            at,
        )
        if denial is not None:
            return self._audited(
                Resolution(status=ResolutionStatus.REJECTED, rejections=(denial,)),
                test_case,
                topology_rev.tenant,
                correlation,
            )
        assert plan is not None
        return self._audited(
            Resolution(status=ResolutionStatus.RESOLVED, plan=plan),
            test_case,
            topology_rev.tenant,
            correlation,
        )

    def _override_key_rejections(
        self, test_case: TestCase, request: ResolveRequest
    ) -> list[Rejection]:
        known = {r.id for r in test_case.requirements}
        return [
            Rejection(
                code="unknown_requirement_override",
                reason=(
                    f"override key {key} is not a requirement of {test_case.id}; "
                    "overrides apply only to declared requirements"
                ),
                subject=key,
                details={"requirements": tuple(sorted(known))},
            )
            for key in sorted(set(request.overrides) - known)
        ]

    def _prohibited_denial(
        self, revision: TestCaseRevision, request: ResolveRequest, at: datetime
    ) -> Rejection:
        test_case = revision.test_case
        context = SafetyContext(
            subject_type="test_case",
            subject_id=test_case.id,
            subject_hash=revision.content_hash,
            tenant=request.topology_revision.tenant,
            safety_class=test_case.safety_class,
            requested_by=request.requested_by,
        )
        decision = self._policy.evaluate_safety(context, (), at=at)
        if not decision.denied:  # pragma: no cover - policy denies prohibited with no override
            raise InvariantViolationError(
                "policy did not deny a prohibited test case",
                code="prohibited_not_denied",
                details={"test_case": test_case.id},
            )
        return Rejection(
            code="safety_denied",
            reason=f"{test_case.safety_class.value}: {decision.reasons[0]}",
            subject=test_case.id,
            decision=decision,
        )

    # -- topology checks ---------------------------------------------------------------

    def _topology_rejections(
        self, test_case: TestCase, revision: TopologyRevision, request: ResolveRequest
    ) -> list[Rejection]:
        rejections: list[Rejection] = []
        if revision.status is not RevisionStatus.APPROVED or revision.number is None:
            rejections.append(
                Rejection(
                    code="topology_not_approved",
                    reason="the topology revision is not approved; only approved content resolves",
                    subject=revision.id,
                )
            )
            return rejections
        topology = revision.topology
        report = validate_topology(topology, self._approvals)
        errors = tuple(sorted({d.code for d in report.diagnostics if d.severity is Severity.ERROR}))
        if errors:
            rejections.append(
                Rejection(
                    code="topology_invalid",
                    reason=f"the topology has validation errors: {', '.join(errors)}",
                    diagnostics=errors,
                )
            )
        rejections.extend(self._control_class_problems(test_case, topology))
        for req in test_case.requirements:
            rejections.extend(self._requirement_topology_problems(req, topology))
            rejections.extend(self._target_os_problems(req, topology))
            rejections.extend(self._inspection_class_problems(req, test_case, topology))
        egress_context = request.egress_context or EgressContext(
            tenant=topology.tenant, approved=topology.egress.allow
        )
        decision = self._policy.evaluate_egress_rules(topology.egress.allow, egress_context)
        if decision.denied:
            rejections.append(
                Rejection(
                    code="egress_denied",
                    reason=f"egress allowances rejected by policy: {decision.reasons[0]}",
                    decision=decision,
                )
            )
        return rejections

    def _requirement_topology_problems(
        self, req: StimulusRequirement, topology: Topology
    ) -> list[Rejection]:
        problems: list[Rejection] = []
        for role in (req.source_role, req.destination_role):
            if role is not None and not topology.nodes_with_role(role):
                problems.append(
                    Rejection(
                        code="missing_role",
                        reason=(
                            f"requirement {req.id} needs a {role.value} node; the topology has none"
                        ),
                        subject=req.id,
                    )
                )
        if req.require_inspection and self._inspection_node(req, topology) is None:
            problems.append(
                Rejection(
                    code="missing_inspection_path",
                    reason=(
                        f"requirement {req.id} needs the {req.source_role} -> "
                        f"{req.destination_role} flow inspected, but no declared flow with a "
                        "required inspection node matches"
                    ),
                    subject=req.id,
                )
            )
        if req.is_endpoint and req.destination_role is not None:
            targets = topology.nodes_with_role(req.destination_role)
            not_owned = sorted(n.id for n in targets if not n.range_owned)
            if targets and not_owned:
                problems.append(
                    Rejection(
                        code="target_not_range_owned",
                        reason=(
                            f"endpoint requirement {req.id} targets {req.destination_role} "
                            f"node(s) not flagged range_owned: {', '.join(not_owned)}"
                        ),
                        subject=req.id,
                    )
                )
        return problems

    @staticmethod
    def _control_class_problems(test_case: TestCase, topology: Topology) -> list[Rejection]:
        """The topology must carry a node of the case's control class (plan §7).

        Unknown is a rejection: a topology that declares no control-class node at all cannot
        host any control-class case.
        """
        present = sorted({n.control_class.value for n in topology.nodes if n.control_class})
        if test_case.control_class.value in present:
            return []
        return [
            Rejection(
                code="control_class_mismatch",
                reason=(
                    f"test case {test_case.id} evaluates a {test_case.control_class.value} "
                    f"control; the topology's control nodes are "
                    f"{', '.join(present) if present else 'none'}"
                ),
                subject=test_case.id,
                details={
                    "required": test_case.control_class.value,
                    "present": tuple(present),
                },
            )
        ]

    def _inspection_class_problems(
        self, req: StimulusRequirement, test_case: TestCase, topology: Topology
    ) -> list[Rejection]:
        """The node inspecting the required flow must be of the case's control class."""
        if not req.require_inspection:
            return []
        inspection = self._inspection_node(req, topology)
        if inspection is None:
            return []  # already reported as missing_inspection_path
        node = next((n for n in topology.nodes if n.id == inspection), None)
        found = node.control_class.value if node and node.control_class else None
        if found == test_case.control_class.value:
            return []
        return [
            Rejection(
                code="control_class_mismatch",
                reason=(
                    f"requirement {req.id} needs its flow inspected by a "
                    f"{test_case.control_class.value} control; inspection node {inspection} is "
                    f"{found or 'not a declared control'}"
                ),
                subject=req.id,
                details={
                    "required": test_case.control_class.value,
                    "inspection_node": inspection,
                    "present": (found,) if found else (),
                },
            )
        ]

    @staticmethod
    def _target_nodes(req: StimulusRequirement, topology: Topology) -> list[Node]:
        role = req.destination_role if req.destination_role is not None else NodeRole.ENDPOINT
        return list(topology.nodes_with_role(role))

    def _target_os_problems(self, req: StimulusRequirement, topology: Topology) -> list[Rejection]:
        """At least one target node must run an OS the requirement allows (fail closed).

        A node with no declared OS never satisfies a requirement that names one.
        """
        if not req.target_os:
            return []
        targets = self._target_nodes(req, topology)
        if not targets:
            return []  # a missing role is reported by missing_role
        if self._os_eligible(req, targets):
            return []
        present = sorted({n.os or "unknown" for n in targets})
        return [
            Rejection(
                code="target_os_mismatch",
                reason=(
                    f"requirement {req.id} targets {', '.join(req.target_os)}; the eligible "
                    f"target node(s) run {', '.join(present)}"
                ),
                subject=req.id,
                details={"required": tuple(req.target_os), "present": tuple(present)},
            )
        ]

    @staticmethod
    def _os_eligible(req: StimulusRequirement, targets: list[Node]) -> list[Node]:
        return [n for n in targets if n.os is not None and n.os in req.target_os]

    @staticmethod
    def _inspection_node(req: StimulusRequirement, topology: Topology) -> str | None:
        for flow in topology.expected_flows:
            if (
                flow.source_role is req.source_role
                and flow.target_role is req.destination_role
                and flow.required_inspection is not None
            ):
                return flow.required_inspection
        return None

    # -- binding -----------------------------------------------------------------------

    def _bind(
        self,
        req: StimulusRequirement,
        test_case: TestCase,
        variant: TestCaseVariant,
        topology: Topology,
        graph: TopologyGraph,
        request: ResolveRequest,
        stimulus_seconds: int,
    ) -> tuple[RequirementBinding | None, UnmetRequirement | None]:
        rule = self._match_rule(req, test_case)
        if rule is None:
            return None, UnmetRequirement(
                requirement_id=req.id,
                input_kind=req.input_kind,
                reason=f"no binding rule matches requirement {req.id} ({req.input_kind.value})",
            )
        rate = self._effective_rate(req, variant)
        duration = self._effective_duration(req, variant)
        engine_seconds = duration if duration is not None else stimulus_seconds
        eligible: list[tuple[RegisteredAdapter, bool]] = []
        rejected: list[RejectedCandidate] = []
        for name in rule.candidates:
            entry = self._lookup(name, request.site)
            if entry is None:
                rejected.append(
                    RejectedCandidate(
                        adapter=name,
                        code="not_registered",
                        reason=f"no approved traffic/attack adapter named {name} is registered",
                    )
                )
                continue
            problem = self._eligibility_problem(
                entry.manifest, req, rule, test_case, rate, duration, engine_seconds
            )
            if problem is not None:
                code, reason = problem
                rejected.append(
                    RejectedCandidate(adapter=name, version=entry.version, code=code, reason=reason)
                )
                continue
            eligible.append((entry, name == rule.preferred))

        override_name = request.overrides.get(req.id)
        selected = self._select(req, rule, eligible, override_name)
        if selected is None:
            return None, UnmetRequirement(
                requirement_id=req.id,
                input_kind=req.input_kind,
                binding_rule=rule.id,
                reason=(
                    f"no eligible approved adapter for requirement {req.id} under rule {rule.id}"
                ),
                rejected=tuple(rejected),
            )
        entry, is_preferred = selected
        binding = self._make_binding(
            req,
            test_case,
            rule,
            entry,
            is_preferred,
            override_name,
            topology,
            variant,
            tuple(rejected),
        )
        return binding, None

    def _match_rule(self, req: StimulusRequirement, test_case: TestCase) -> BindingRule | None:
        for rule in self._catalog.binding_rules:
            if rule.matches(req, test_case):
                return rule
        return None

    def _lookup(self, name: str, site: str | None) -> RegisteredAdapter | None:
        found = [
            e
            for e in self._registry.find(family=AdapterFamily.TRAFFIC_ATTACK, site=site)
            if e.name == name
        ]
        if not found:
            return None
        return max(found, key=lambda e: e.version)

    def _eligibility_problem(
        self,
        manifest: CapabilityManifest,
        req: StimulusRequirement,
        rule: BindingRule,
        test_case: TestCase,
        rate_pps: int | None,
        duration_seconds: int | None,
        engine_seconds: int,
    ) -> tuple[str, str] | None:
        """Eligibility against the *effective* rate/duration (variant override, else req)."""
        if req.input_kind not in manifest.inputs.accepts:
            return (
                "input_kind_unsupported",
                f"adapter does not accept {req.input_kind.value} input",
            )
        wanted_caps = set(req.capabilities) | set(rule.required_capabilities)
        missing_caps = sorted(wanted_caps - set(manifest.capabilities))
        if missing_caps:
            return ("capability_missing", f"adapter lacks capabilities: {', '.join(missing_caps)}")
        wanted_lic = set(req.licenses) | set(rule.required_licenses)
        missing_lic = sorted(wanted_lic - set(manifest.tool.licenses))
        if missing_lic:
            return ("license_missing", f"adapter lacks licences: {', '.join(missing_lic)}")
        if (
            req.source_role is not None
            and manifest.inputs.source_roles
            and req.source_role not in manifest.inputs.source_roles
        ):
            return ("role_unsupported", f"adapter cannot map source role {req.source_role.value}")
        if (
            req.destination_role is not None
            and manifest.inputs.destination_roles
            and req.destination_role not in manifest.inputs.destination_roles
        ):
            return (
                "role_unsupported",
                f"adapter cannot map destination role {req.destination_role.value}",
            )
        if req.target_os and manifest.tool.os_requirements:
            missing_os = sorted(set(req.target_os) - set(manifest.tool.os_requirements))
            if missing_os:
                return (
                    "os_unsupported",
                    f"adapter does not support target OS: {', '.join(missing_os)}",
                )
        rate_problem = self._rate_problem(manifest, rate_pps)
        if rate_problem is not None:
            return rate_problem
        duration_bounds = manifest.inputs.duration_seconds
        if duration_seconds is not None and duration_bounds is not None:
            low, high = duration_bounds
            if not low <= duration_seconds <= high:
                return (
                    "duration_unsupported",
                    f"duration {duration_seconds}s is outside the adapter's [{low}, {high}]s",
                )
        volume_problem = self._volume_problem(manifest, req, rate_pps, engine_seconds)
        if volume_problem is not None:
            return volume_problem
        allowed_rank = test_case.safety_class.rank
        if rule.max_safety_class is not None:
            allowed_rank = min(allowed_rank, rule.max_safety_class.rank)
        if manifest.policy.safety_class.rank > allowed_rank:
            return (
                "safety_class_too_high",
                f"adapter safety class {manifest.policy.safety_class.value} exceeds what the "
                "test case authorizes",
            )
        return None

    @staticmethod
    def _volume_problem(
        manifest: CapabilityManifest,
        req: StimulusRequirement,
        rate_pps: int | None,
        engine_seconds: int,
    ) -> tuple[str, str] | None:
        """The volume the engine would generate must fit the request and the manifest ceiling."""
        implied = implied_volume_bytes(
            manifest.tool.tool_type,
            input_kind=req.input_kind,
            rate_pps=rate_pps,
            duration_seconds=engine_seconds,
            stream_count=len(req.ports),
        )
        if implied is None:
            return (
                "volume_unverifiable",
                f"no volume model for tool type {manifest.tool.tool_type}; the implied volume "
                "cannot be checked",
            )
        ceiling = manifest.policy.safety_limits.max_volume_bytes
        bounds = ((req.volume_bytes, "requested volume budget"), (ceiling, "adapter ceiling"))
        for bound, what in bounds:
            if bound is not None and implied > bound:
                return (
                    "volume_exceeded",
                    f"implied volume {implied} bytes (rate x {engine_seconds}s x frame size) "
                    f"exceeds the {what} of {bound} bytes",
                )
        return None

    @staticmethod
    def _rate_problem(manifest: CapabilityManifest, rate_pps: int | None) -> tuple[str, str] | None:
        if rate_pps is None:
            return None
        bounds = manifest.inputs.rate_pps
        if bounds is not None:
            low, high = bounds
            if not low <= rate_pps <= high:
                return (
                    "rate_unsupported",
                    f"rate {rate_pps} pps is outside the adapter's [{low}, {high}] pps",
                )
        capacity = manifest.tool.capacity.get("rate_pps")
        if capacity is not None and rate_pps > capacity:
            return (
                "capacity_exceeded",
                f"rate {rate_pps} pps exceeds the adapter capacity of {capacity} pps",
            )
        return None

    def _select(
        self,
        req: StimulusRequirement,
        rule: BindingRule,
        eligible: list[tuple[RegisteredAdapter, bool]],
        override_name: str | None,
    ) -> tuple[RegisteredAdapter, bool] | None:
        if override_name is not None:
            for entry, is_preferred in eligible:
                if entry.name == override_name:
                    return entry, is_preferred
            raise _OverrideRejected(
                Rejection(
                    code="override_not_eligible",
                    reason=(
                        f"override {override_name} for requirement {req.id} is not in the "
                        "eligible set"
                    ),
                    subject=req.id,
                    details={
                        "requested": override_name,
                        "eligible": tuple(sorted(e.name for e, _ in eligible)),
                    },
                )
            )
        if not eligible:
            return None
        return eligible[0]

    def _make_binding(
        self,
        req: StimulusRequirement,
        test_case: TestCase,
        rule: BindingRule,
        entry: RegisteredAdapter,
        is_preferred: bool,
        override_name: str | None,
        topology: Topology,
        variant: TestCaseVariant,
        rejected: tuple[RejectedCandidate, ...],
    ) -> RequirementBinding:
        source_nodes = self._role_nodes(topology, req.source_role)
        dest_nodes = self._role_nodes(topology, req.destination_role)
        if req.target_os:
            eligible_nodes = self._os_eligible(req, self._target_nodes(req, topology))
            dest_nodes = tuple(sorted(n.id for n in eligible_nodes))
        inspection = self._inspection_node(req, topology) if req.require_inspection else None
        rate = self._effective_rate(req, variant)
        duration = self._effective_duration(req, variant)
        override_used = override_name == entry.name
        fallback_used = entry.name != rule.preferred
        rationale: list[str] = []
        if override_used:
            rationale.append(
                f"authorized override selected {entry.name} {entry.version} from the eligible set"
            )
        elif fallback_used:
            preferred_reason = next(
                (c.reason for c in rejected if c.adapter == rule.preferred),
                "the preferred engine was not eligible",
            )
            rationale.append(
                f"rule {rule.id}: preferred {rule.preferred} not used ({preferred_reason}); "
                f"fell back to {entry.name} {entry.version}"
            )
        else:
            rationale.append(
                f"rule {rule.id} selected preferred engine {entry.name} {entry.version}"
            )
        wanted_caps = sorted(set(req.capabilities) | set(rule.required_capabilities))
        rationale.append(
            f"accepts {req.input_kind.value}; capabilities {', '.join(wanted_caps) or 'none'} met"
        )
        if req.target_os:
            rationale.append(
                f"target OS {', '.join(req.target_os)} satisfied by node(s) {', '.join(dest_nodes)}"
            )
        rationale.append(f"control class {test_case.control_class.value} matches the topology")
        return RequirementBinding(
            requirement_id=req.id,
            input_kind=req.input_kind,
            binding_rule=rule.id,
            adapter=entry.manifest.pin(),
            preferred=rule.preferred,
            fallback_used=fallback_used,
            override_used=override_used,
            source_role=req.source_role,
            destination_role=req.destination_role,
            source_nodes=source_nodes,
            destination_nodes=dest_nodes,
            inspection_node=inspection,
            profile=req.profile,
            rate_ceiling_pps=rate,
            duration_seconds=duration,
            volume_bytes=req.volume_bytes,
            expected_telemetry=req.expected_telemetry,
            rationale=tuple(rationale),
            rejected=rejected,
        )

    @staticmethod
    def _role_nodes(topology: Topology, role: NodeRole | None) -> tuple[str, ...]:
        if role is None:
            return ()
        return tuple(sorted(n.id for n in topology.nodes_with_role(role)))

    @staticmethod
    def _effective_rate(req: StimulusRequirement, variant: TestCaseVariant) -> int | None:
        override = getattr(variant, "rate_pps", None)
        return override if override is not None else req.rate_pps

    @staticmethod
    def _effective_duration(req: StimulusRequirement, variant: TestCaseVariant) -> int | None:
        override = getattr(variant, "duration_seconds", None)
        return override if override is not None else req.duration_seconds

    # -- plan assembly -----------------------------------------------------------------

    def _build_plan(
        self,
        revision: TestCaseRevision,
        variant_id: str,
        topology_rev: TopologyRevision,
        test_case: TestCase,
        variant: TestCaseVariant,
        bindings: list[RequirementBinding],
        correlation: str,
        request: ResolveRequest,
        at: datetime,
    ) -> tuple[StimulusPlan | None, Rejection | None]:
        """Build the plan once, with its real safety decision; or return the denial."""
        assert topology_rev.number is not None
        topology = topology_rev.topology
        stimulus_seconds = self._stimulus_seconds(bindings, variant)
        phases = (
            PhaseWindow(phase=RunPhase.BASELINE, duration_seconds=BASELINE_SECONDS),
            PhaseWindow(phase=RunPhase.STIMULUS, duration_seconds=stimulus_seconds),
            PhaseWindow(phase=RunPhase.RECOVERY, duration_seconds=RECOVERY_SECONDS),
            PhaseWindow(phase=RunPhase.COOLDOWN, duration_seconds=COOLDOWN_SECONDS),
        )
        total = sum(p.duration_seconds for p in phases)
        rates = [b.rate_ceiling_pps for b in bindings if b.rate_ceiling_pps is not None]
        volumes = [b.volume_bytes for b in bindings if b.volume_bytes is not None]
        durations = [b.duration_seconds for b in bindings if b.duration_seconds is not None]
        limits = RunLimits(
            max_duration_seconds=total,
            max_rate_pps=max(rates) if rates else None,
            max_volume_bytes=sum(volumes) if volumes else None,
        )
        pins = sorted(
            {(b.adapter.name, b.adapter.version): b.adapter for b in bindings}.values(),
            key=lambda p: (p.name, p.version),
        )
        telemetry = tuple(sorted({t for b in bindings for t in b.expected_telemetry}))
        egress_context = request.egress_context or EgressContext(
            tenant=topology_rev.tenant, approved=topology.egress.allow
        )
        egress_decision = self._policy.evaluate_egress_rules(topology.egress.allow, egress_context)
        plan_id = self._ids.new_id(IdPrefix.STIMULUS_PLAN)
        fields: dict[str, Any] = {
            "id": plan_id,
            "test_case": revision.ref(variant_id),
            "topology_revision": RevisionRef(
                id=topology_rev.id,
                number=topology_rev.number,
                content_hash=topology_rev.content_hash,
            ),
            "tenant": topology_rev.tenant,
            "scenario_family": test_case.scenario_family,
            "control_class": test_case.control_class,
            "safety_class": test_case.safety_class,
            "enforcement_mode": request.enforcement_mode,
            "bindings": tuple(bindings),
            "adapters": tuple(pins),
            "phases": phases,
            "limits": limits,
            "expected_telemetry": telemetry,
            "egress_decision": egress_decision,
            "resolved_by": request.requested_by,
            "resolved_at": self._clock.now(),
            "correlation_id": correlation,
        }
        # The plan hash excludes the derived decisions (an approval binds to it), so a fully
        # validated draft carrying the egress decision as a stand-in yields the final hash.
        draft = StimulusPlan(**fields, safety_decision=egress_decision)
        subject_hash = draft.compute_hash()
        context = SafetyContext(
            subject_type="stimulus_plan",
            subject_id=plan_id,
            subject_hash=subject_hash,
            tenant=topology_rev.tenant,
            safety_class=test_case.safety_class,
            requested_by=request.requested_by,
            targets=tuple(sorted({n for b in bindings for n in b.destination_nodes})),
            duration_seconds=max(durations) if durations else None,
            rate_pps=max(rates) if rates else None,
            range_isolated=self._range_isolated(topology),
        )
        decision = self._policy.evaluate_safety(context, (), at=at)
        if decision.denied:
            return None, Rejection(
                code="safety_denied",
                reason=f"{test_case.safety_class.value}: {decision.reasons[0]}",
                subject=test_case.id,
                decision=decision,
            )
        plan = draft.evolve(
            safety_decision=decision,
            approval_requirement=decision if decision.needs_approval else None,
        )
        return plan, None

    @staticmethod
    def _range_isolated(topology: Topology) -> bool:
        """Isolated only with no egress allowances and no external enclave (fail closed)."""
        has_enclave = any(n.type is NodeType.EXTERNAL_ENCLAVE for n in topology.nodes)
        return not topology.egress.allow and not has_enclave

    def _plan_stimulus_seconds(self, test_case: TestCase, variant: TestCaseVariant) -> int:
        """The stimulus window the plan will carry (same rule as :meth:`_stimulus_seconds`)."""
        override = getattr(variant, "duration_seconds", None)
        if override is not None:
            return int(override)
        durations = [
            d
            for d in (self._effective_duration(r, variant) for r in test_case.requirements)
            if d is not None
        ]
        return max(durations) if durations else DEFAULT_STIMULUS_SECONDS

    @staticmethod
    def _stimulus_seconds(bindings: list[RequirementBinding], variant: TestCaseVariant) -> int:
        override = getattr(variant, "duration_seconds", None)
        if override is not None:
            return int(override)
        durations = [b.duration_seconds for b in bindings if b.duration_seconds is not None]
        return max(durations) if durations else DEFAULT_STIMULUS_SECONDS

    # -- audit -------------------------------------------------------------------------

    def _audited(
        self, resolution: Resolution, test_case: TestCase, tenant: str, correlation: str
    ) -> Resolution:
        outcome = {
            ResolutionStatus.RESOLVED: AuditOutcome.SUCCESS,
            ResolutionStatus.NEEDS_AUTHORING: AuditOutcome.FAILURE,
            ResolutionStatus.REJECTED: AuditOutcome.DENIED,
        }[resolution.status]
        details: dict[str, object] = {"status": resolution.status.value}
        if resolution.plan is not None:
            details["stimulus_plan"] = resolution.plan.id
            details["adapters"] = [f"{p.name}@{p.version}" for p in resolution.plan.adapters]
            details["approval_required"] = resolution.plan.needs_approval
        if resolution.unmet:
            details["unmet"] = [u.requirement_id for u in resolution.unmet]
        if resolution.rejections:
            details["rejections"] = [r.code for r in resolution.rejections]
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor="stimulus-resolver",
                action="testcase.resolve",
                subject_type="test_case",
                subject_id=test_case.id,
                tenant=tenant,
                correlation_id=correlation,
                outcome=outcome,
                details=details,
            )
        )
        return resolution
