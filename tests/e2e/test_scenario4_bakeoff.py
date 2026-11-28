"""Scenario 4 (plan 10.4): security-product bake-off and live-fire POC, two candidates.

Over the HTTP API (POC routes, mock provider). Two candidate IPS products each get their own
reservation and range; both runs are prepared from one pinned manifest, executed in separate
range runs, qualified, compared, and each range is closed out in the mandated order.

From the scenario's "Safeguards": the charter gates everything (an unapproved charter
provisions nothing), observe-only comes first and enforcement only through an explicit gate,
drift of the product baseline stops further runs, candidates never share a range, a run
outside the charter creates nothing, and evidence survives teardown.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH

from .harness import (
    NET_APPROVER,
    OPERATOR,
    SEC_APPROVER,
    TRAINER,
    World,
    approve_run,
    approved_revision,
    assert_clean_world,
    held_reservation,
    resolve,
    world,
)
from .poc_support import (
    BENIGN,
    LICENCE,
    NEGATIVE,
    SECRET_REF,
    charter_content,
    healthy_readings,
)


def approved_charter(w: World, revision_id: str) -> str:
    api = w.api
    created = api.post(
        "/poc/charters",
        TRAINER,
        {"charter": charter_content(), "topology_revision_id": revision_id},
    )
    assert created.status_code == 201, created.text
    charter_id = created.json()["id"]
    assert api.post(f"/poc/charters/{charter_id}/submit", TRAINER).status_code == 200
    for who, role in ((SEC_APPROVER, "security_approver"), (NET_APPROVER, "network_approver")):
        done = api.post(f"/poc/charters/{charter_id}/approve", who, {"role": role})
        assert done.status_code == 200, done.text
    return charter_id


def enter_window(w: World, days: int = 1) -> None:
    w.clock.set(DEFAULT_EPOCH + timedelta(days=days, hours=1))


def provision_session(w: World, reservation_id: str, charter_id: str) -> str:
    job = w.api.job(
        w.api.post(
            f"/poc/reservations/{reservation_id}/provision", TRAINER, {"charter_id": charter_id}
        ),
        TRAINER,
    )
    assert job["status"] == "succeeded", job
    return str(job["result"]["range_id"])


def close_out(w: World, reservation_id: str, range_id: str) -> dict[str, Any]:
    """The closeout steps, in the mandated order, ending in a released, archived range."""
    api = w.api
    base = f"/poc/reservations/{reservation_id}/closeout"
    assert api.post(f"{base}/revoke-vendor-access", OPERATOR).status_code == 200
    assert api.post(f"{base}/evidence-retained", OPERATOR).status_code == 200
    reset = w.api.job(api.post(f"/ranges/{range_id}/reset", TRAINER), TRAINER)
    assert reset["status"] == "succeeded", reset
    assert api.post(f"{base}/restore", OPERATOR, {}).status_code == 200
    assert (
        api.post(f"{base}/secrets-removed", OPERATOR, {"removed": [SECRET_REF]}).status_code == 200
    )
    assert api.post(f"{base}/licences-removed", OPERATOR, {"removed": [LICENCE]}).status_code == 200
    released = api.job(api.post(f"{base}/release", OPERATOR), OPERATOR)
    assert released["status"] == "succeeded", released
    assert released["result"]["state"] == "archived"
    assert released["result"]["closeout_complete"] is True
    return dict(released["result"])


def test_two_candidates_are_compared_on_one_pinned_manifest(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        api = w.api
        revision = approved_revision(w)
        held_a = held_reservation(w, revision["id"])
        held_b = held_reservation(w, revision["id"])
        plan_a = resolve(w, held_a["id"], BENIGN)
        enter_window(w)

        # step 1: the charter gates everything; an unapproved charter provisions nothing
        draft = api.post(
            "/poc/charters",
            TRAINER,
            {"charter": charter_content(), "topology_revision_id": revision["id"]},
        ).json()
        refused = api.post(
            f"/poc/reservations/{held_a['id']}/provision", TRAINER, {"charter_id": draft["id"]}
        )
        assert refused.status_code == 403 and refused.json()["code"] == "charter_not_submitted"
        assert api.get("/ranges", OPERATOR).json()["count"] == 0
        assert w.provider_owned() == []
        charter_id = draft["id"]
        assert api.post(f"/poc/charters/{charter_id}/submit", TRAINER).status_code == 200
        for who, role in ((SEC_APPROVER, "security_approver"), (NET_APPROVER, "network_approver")):
            assert (
                api.post(f"/poc/charters/{charter_id}/approve", who, {"role": role}).status_code
                == 200
            )

        # step 2: an isolated environment per candidate (separate reservations and ranges)
        range_a = provision_session(w, held_a["id"], charter_id)
        range_b = provision_session(w, held_b["id"], charter_id)
        assert range_a != range_b
        assert api.get(f"/ranges/{range_a}", OPERATOR).json()["reservation_id"] == held_a["id"]

        # step 3 and safeguard "observe-only first": negative stimulus is closed until the
        # baseline is recorded healthy, and enforcement stays closed until its own gate
        for held in (held_a, held_b):
            gate = api.get(f"/poc/reservations/{held['id']}/gate", TRAINER).json()
            assert gate["passed"] is False and "poc.baseline_healthy" in gate["failed"]
            enforcement = api.post(f"/poc/reservations/{held['id']}/enforcement/enable", OPERATOR)
            assert enforcement.status_code == 403
            base = api.post(
                f"/poc/reservations/{held['id']}/baseline",
                OPERATOR,
                {"readings": healthy_readings()},
            )
            assert base.status_code == 200 and base.json()["baseline_healthy"] is True

        # step 4: one pinned manifest, a separate range run per candidate
        body = {
            "charter_id": charter_id,
            "test_case_id": BENIGN,
            "seed": 5,
            "candidates": [
                {
                    "id": "cand-a",
                    "vendor": "acme",
                    "product": "shield",
                    "version": "7.2.1",
                    "reservation_id": held_a["id"],
                    "starts_at": w.clock.now().isoformat(),
                },
                {
                    "id": "cand-b",
                    "vendor": "globex",
                    "product": "guard",
                    "version": "4.0",
                    "reservation_id": held_b["id"],
                    # candidates run one after another on the shared clock: own windows
                    "starts_at": (w.clock.now() + timedelta(hours=1)).isoformat(),
                },
            ],
        }
        shared = api.post(
            "/poc/bakeoffs",
            TRAINER,
            {
                **body,
                "candidates": [
                    body["candidates"][0],
                    {**body["candidates"][1], "reservation_id": held_a["id"]},
                ],
            },
        )
        assert shared.status_code == 409 and shared.json()["code"] == "bakeoff_candidates_invalid"
        created = api.post("/poc/bakeoffs", TRAINER, body)
        assert created.status_code == 201, created.text
        bakeoff = created.json()
        assert set(bakeoff["runs"]) == {"cand-a", "cand-b"}
        assert bakeoff["runs"]["cand-a"] != bakeoff["runs"]["cand-b"]

        # nothing is compared around a run that has not closed
        early = api.post(f"/poc/bakeoffs/{bakeoff['id']}/compare", TRAINER)
        assert early.status_code == 409 and early.json()["code"] == "evidence_not_ready"

        # steps 5-6: each candidate's run executes in its own range and closes valid
        closed: dict[str, dict[str, Any]] = {}
        for cand_id, run_id in sorted(bakeoff["runs"].items()):
            run = api.get(f"/runs/{run_id}", TRAINER).json()
            approve_run(w, run)
            starts = w.services.controller.get(run_id).request.starts_at
            w.clock.set(max(w.clock.now(), starts))
            job = api.job(api.post(f"/poc/runs/{run_id}/start", TRAINER), TRAINER)
            assert job["status"] == "succeeded", job["error"]
            closed[cand_id] = api.get(f"/runs/{run_id}", TRAINER).json()
            assert closed[cand_id]["state"] == "closed"
            assert closed[cand_id]["result"]["validity"] == "valid"
            assert closed[cand_id]["result"]["package_verified"] is True
        assert closed["cand-a"]["range_id"] == range_a and closed["cand-b"]["range_id"] == range_b
        # the same manifest inputs were pinned for both
        assert (
            closed["cand-a"]["test_case"]["content_hash"]
            == closed["cand-b"]["test_case"]["content_hash"]
        )

        # step 7: qualify and compare; the report pins its inputs
        report = api.post(f"/poc/bakeoffs/{bakeoff['id']}/compare", TRAINER)
        assert report.status_code == 200, report.text
        compared = report.json()["report"]
        assert {c["candidate_id"] for c in compared["candidates"]} == {"cand-a", "cand-b"}
        assert all(c["validity"] == "valid" for c in compared["candidates"])
        assert compared["pinned_hash"].startswith("sha256:")

        # closeout per candidate: access revoked, evidence kept, DUT restored, secrets and
        # licences removed, then the range is released
        for held, range_id in ((held_a, range_a), (held_b, range_b)):
            early_release = api.post(f"/poc/reservations/{held['id']}/closeout/release", OPERATOR)
            assert early_release.status_code == 409
            assert early_release.json()["code"] == "closeout_steps_open"
            close_out(w, held["id"], range_id)
        # evidence survives teardown and still verifies (invariant 5)
        for run in closed.values():
            evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
            assert evidence["verified"] is True and evidence["validity"] == "valid"
        actions = {r.event.action for r in w.services.audit.query(tenant="tenant-a")}
        assert {
            "poc.charter.create",
            "poc.session.open",
            "poc.run.request",
            "poc.run.result",
        } <= actions
        assert plan_a["status"] == "resolved"
        assert_clean_world(w)


def test_a_run_outside_the_charter_creates_nothing_and_drift_stops_runs(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        api = w.api
        revision = approved_revision(w)
        held = held_reservation(w, revision["id"])
        plan = resolve(w, held["id"], BENIGN)
        enter_window(w)
        charter_id = approved_charter(w, revision["id"])
        range_id = provision_session(w, held["id"], charter_id)
        base = f"/poc/reservations/{held['id']}"
        assert (
            api.post(f"{base}/baseline", OPERATOR, {"readings": healthy_readings()}).status_code
            == 200
        )

        # a case the charter did not permit is refused before any run exists
        outside = resolve(w, held["id"], "tcs_ipsPcapReplay")
        assert outside["status"] == "resolved"
        before = api.get("/runs", TRAINER).json()["count"]
        refused = api.post(
            f"{base}/runs", TRAINER, {"stimulus_plan_id": outside["plan_id"], "seed": 1}
        )
        assert refused.status_code in (403, 409, 422), refused.text
        assert api.get("/runs", TRAINER).json()["count"] == before

        # "product configuration drifts": negative stimulus needs a healthy baseline, so once
        # the baseline is revoked no new negative run can even be requested
        negative = resolve(w, held["id"], NEGATIVE)
        assert negative["status"] == "resolved"
        allowed = api.post(
            f"{base}/runs", TRAINER, {"stimulus_plan_id": negative["plan_id"], "seed": 1}
        )
        assert allowed.status_code == 201, allowed.text
        approve_run(w, allowed.json())
        job = api.job(api.post(f"/poc/runs/{allowed.json()['id']}/start", TRAINER), TRAINER)
        assert job["status"] == "succeeded", job["error"]
        drift = api.post(f"{base}/baseline/revoke", OPERATOR, {"reason": "policy drift"})
        assert drift.status_code == 200 and drift.json()["baseline_healthy"] is False
        runs_before = api.get("/runs", TRAINER).json()["count"]
        stopped = api.post(
            f"{base}/runs", TRAINER, {"stimulus_plan_id": negative["plan_id"], "seed": 2}
        )
        assert stopped.status_code in (403, 409), stopped.text
        assert api.get("/runs", TRAINER).json()["count"] == runs_before
        gate = api.get(f"{base}/gate", TRAINER).json()
        assert gate["passed"] is False and "poc.baseline_healthy" in gate["failed"]
        assert plan["status"] == "resolved"
        close_out(w, held["id"], range_id)
        assert_clean_world(w)
