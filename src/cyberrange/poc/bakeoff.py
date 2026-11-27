"""Bake-off: N candidates, identical pinned inputs, separate ranges, refusing comparison.

Plan §7 design rule: "pin the topology snapshot, test-case set, input seed, timing, tool
versions, and scorecard before evaluating a candidate. Competing enforcement products must
run in separate, identical test environments rather than in a shared chain."

* :meth:`BakeOffService.prepare` resolves the test case for every candidate with the T12
  resolver (a control-class, OS or any other rejection of *any* candidate refuses the whole
  bake-off, listing every code), requires the same approved topology revision and the same
  stimulus-plan hash for all of them, requires each candidate to have its own reservation
  (and range) under the approved charter (never a shared chain), and builds one
  :class:`~cyberrange.runs.RunRequest` per candidate that differs from the others only in
  reservation, range and idempotency key. Submit them through
  :meth:`PocSessionService.request_run`.
* :func:`pinned_inputs` extracts the **pinned fields** of a run manifest: safety and control
  class, topology and test-case revisions, variant, stimulus-plan hash, targets, adapters
  (name, version, capability hash), profiles, seed, parameters (monitor thresholds,
  enforcement mode; *not* the per-range ``range_id`` and snapshot receipts), limits, policy
  bundle and the phase timeline durations. Run, correlation and reservation IDs, the
  schedule window, approvals and the signature are per-run and not pinned.
* :meth:`BakeOffService.compare` refuses (raises) rather than compares when the candidate
  set is not exactly the bake-off's, a run is not in its candidate's own reservation, the
  pinned fields differ between candidates or from the bake-off's pins
  (:class:`PinMismatchError`), or any candidate's evidence is not ``valid`` -- run result,
  scorecard rollup, verified package, scored stimulus phase
  (:class:`EvidenceNotValidError`). It never drops a candidate and never scores around one.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import Field

from cyberrange.domain import (
    AdapterPin,
    AuditOutcome,
    AuditSink,
    Clock,
    ConfigValue,
    ConflictError,
    ContentHash,
    ControlClass,
    CorrelationId,
    DomainModel,
    EvidenceValidity,
    FrozenMap,
    IdempotencyKey,
    IdFactory,
    IdPrefix,
    Name,
    PhasePlan,
    PolicyRef,
    Principal,
    ProfilePin,
    ReservationId,
    RevisionRef,
    RunLimits,
    RunManifest,
    RunPhase,
    SafetyClass,
    UtcDatetime,
    canonical_hash,
    derive_key,
    prefixed_id,
)
from cyberrange.evidence import Scorecard
from cyberrange.poc._audit import Auditor
from cyberrange.poc.charter import CharterService
from cyberrange.poc.errors import (
    BakeOffRefusedError,
    CharterNotFoundError,
    EvidenceNotValidError,
    OutsideCharterError,
    PinMismatchError,
)
from cyberrange.poc.models import ScoreMeasure
from cyberrange.poc.session import PocSessionService
from cyberrange.poc.store import PocStore
from cyberrange.runs import RunRecord, RunRequest, SafetyThresholds
from cyberrange.testcases import EnforcementMode, ResolveRequest, StimulusPlan, StimulusResolver
from cyberrange.topology import TopologyRevision

K_BAKEOFF = "bakeoff"
BakeOffId = prefixed_id(IdPrefix.POC)

PER_RANGE_PARAMETERS = frozenset({"range_id", "snapshot_receipts"})
"""Manifest parameters that legitimately differ between separate ranges."""

HIGHER_IS_BETTER = frozenset(
    {ScoreMeasure.DETECTION_RATE, ScoreMeasure.PRECISION, ScoreMeasure.TARGET_AVAILABILITY}
)


class BakeOffCandidate(DomainModel):
    """One product under evaluation and the range it gets (never shared)."""

    id: Name
    vendor: Name
    product: Name
    version: Name
    reservation_id: ReservationId


class PinnedInputs(DomainModel):
    """The manifest fields that must be identical for every candidate."""

    safety_class: SafetyClass
    control_class: ControlClass | None
    topology: RevisionRef
    test_case: RevisionRef
    test_case_variant: Name | None
    stimulus_plan_hash: ContentHash
    targets: tuple[Name, ...]
    adapters: tuple[AdapterPin, ...]
    profiles: tuple[ProfilePin, ...]
    seed: int
    parameters: FrozenMap[Name, ConfigValue]
    limits: RunLimits
    policy: PolicyRef
    phases: tuple[PhasePlan, ...]


def pinned_inputs(manifest: RunManifest) -> PinnedInputs:
    """The pinned fields of ``manifest`` (see the module docstring)."""
    return PinnedInputs(
        safety_class=manifest.safety_class,
        control_class=manifest.control_class,
        topology=manifest.topology,
        test_case=manifest.test_case,
        test_case_variant=manifest.test_case_variant,
        stimulus_plan_hash=manifest.stimulus_plan_hash,
        targets=manifest.targets,
        adapters=manifest.adapters,
        profiles=manifest.profiles,
        seed=manifest.seed,
        parameters={k: v for k, v in manifest.parameters.items() if k not in PER_RANGE_PARAMETERS},
        limits=manifest.limits,
        policy=manifest.policy,
        phases=manifest.schedule.phases,
    )


def differing_fields(a: PinnedInputs, b: PinnedInputs) -> tuple[str, ...]:
    """Names of the pinned fields on which ``a`` and ``b`` differ (sorted)."""
    return tuple(
        sorted(name for name in PinnedInputs.model_fields if getattr(a, name) != getattr(b, name))
    )


class BakeOffSpec(DomainModel):
    """A bake-off: what is pinned, who competes, and in which ranges."""

    id: BakeOffId  # type: ignore[valid-type]
    charter_id: str
    charter_hash: ContentHash
    tenant: Name
    idempotency_key: IdempotencyKey
    content_hash: ContentHash
    """Hash of the pins and candidates; a repeated prepare must match it."""
    test_case_id: Name
    variant_id: Name
    stimulus_plan_hash: ContentHash
    topology: RevisionRef
    seed: int
    measures: tuple[ScoreMeasure, ...]
    candidates: tuple[BakeOffCandidate, ...] = Field(min_length=2)
    created_by: Name
    created_at: UtcDatetime
    correlation_id: CorrelationId

    def candidate(self, candidate_id: str) -> BakeOffCandidate:
        for item in self.candidates:
            if item.id == candidate_id:
                return item
        raise BakeOffRefusedError(
            f"no candidate {candidate_id!r} in this bake-off", code="unknown_candidate"
        )


@dataclass(frozen=True)
class BakeOffPreparation:
    """A stored spec and one run request per candidate (identical but for the range)."""

    spec: BakeOffSpec
    requests: Mapping[str, RunRequest]


@dataclass(frozen=True)
class CandidateRun:
    """One candidate's finished run and its scorecard."""

    candidate_id: str
    record: RunRecord
    scorecard: Scorecard


class CandidateResult(DomainModel):
    candidate_id: Name
    vendor: Name
    product: Name
    version: Name
    run_id: Name
    scorecard_id: Name
    validity: EvidenceValidity
    values: FrozenMap[Name, float | None]


class BakeOffReport(DomainModel):
    """The comparison across scorecards (facts and per-measure leaders; no overall winner)."""

    bakeoff_id: str
    charter_id: str
    pinned: PinnedInputs
    pinned_hash: ContentHash
    measures: tuple[ScoreMeasure, ...]
    candidates: tuple[CandidateResult, ...]
    leaders: FrozenMap[Name, tuple[Name, ...]]
    """Measure -> candidates with the best value (ties listed); absent if no value."""


def _measure_value(scorecard: Scorecard, measure: ScoreMeasure) -> float | None:
    score = scorecard.phase(RunPhase.STIMULUS)
    value: float | int | None = None
    detection, throughput = score.detection, score.throughput
    match measure:
        case ScoreMeasure.DETECTION_RATE:
            value = detection.detection_rate if detection else None
        case ScoreMeasure.PRECISION:
            value = detection.precision if detection else None
        case ScoreMeasure.FALSE_POSITIVES:
            value = detection.false_positives if detection else None
        case ScoreMeasure.FALSE_NEGATIVES:
            value = detection.false_negatives if detection else None
        case ScoreMeasure.ALERT_LATENCY_P95_MS:
            value = score.alert_latency.p95_ms if score.alert_latency else None
        case ScoreMeasure.ENFORCEMENT_LATENCY_P95_MS:
            value = score.enforcement_latency.p95_ms if score.enforcement_latency else None
        case ScoreMeasure.PACKET_LOSS_RATIO:
            value = throughput.packet_loss_ratio if throughput else None
        case ScoreMeasure.TARGET_AVAILABILITY:
            value = score.availability.availability if score.availability else None
    return None if value is None else float(value)


class BakeOffService:
    """Prepares and compares bake-offs. See the module docstring."""

    def __init__(
        self,
        *,
        store: PocStore,
        charters: CharterService,
        sessions: PocSessionService,
        resolver: StimulusResolver,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._store = store
        self._charters = charters
        self._sessions = sessions
        self._resolver = resolver
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._lock = threading.RLock()

    def get(self, bakeoff_id: str, *, tenant: str) -> BakeOffSpec:
        spec = self._store.fetch(K_BAKEOFF, bakeoff_id, BakeOffSpec)
        if spec is None or spec.tenant != tenant:
            raise CharterNotFoundError(
                "no such bake-off", code="bakeoff_not_found", details={"bakeoff_id": bakeoff_id}
            )
        return spec

    def prepare(
        self,
        *,
        charter_id: str,
        candidates: Sequence[BakeOffCandidate],
        revisions: Mapping[str, TopologyRevision],
        test_case_id: str,
        requested_by: Principal,
        site: str,
        seed: int,
        starts_at: UtcDatetime | Mapping[str, UtcDatetime],
        idempotency_key: IdempotencyKey,
        variant_id: str | None = None,
        enforcement_mode: EnforcementMode = EnforcementMode.OBSERVATION,
        thresholds: SafetyThresholds | None = None,
        expect_detect: Mapping[str, bool] | None = None,
    ) -> BakeOffPreparation:
        """Resolve, pin and persist a bake-off; returns one run request per candidate.

        ``starts_at`` is one instant for every candidate or a mapping per candidate (the
        schedule window is per run and not a pinned field). Idempotent on ``idempotency_key``
        for identical content (a repeat returns the stored
        spec and equivalent requests; different content is a conflict)."""
        record = self._charters.require_approved(charter_id)
        charter = record.charter
        if record.tenant != requested_by.tenant:
            raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
        if test_case_id not in charter.permitted_test_cases:
            raise OutsideCharterError(
                f"test case {test_case_id} is not permitted by the charter",
                code="test_case_outside_charter",
                details={"test_case": test_case_id},
            )
        problems = self._structure_problems(candidates, revisions)
        sessions = {}
        for cand in candidates:
            session = self._sessions.get(cand.reservation_id, tenant=record.tenant)
            sessions[cand.id] = session
            if session.charter_id != charter_id or session.charter_hash != record.charter_hash:
                problems.append(f"{cand.id}: its reservation is under a different charter")
            revision = revisions.get(cand.id)
            if revision is not None and (
                revision.content_hash != session.topology.content_hash
                or revision.id != session.topology.id
            ):
                problems.append(f"{cand.id}: the topology is not its range's pinned revision")
        ranges = [s.range_id for s in sessions.values() if s.range_id is not None]
        if len(set(ranges)) != len(ranges):
            problems.append("two candidates share one range")
        if problems:
            raise BakeOffRefusedError(
                "the bake-off candidates are not valid: " + "; ".join(problems),
                code="bakeoff_candidates_invalid",
                details={"problems": problems},
            )

        plans: dict[str, StimulusPlan] = {}
        unresolved: dict[str, list[str]] = {}
        for cand in candidates:
            resolution = self._resolver.resolve(
                ResolveRequest(
                    test_case_id=test_case_id,
                    topology_revision=revisions[cand.id],
                    variant_id=variant_id,
                    enforcement_mode=enforcement_mode,
                    requested_by=requested_by.id,
                    site=site,
                )
            )
            if resolution.plan is None:
                unresolved[cand.id] = sorted(
                    [f"{r.code}" for r in resolution.rejections]
                    + [f"needs_authoring:{u.requirement_id}" for u in resolution.unmet]
                )
            else:
                plans[cand.id] = resolution.plan
        if unresolved:
            raise BakeOffRefusedError(
                "a candidate does not resolve; every candidate must resolve with no "
                "control-class, OS or binding rejection: "
                + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(unresolved.items())),
                code="candidate_not_resolvable",
                details={"candidates": {k: v for k, v in sorted(unresolved.items())}},
            )
        hashes = {cid: plan.compute_hash() for cid, plan in plans.items()}
        topologies = {cid: plan.topology_revision for cid, plan in plans.items()}
        if len(set(hashes.values())) != 1 or len(set(topologies.values())) != 1:
            raise PinMismatchError(
                "the candidates' stimulus plans or topology revisions differ",
                details={"fields": ["stimulus_plan_hash", "topology"]},
            )
        first_id = candidates[0].id
        plan = plans[first_id]
        ordered = tuple(sorted(candidates, key=lambda c: c.id))
        content = canonical_hash(
            {
                "charter_hash": record.charter_hash,
                "plan_hash": hashes[first_id],
                "topology": plan.topology_revision,
                "seed": seed,
                "candidates": ordered,
                "measures": charter.scorecard.measures,
            }
        )
        with self._lock:
            unique = f"{record.tenant}|{idempotency_key}"
            existing = self._store.find_unique(K_BAKEOFF, unique, BakeOffSpec)
            if existing is not None:
                if existing.content_hash != content:
                    raise ConflictError(
                        "the idempotency key was already used for a different bake-off",
                        code="bakeoff_idempotency_conflict",
                        details={"bakeoff_id": existing.id},
                    )
                spec = existing
            else:
                spec = BakeOffSpec(
                    id=self._ids.new_id(IdPrefix.POC),
                    charter_id=charter_id,
                    charter_hash=record.charter_hash,
                    tenant=record.tenant,
                    idempotency_key=idempotency_key,
                    content_hash=content,
                    test_case_id=test_case_id,
                    variant_id=plan.test_case.variant_id,
                    stimulus_plan_hash=hashes[first_id],
                    topology=plan.topology_revision,
                    seed=seed,
                    measures=charter.scorecard.measures,
                    candidates=ordered,
                    created_by=requested_by.id,
                    created_at=self._clock.now(),
                    correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                )
                self._store.insert(K_BAKEOFF, spec.id, spec, unique=unique)
                self._emit(
                    spec, requested_by.id, "poc.bakeoff.prepare", {"candidates": len(ordered)}
                )
        requests = {
            cand.id: RunRequest(
                idempotency_key=derive_key("bakeoff-run", spec.id, cand.id),
                requested_by=requested_by,
                plan=plans[cand.id],
                topology_revision=revisions[cand.id],
                reservation_id=cand.reservation_id,
                site=site,
                seed=seed,
                starts_at=starts_at[cand.id] if isinstance(starts_at, Mapping) else starts_at,
                range_id=sessions[cand.id].range_id,
                expect_detect=dict(expect_detect or {}),
                thresholds=thresholds or SafetyThresholds(),
            )
            for cand in ordered
        }
        return BakeOffPreparation(spec=spec, requests=requests)

    @staticmethod
    def _structure_problems(
        candidates: Sequence[BakeOffCandidate], revisions: Mapping[str, TopologyRevision]
    ) -> list[str]:
        problems: list[str] = []
        if len(candidates) < 2:
            problems.append("a bake-off needs at least two candidates")
        ids = [c.id for c in candidates]
        if len(set(ids)) != len(ids):
            problems.append("candidate IDs are not unique")
        reservations = [c.reservation_id for c in candidates]
        if len(set(reservations)) != len(reservations):
            problems.append("candidates share a reservation: each needs its own range")
        for cand in candidates:
            if cand.id not in revisions:
                problems.append(f"{cand.id}: no topology revision supplied")
        extra = sorted(set(revisions) - set(ids))
        if extra:
            problems.append("revisions for unknown candidates: " + ", ".join(extra))
        return problems

    # -- comparison ----------------------------------------------------------------

    def compare(
        self, bakeoff_id: str, runs: Sequence[CandidateRun], *, tenant: str
    ) -> BakeOffReport:
        """Compare candidates' scorecards, or raise (see the module docstring)."""
        spec = self.get(bakeoff_id, tenant=tenant)
        by_candidate = self._candidate_set(spec, runs)
        self._check_ranges(spec, by_candidate)
        pins = {cid: pinned_inputs(run.record.manifest) for cid, run in by_candidate.items()}
        self._check_pins(spec, pins)
        self._check_evidence(spec, by_candidate)
        reference = next(iter(pins.values()))
        results = []
        for cand in spec.candidates:
            run = by_candidate[cand.id]
            values = {m.value: _measure_value(run.scorecard, m) for m in spec.measures}
            results.append(
                CandidateResult(
                    candidate_id=cand.id,
                    vendor=cand.vendor,
                    product=cand.product,
                    version=cand.version,
                    run_id=run.record.id,
                    scorecard_id=run.scorecard.id,
                    validity=run.scorecard.overall_validity,
                    values=values,
                )
            )
        leaders: dict[str, tuple[str, ...]] = {}
        for measure in spec.measures:
            scored = {r.candidate_id: r.values[measure.value] for r in results}
            present = {k: v for k, v in scored.items() if v is not None}
            if not present:
                continue
            best = max(present.values()) if measure in HIGHER_IS_BETTER else min(present.values())
            leaders[measure.value] = tuple(sorted(k for k, v in present.items() if v == best))
        report = BakeOffReport(
            bakeoff_id=spec.id,
            charter_id=spec.charter_id,
            pinned=reference,
            pinned_hash=reference.compute_hash(),
            measures=spec.measures,
            candidates=tuple(results),
            leaders=leaders,
        )
        self._emit(
            spec,
            "poc-service",
            "poc.bakeoff.compare",
            {"report_hash": report.compute_hash(), "candidates": len(results)},
        )
        return report

    def _refuse(
        self, spec: BakeOffSpec, error: Exception, code: str, details: dict[str, Any]
    ) -> Exception:
        self._emit(
            spec,
            "poc-service",
            "poc.bakeoff.compare",
            {"reason_code": code, **{k: str(v)[:500] for k, v in details.items()}},
            outcome=AuditOutcome.DENIED,
        )
        return error

    def _candidate_set(
        self, spec: BakeOffSpec, runs: Sequence[CandidateRun]
    ) -> dict[str, CandidateRun]:
        expected = {c.id for c in spec.candidates}
        given = [r.candidate_id for r in runs]
        problems = []
        if len(set(given)) != len(given):
            problems.append("a candidate was supplied twice")
        if set(given) - expected:
            problems.append("unknown candidate(s): " + ", ".join(sorted(set(given) - expected)))
        if expected - set(given):
            problems.append("missing candidate(s): " + ", ".join(sorted(expected - set(given))))
        if problems:
            raise self._refuse(
                spec,
                BakeOffRefusedError(
                    "the comparison needs exactly the bake-off's candidates, each once: "
                    + "; ".join(problems),
                    code="bakeoff_candidates_mismatch",
                    details={"problems": problems},
                ),
                "bakeoff_candidates_mismatch",
                {"problems": problems},
            )
        return {r.candidate_id: r for r in runs}

    def _check_ranges(self, spec: BakeOffSpec, runs: Mapping[str, CandidateRun]) -> None:
        problems = []
        run_ids = [r.record.id for r in runs.values()]
        if len(set(run_ids)) != len(run_ids):
            problems.append("two candidates share one run")
        for cand in spec.candidates:
            record = runs[cand.id].record
            if record.reservation_id != cand.reservation_id:
                problems.append(f"{cand.id}: the run is not in the candidate's own reservation")
            if record.tenant != spec.tenant:
                problems.append(f"{cand.id}: the run belongs to another tenant")
        if problems:
            raise self._refuse(
                spec,
                BakeOffRefusedError(
                    "candidates must run in separate ranges of their own: " + "; ".join(problems),
                    code="bakeoff_shared_range",
                    details={"problems": problems},
                ),
                "bakeoff_shared_range",
                {"problems": problems},
            )

    def _check_pins(self, spec: BakeOffSpec, pins: Mapping[str, PinnedInputs]) -> None:
        reference_id = spec.candidates[0].id
        reference = pins[reference_id]
        mismatched: dict[str, list[str]] = {}
        for cid, pin in pins.items():
            fields = list(differing_fields(reference, pin))
            if cid == reference_id:
                fields = []
            if fields:
                mismatched[cid] = fields
        pinned_vs_spec = []
        for cid, pin in pins.items():
            if pin.stimulus_plan_hash != spec.stimulus_plan_hash:
                pinned_vs_spec.append(f"{cid}: stimulus_plan_hash")
            if pin.topology != spec.topology:
                pinned_vs_spec.append(f"{cid}: topology")
            if pin.seed != spec.seed:
                pinned_vs_spec.append(f"{cid}: seed")
        if mismatched or pinned_vs_spec:
            fields = sorted({f for fs in mismatched.values() for f in fs})
            raise self._refuse(
                spec,
                PinMismatchError(
                    "the runs' pinned inputs differ, so their scorecards are not comparable: "
                    + "; ".join(
                        [
                            f"{c} differs from {reference_id} in {', '.join(f)}"
                            for c, f in sorted(mismatched.items())
                        ]
                        + pinned_vs_spec
                    ),
                    details={
                        "fields": fields,
                        "candidates": {c: f for c, f in sorted(mismatched.items())},
                        "against_spec": pinned_vs_spec,
                    },
                ),
                "bakeoff_pin_mismatch",
                {"fields": fields},
            )

    def _check_evidence(self, spec: BakeOffSpec, runs: Mapping[str, CandidateRun]) -> None:
        invalid: dict[str, str] = {}
        for cand in spec.candidates:
            run = runs[cand.id]
            record, card = run.record, run.scorecard
            result = record.result
            if not record.is_closed or result is None:
                invalid[cand.id] = "run_not_closed"
            elif result.validity is not EvidenceValidity.VALID:
                invalid[cand.id] = f"run_{result.validity.value}"
            elif not result.package_verified:
                invalid[cand.id] = "package_not_verified"
            elif (
                card.run_id != record.id
                or card.correlation_id != record.correlation_id
                or (result.scorecard_id is not None and result.scorecard_id != card.id)
            ):
                invalid[cand.id] = "scorecard_not_this_run"
            elif card.overall_validity is not EvidenceValidity.VALID:
                invalid[cand.id] = f"scorecard_{card.overall_validity.value}"
            elif not any(
                p.phase is RunPhase.STIMULUS and p.scored and p.validity is EvidenceValidity.VALID
                for p in card.phases
            ):
                invalid[cand.id] = "stimulus_phase_not_scored"
        if invalid:
            raise self._refuse(
                spec,
                EvidenceNotValidError(
                    "evidence is not valid for: "
                    + "; ".join(f"{c} ({r})" for c, r in sorted(invalid.items()))
                    + "; a bake-off never compares around a candidate",
                    details={"candidates": dict(sorted(invalid.items()))},
                ),
                "bakeoff_evidence_not_valid",
                {"candidates": invalid},
            )

    def _emit(
        self,
        spec: BakeOffSpec,
        actor: str,
        action: str,
        details: dict[str, Any],
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="poc_bakeoff",
            subject_id=spec.id,
            tenant=spec.tenant,
            correlation_id=spec.correlation_id,
            outcome=outcome,
            details={"charter_id": spec.charter_id, **details},
        )


__all__ = [
    "K_BAKEOFF",
    "PER_RANGE_PARAMETERS",
    "BakeOffCandidate",
    "BakeOffPreparation",
    "BakeOffReport",
    "BakeOffService",
    "BakeOffSpec",
    "CandidateResult",
    "CandidateRun",
    "PinnedInputs",
    "differing_fields",
    "pinned_inputs",
]
