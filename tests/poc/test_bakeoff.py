"""Acceptance 4: two candidates receive manifests identical in every pinned field, in
separate ranges; the comparison refuses mismatched pins and non-valid evidence. Candidates
must each resolve with no control-class or OS mismatch (T25 resolver codes)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.domain import ConflictError, ControlClass, EvidenceValidity, RunState
from cyberrange.evidence import Scorecard
from cyberrange.poc import (
    BakeOffCandidate,
    BakeOffRefusedError,
    CandidateRun,
    EvidenceNotValidError,
    OutsideCharterError,
    PinMismatchError,
    PinnedInputs,
    differing_fields,
    pinned_inputs,
)
from cyberrange.runs import SafetyThresholds
from cyberrange.testcases import Rejection, Resolution, ResolutionStatus

from ._world import (
    CREATOR,
    OPERATOR,
    RESERVATION,
    RESERVATION_2,
    make_charter,
)

IPS = ControlClass.IPS
CASE = "tcs_ipsBaselineHttp"
CANDIDATES = (
    BakeOffCandidate(
        id="cand-a", vendor="acme", product="shield", version="1.0", reservation_id=RESERVATION
    ),
    BakeOffCandidate(
        id="cand-b", vendor="globex", product="guard", version="2.0", reservation_id=RESERVATION_2
    ),
)


def setup(world, **charter_overrides):
    """Two ranges (sessions) under one approved charter; returns the charter."""
    revision = world.revision(IPS)
    charter = make_charter(IPS, topology=revision, **charter_overrides)
    world.open_session(IPS, reservation_id=RESERVATION, charter=charter)
    world.open_session(IPS, reservation_id=RESERVATION_2, charter=charter)
    world.sessions.attach_range(RESERVATION, "rng_000001", actor=CREATOR)
    world.sessions.attach_range(RESERVATION_2, "rng_000002", actor=CREATOR)
    return charter


def prepare(world, charter, key="bo-1", **kw):
    revision = world.revision(IPS)
    now = world.clock.now()
    args = {
        "charter_id": charter.id,
        "candidates": CANDIDATES,
        "revisions": {c.id: revision for c in CANDIDATES},
        "test_case_id": CASE,
        "requested_by": CREATOR,
        "site": "lab-1",
        "seed": 7,
        "starts_at": {"cand-a": now, "cand-b": now + timedelta(hours=1)},
        "idempotency_key": key,
    }
    args.update(kw)
    from cyberrange.adapters.testing import SITE

    args["site"] = SITE
    return world.bakeoff.prepare(**args)


def run_all(world, prep, *, only=None):
    runs = {}
    for cid, request in prep.requests.items():
        if only and cid not in only:
            continue
        record = world.sessions.request_run(request)
        world.run.approve(record.id)
        if world.clock.now() < request.starts_at:
            world.clock.set(request.starts_at)
        record = world.sessions.start_run(record.id, actor=OPERATOR)
        runs[cid] = record
    return runs


def scorecard(world, record) -> Scorecard:
    return Scorecard.parse(world.run.package_json(record, "scorecard.json"))


def candidate_runs(world, runs):
    return [CandidateRun(cid, rec, scorecard(world, rec)) for cid, rec in runs.items()]


# ---- identical pinned inputs in separate ranges --------------------------------------


def test_candidates_get_manifests_identical_in_every_pinned_field(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    a, b = prep.requests["cand-a"], prep.requests["cand-b"]
    # the requests differ only in range, reservation and idempotency key
    assert a.reservation_id != b.reservation_id and a.range_id != b.range_id
    assert a.idempotency_key != b.idempotency_key
    assert a.plan.compute_hash() == b.plan.compute_hash()
    assert a.seed == b.seed == 7 and a.thresholds == b.thresholds

    runs = run_all(world, prep)
    assert all(r.state is RunState.CLOSED for r in runs.values())
    ma, mb = (runs[c].manifest for c in ("cand-a", "cand-b"))
    pa, pb = pinned_inputs(ma), pinned_inputs(mb)
    assert pa == pb and pa.compute_hash() == pb.compute_hash()
    assert differing_fields(pa, pb) == ()
    # every pinned field is identical (named so a new field cannot be forgotten)
    for field in PinnedInputs.model_fields:
        assert getattr(pa, field) == getattr(pb, field), field
    assert set(PinnedInputs.model_fields) >= {
        "topology",
        "test_case",
        "stimulus_plan_hash",
        "adapters",
        "profiles",
        "seed",
        "limits",
        "policy",
        "phases",
        "parameters",
    }
    # ... while the per-run fields legitimately differ: separate ranges, never a shared chain
    assert ma.run_id != mb.run_id and ma.reservation_id != mb.reservation_id
    assert ma.correlation_id != mb.correlation_id
    assert ma.compute_hash() != mb.compute_hash()
    assert ma.parameters["range_id"] != mb.parameters["range_id"]
    assert "range_id" not in pa.parameters


def test_prepare_is_idempotent_and_conflicts_on_changed_content(world) -> None:
    charter = setup(world)
    first = prepare(world, charter)
    again = prepare(world, charter)
    assert again.spec == first.spec
    assert {k: r.idempotency_key for k, r in again.requests.items()} == {
        k: r.idempotency_key for k, r in first.requests.items()
    }
    with pytest.raises(ConflictError) as err:
        prepare(world, charter, seed=8)
    assert err.value.code == "bakeoff_idempotency_conflict"
    # the same requests never create a second run
    runs = run_all(world, first)
    again_runs = run_all(world, again)
    assert {k: v.id for k, v in runs.items()} == {k: v.id for k, v in again_runs.items()}


def test_prepare_refuses_shared_ranges_and_bad_candidate_sets(world) -> None:
    charter = setup(world)
    revision = world.revision(IPS)
    same_res = (CANDIDATES[0], CANDIDATES[1].evolve(reservation_id=RESERVATION))
    with pytest.raises(BakeOffRefusedError) as err:
        prepare(world, charter, candidates=same_res)
    assert err.value.code == "bakeoff_candidates_invalid"
    assert any("share a reservation" in p for p in err.value.details["problems"])

    with pytest.raises(BakeOffRefusedError):
        prepare(world, charter, candidates=CANDIDATES[:1], revisions={"cand-a": revision})
    with pytest.raises(BakeOffRefusedError):
        prepare(world, charter, revisions={"cand-a": revision})  # no revision for cand-b

    # two sessions sharing one range id
    world.store.replace(
        "session",
        RESERVATION_2,
        world.sessions.get(RESERVATION_2, tenant="tenant-a").evolve(range_id="rng_000001"),
    )
    with pytest.raises(BakeOffRefusedError) as err:
        prepare(world, charter, key="bo-2")
    assert "two candidates share one range" in err.value.details["problems"]


def test_prepare_refuses_a_candidate_whose_range_is_under_another_charter(world) -> None:
    charter = setup(world)
    other = make_charter(IPS, charter_id="poc_000002", title="other", topology=world.revision(IPS))
    world.approve_charter(other)
    with pytest.raises(BakeOffRefusedError) as err:
        prepare(world, other)
    assert any("different charter" in p for p in err.value.details["problems"])
    assert charter.id != other.id


def test_test_case_outside_the_charter_cannot_be_bake_off(world) -> None:
    charter = setup(world)
    with pytest.raises(OutsideCharterError):
        prepare(world, charter, test_case_id="tcs_ipsPcapReplay")


def test_every_candidate_must_resolve_with_no_control_class_or_os_mismatch(world) -> None:
    # An IDS case permitted by an IPS charter: the T12/T25 resolver rejects it on the IPS
    # range with its control-class code, so the whole bake-off is refused.
    charter = setup(world, permitted_test_cases=("tcs_idsScanDetection", CASE))
    with pytest.raises(BakeOffRefusedError) as err:
        prepare(world, charter, test_case_id="tcs_idsScanDetection")
    assert err.value.code == "candidate_not_resolvable"
    assert set(err.value.details["candidates"]) == {"cand-a", "cand-b"}
    assert "control_class_mismatch" in err.value.details["candidates"]["cand-a"]


class OneCandidateRejected:
    """Delegates to the real resolver but rejects the Nth resolution with an OS code."""

    def __init__(self, real, reject_call: int) -> None:
        self._real, self._n, self.calls = real, reject_call, 0

    def resolve(self, request):
        self.calls += 1
        if self.calls == self._n:
            return Resolution(
                status=ResolutionStatus.REJECTED,
                rejections=(Rejection(code="target_os_mismatch", reason="windows-only"),),
            )
        return self._real.resolve(request)


def test_one_unresolvable_candidate_refuses_the_whole_bake_off(world) -> None:
    charter = setup(world)
    world.bakeoff._resolver = OneCandidateRejected(world.run.resolver, 2)
    with pytest.raises(BakeOffRefusedError) as err:
        prepare(world, charter)
    assert err.value.code == "candidate_not_resolvable"
    assert err.value.details["candidates"] == {"cand-b": ["target_os_mismatch"]}
    assert world.run.controller.list_runs() == ()


# ---- comparison ----------------------------------------------------------------------


def test_comparison_across_scorecards_of_identical_valid_runs(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep)
    report = world.bakeoff.compare(prep.spec.id, candidate_runs(world, runs), tenant="tenant-a")
    assert [c.candidate_id for c in report.candidates] == ["cand-a", "cand-b"]
    assert all(c.validity is EvidenceValidity.VALID for c in report.candidates)
    assert report.pinned == pinned_inputs(runs["cand-a"].manifest)
    assert report.pinned_hash == report.pinned.compute_hash()
    # every charter measure is reported per candidate; identical simulated runs tie
    assert set(report.candidates[0].values) == {m.value for m in charter.scorecard.measures}
    assert report.candidates[0].values == report.candidates[1].values
    assert all(set(v) == {"cand-a", "cand-b"} for v in report.leaders.values())
    assert world.events("poc.bakeoff.compare")[-1].outcome.value == "success"


def test_comparison_refuses_mismatched_pins(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep, only={"cand-a"})
    # candidate B is run by hand with a different seed, variant and monitor thresholds
    rogue = world.request(
        CASE,
        "rogue",
        reservation_id=RESERVATION_2,
        seed=99,
        thresholds=SafetyThresholds(max_clock_drift_seconds=3.0),
    )
    # (the controller refuses a bound reservation outside the POC services, T29; a passage
    # stands in for a run made some other way, which is what this comparison must refuse)
    with world.extra["guard"].passage(RESERVATION_2):
        rogue_run = world.run.controller.request_run(rogue)
        world.run.approve(rogue_run.id)
        runs["cand-b"] = world.run.controller.start(rogue_run.id)
    assert runs["cand-b"].result.validity is EvidenceValidity.VALID  # valid, but not comparable
    with pytest.raises(PinMismatchError) as err:
        world.bakeoff.compare(prep.spec.id, candidate_runs(world, runs), tenant="tenant-a")
    assert err.value.code == "bakeoff_pin_mismatch"
    assert {"seed", "parameters"} <= set(err.value.details["fields"])
    assert "cand-b" in err.value.details["candidates"]
    assert any("seed" in a for a in err.value.details["against_spec"])
    assert world.events("poc.bakeoff.compare")[-1].outcome.value == "denied"


def test_comparison_refuses_runs_of_a_different_variant(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep, only={"cand-a"})
    short_plan = world.run.plan(CASE, "short")
    short = world.run.request(short_plan, "short", reservation_id=RESERVATION_2)
    with world.extra["guard"].passage(RESERVATION_2):
        rec = world.run.controller.request_run(short)
        world.run.approve(rec.id)
        runs["cand-b"] = world.run.controller.start(rec.id)
    with pytest.raises(PinMismatchError) as err:
        world.bakeoff.compare(prep.spec.id, candidate_runs(world, runs), tenant="tenant-a")
    assert {"stimulus_plan_hash", "test_case_variant", "phases", "limits"} & set(
        err.value.details["fields"]
    )


def test_comparison_refuses_non_valid_evidence(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep, only={"cand-a"})
    # a traffic-path violation during candidate B's stimulus stops it: INVALID evidence
    world.run.probe.path_violation("gen", "203.0.113.9", world.clock.now() + timedelta(seconds=120))
    runs.update(run_all(world, prep, only={"cand-b"}))
    bad = runs["cand-b"]
    assert bad.result.validity is not EvidenceValidity.VALID
    with pytest.raises(EvidenceNotValidError) as err:
        world.bakeoff.compare(prep.spec.id, candidate_runs(world, runs), tenant="tenant-a")
    assert err.value.code == "bakeoff_evidence_not_valid"
    assert set(err.value.details["candidates"]) == {"cand-b"}
    assert "cand-a" not in err.value.details["candidates"]


def test_comparison_refuses_a_scorecard_that_is_not_the_runs_or_not_valid(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep)
    cards = {cid: scorecard(world, rec) for cid, rec in runs.items()}
    swapped = [
        CandidateRun("cand-a", runs["cand-a"], cards["cand-b"]),
        CandidateRun("cand-b", runs["cand-b"], cards["cand-b"]),
    ]
    with pytest.raises(EvidenceNotValidError) as err:
        world.bakeoff.compare(prep.spec.id, swapped, tenant="tenant-a")
    assert err.value.details["candidates"] == {"cand-a": "scorecard_not_this_run"}
    partial = cards["cand-b"].evolve(overall_validity=EvidenceValidity.PARTIAL)
    forged = [
        CandidateRun("cand-a", runs["cand-a"], cards["cand-a"]),
        CandidateRun("cand-b", runs["cand-b"], partial),
    ]
    with pytest.raises(EvidenceNotValidError) as err:
        world.bakeoff.compare(prep.spec.id, forged, tenant="tenant-a")
    assert err.value.details["candidates"] == {"cand-b": "scorecard_partial"}


def test_comparison_needs_exactly_the_candidates_each_in_its_own_range(world) -> None:
    charter = setup(world)
    prep = prepare(world, charter)
    runs = run_all(world, prep)
    both = candidate_runs(world, runs)
    with pytest.raises(BakeOffRefusedError) as err:
        world.bakeoff.compare(prep.spec.id, both[:1], tenant="tenant-a")
    assert err.value.code == "bakeoff_candidates_mismatch"
    with pytest.raises(BakeOffRefusedError):
        world.bakeoff.compare(prep.spec.id, [both[0], both[0]], tenant="tenant-a")
    with pytest.raises(BakeOffRefusedError):
        world.bakeoff.compare(
            prep.spec.id,
            [both[0], CandidateRun("cand-z", both[1].record, both[1].scorecard)],
            tenant="tenant-a",
        )
    # candidate B presented with candidate A's run: a shared chain, never compared
    shared = [both[0], CandidateRun("cand-b", both[0].record, both[0].scorecard)]
    with pytest.raises(BakeOffRefusedError) as err:
        world.bakeoff.compare(prep.spec.id, shared, tenant="tenant-a")
    assert err.value.code == "bakeoff_shared_range"
    from cyberrange.poc import CharterNotFoundError

    with pytest.raises(CharterNotFoundError):
        world.bakeoff.compare(prep.spec.id, both, tenant="tenant-b")
