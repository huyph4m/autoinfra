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

**No silent fallback:** if any requirement has no eligible approved binding the result is
``NEEDS_AUTHORING`` naming the gap; no plan is produced and nothing is substituted.
"""

from __future__ import annotations

from datetime import datetime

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
    Name,
    NodeRole,
    NullAuditSink,
    PolicyDeniedError,
    RevisionRef,
    RunLimits,
    RunPhase,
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
from cyberrange.topology import ApprovalLookup, RevisionStatus, TopologyGraph, TopologyRevision

BASELINE_SECONDS = 60
RECOVERY_SECONDS = 60
COOLDOWN_SECONDS = 60
DEFAULT_STIMULUS_SECONDS = 120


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
        self._approvals = approvals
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
        if rejections:
            return self._audited(
                Resolution(status=ResolutionStatus.REJECTED, rejections=tuple(rejections)),
                test_case,
                topology_rev.tenant,
                correlation,
            )

        graph = TopologyGraph(topology)
        bindings: list[RequirementBinding] = []
        unmet: list[UnmetRequirement] = []
        for req in test_case.requirements:
            binding, gap = self._bind(req, test_case, variant, topology, graph, request)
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

        plan = self._build_plan(
            revision, variant_id, topology_rev, test_case, variant, bindings, correlation, request
        )
        plan, denial = self._apply_safety(plan, test_case, at)
        if denial is not None:
            return self._audited(
                Resolution(status=ResolutionStatus.REJECTED, rejections=(denial,)),
                test_case,
                topology_rev.tenant,
                correlation,
            )
        return self._audited(
            Resolution(status=ResolutionStatus.RESOLVED, plan=plan),
            test_case,
            topology_rev.tenant,
            correlation,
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
        if self._approvals is not None:
            from cyberrange.topology import Severity, validate_topology

            report = validate_topology(topology, self._approvals)
            errors = tuple(
                sorted({d.code for d in report.diagnostics if d.severity is Severity.ERROR})
            )
            if errors:
                rejections.append(
                    Rejection(
                        code="topology_invalid",
                        reason=f"the topology has validation errors: {', '.join(errors)}",
                        diagnostics=errors,
                    )
                )
        for req in test_case.requirements:
            rejections.extend(self._requirement_topology_problems(req, topology))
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
        variant: object,
        topology: Topology,
        graph: TopologyGraph,
        request: ResolveRequest,
    ) -> tuple[RequirementBinding | None, UnmetRequirement | None]:
        rule = self._match_rule(req, test_case)
        if rule is None:
            return None, UnmetRequirement(
                requirement_id=req.id,
                input_kind=req.input_kind,
                reason=f"no binding rule matches requirement {req.id} ({req.input_kind.value})",
            )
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
            problem = self._eligibility_problem(entry.manifest, req, rule, test_case)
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
            req, rule, entry, is_preferred, override_name, topology, variant, tuple(rejected)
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
    ) -> tuple[str, str] | None:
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
        rate_problem = self._rate_problem(manifest, req)
        if rate_problem is not None:
            return rate_problem
        duration_bounds = manifest.inputs.duration_seconds
        if req.duration_seconds is not None and duration_bounds is not None:
            low, high = duration_bounds
            if not low <= req.duration_seconds <= high:
                return (
                    "duration_unsupported",
                    f"duration {req.duration_seconds}s is outside the adapter's [{low}, {high}]s",
                )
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
    def _rate_problem(
        manifest: CapabilityManifest, req: StimulusRequirement
    ) -> tuple[str, str] | None:
        if req.rate_pps is None:
            return None
        bounds = manifest.inputs.rate_pps
        if bounds is not None:
            low, high = bounds
            if not low <= req.rate_pps <= high:
                return (
                    "rate_unsupported",
                    f"rate {req.rate_pps} pps is outside the adapter's [{low}, {high}] pps",
                )
        capacity = manifest.tool.capacity.get("rate_pps")
        if capacity is not None and req.rate_pps > capacity:
            return (
                "capacity_exceeded",
                f"rate {req.rate_pps} pps exceeds the adapter capacity of {capacity} pps",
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
            raise PolicyDeniedError(
                f"override {override_name} for requirement {req.id} is not in the eligible set",
                code="override_not_eligible",
                details={
                    "requirement": req.id,
                    "requested": override_name,
                    "eligible": [e.name for e, _ in eligible],
                },
            )
        if not eligible:
            return None
        return eligible[0]

    def _make_binding(
        self,
        req: StimulusRequirement,
        rule: BindingRule,
        entry: RegisteredAdapter,
        is_preferred: bool,
        override_name: str | None,
        topology: Topology,
        variant: object,
        rejected: tuple[RejectedCandidate, ...],
    ) -> RequirementBinding:
        source_nodes = self._role_nodes(topology, req.source_role)
        dest_nodes = self._role_nodes(topology, req.destination_role)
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
    def _effective_rate(req: StimulusRequirement, variant: object) -> int | None:
        override = getattr(variant, "rate_pps", None)
        return override if override is not None else req.rate_pps

    @staticmethod
    def _effective_duration(req: StimulusRequirement, variant: object) -> int | None:
        override = getattr(variant, "duration_seconds", None)
        return override if override is not None else req.duration_seconds

    # -- plan assembly -----------------------------------------------------------------

    def _build_plan(
        self,
        revision: TestCaseRevision,
        variant_id: str,
        topology_rev: TopologyRevision,
        test_case: TestCase,
        variant: object,
        bindings: list[RequirementBinding],
        correlation: str,
        request: ResolveRequest,
    ) -> StimulusPlan:
        assert topology_rev.number is not None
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
            tenant=topology_rev.tenant, approved=topology_rev.topology.egress.allow
        )
        egress_decision = self._policy.evaluate_egress_rules(
            topology_rev.topology.egress.allow, egress_context
        )
        plan = StimulusPlan(
            id=self._ids.new_id(IdPrefix.STIMULUS_PLAN),
            test_case=revision.ref(variant_id),
            topology_revision=RevisionRef(
                id=topology_rev.id,
                number=topology_rev.number,
                content_hash=topology_rev.content_hash,
            ),
            tenant=topology_rev.tenant,
            scenario_family=test_case.scenario_family,
            control_class=test_case.control_class,
            safety_class=test_case.safety_class,
            enforcement_mode=request.enforcement_mode,
            bindings=tuple(bindings),
            adapters=tuple(pins),
            phases=phases,
            limits=limits,
            expected_telemetry=telemetry,
            safety_decision=egress_decision,  # placeholder; overwritten below (hash-excluded)
            egress_decision=egress_decision,
            resolved_by=request.requested_by,
            resolved_at=self._clock.now(),
            correlation_id=correlation,
        )
        return plan

    @staticmethod
    def _stimulus_seconds(bindings: list[RequirementBinding], variant: object) -> int:
        override = getattr(variant, "duration_seconds", None)
        if override is not None:
            return int(override)
        durations = [b.duration_seconds for b in bindings if b.duration_seconds is not None]
        return max(durations) if durations else DEFAULT_STIMULUS_SECONDS

    def _apply_safety(
        self, plan: StimulusPlan, test_case: TestCase, at: datetime
    ) -> tuple[StimulusPlan, Rejection | None]:
        subject_hash = plan.compute_hash()
        targets = tuple(sorted({n for b in plan.bindings for n in b.destination_nodes}))
        durations = [b.duration_seconds for b in plan.bindings if b.duration_seconds is not None]
        rates = [b.rate_ceiling_pps for b in plan.bindings if b.rate_ceiling_pps is not None]
        context = SafetyContext(
            subject_type="stimulus_plan",
            subject_id=plan.id,
            subject_hash=subject_hash,
            tenant=plan.tenant,
            safety_class=test_case.safety_class,
            requested_by=plan.resolved_by,
            targets=targets,
            duration_seconds=max(durations) if durations else None,
            rate_pps=max(rates) if rates else None,
            range_isolated=True,
        )
        decision = self._policy.evaluate_safety(context, (), at=at)
        if decision.denied:
            plan = plan.evolve(safety_decision=decision)
            return plan, Rejection(
                code="safety_denied",
                reason=f"{test_case.safety_class.value}: {decision.reasons[0]}",
                subject=test_case.id,
                decision=decision,
            )
        plan = plan.evolve(
            safety_decision=decision,
            approval_requirement=decision if decision.needs_approval else None,
        )
        return plan, None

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
