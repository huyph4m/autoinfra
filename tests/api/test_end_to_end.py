"""Acceptance 1: the whole journey through HTTP only.

template -> topology -> validate -> approve -> reserve -> provision -> resolve -> run ->
evidence -> teardown, each step authorised for the role that does it in practice.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from cyberrange.domain import DEFAULT_EPOCH, Role
from cyberrange.evidence import verify_package_zip

from .conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    EVALUATOR,
    OPERATOR,
    TRAINER,
    Env,
    Who,
    window,
)


def test_template_to_teardown(env: Env, tmp_path: Path) -> None:
    api = env.api

    # catalog and template -> topology document, validated before anything is stored
    templates = api.get("/catalog/templates", AUTHOR).json()
    assert "inline-dut" in {t["id"] for t in templates["items"]}
    expanded = api.post("/catalog/templates/inline-dut/instantiate", AUTHOR, {"variables": {}})
    assert expanded.status_code == 200
    assert expanded.json()["validation"]["ok"] is True
    document = expanded.json()["topology"]
    checked = api.post("/topologies/validate", AUTHOR, {"topology": document})
    assert checked.status_code == 200 and checked.json()["ok"] is True

    # topology: draft -> diagnostics -> approved, frozen revision 1
    draft = api.post("/topologies", AUTHOR, {"topology": document, "comment": "first"})
    assert draft.status_code == 201
    assert draft.headers["location"] == f"/api/v1/revisions/{draft.json()['id']}"
    assert draft.json()["status"] == "draft" and draft.json()["number"] is None
    revision_id = draft.json()["id"]
    assert api.get(f"/revisions/{revision_id}/diagnostics", AUTHOR).json()["ok"] is True
    approved = api.post(f"/revisions/{revision_id}/approve", AUTHOR, {"comment": "ok"})
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved" and approved.json()["number"] == 1
    topology_id = approved.json()["topology_id"]
    revisions = api.get(f"/topologies/{topology_id}/revisions", AUTHOR).json()
    assert [r["number"] for r in revisions["items"]] == [1]

    # reserve: compile the approved revision for a window; pending until approved
    reserved = api.post(
        "/reservations", TRAINER, {"revision_id": revision_id, "window": window(env)}
    )
    assert reserved.status_code == 201, reserved.text
    held = reserved.json()
    reservation_id = held["id"]
    assert held["state"] == "held" and held["approval_status"] == "pending"
    assert held["plan"]["steps"] > 0 and held["allocations"]
    plan = api.get(f"/reservations/{reservation_id}/plan", TRAINER).json()
    assert len(plan["step_details"]) == plan["steps"]

    # provisioning an unapproved reservation is refused, not queued
    early = api.post("/ranges", TRAINER, {"reservation_id": reservation_id})
    assert early.status_code == 409 and early.json()["code"] == "reservation_not_approved"
    approval = api.post(f"/reservations/{reservation_id}/approve", OPERATOR)
    assert approval.status_code == 200 and approval.json()["approval_status"] == "approved"

    # provision: 202 + job, polled to completion; the range is active
    accepted = api.post("/ranges", TRAINER, {"reservation_id": reservation_id})
    job = api.job_of(accepted, TRAINER)
    assert job["status"] == "succeeded" and job["result"]["state"] == "active"
    assert job["result"]["readiness"]["passed"] is True
    range_id = job["result"]["range_id"]
    range_view = api.get(f"/ranges/{range_id}", TRAINER).json()
    assert range_view["state"] == "active" and range_view["checkpoint"] is not None
    assert [r["id"] for r in api.get("/ranges", TRAINER).json()["items"]] == [range_id]
    assert api.post(f"/ranges/{range_id}/reconcile", OPERATOR).json()["clean"] is True

    # resolve: an explained plan, stored for the run
    cases = api.get("/testcases", TRAINER).json()
    assert "tcs_ipsBaselineHttp" in {c["id"] for c in cases["items"]}
    resolved = api.post(
        "/testcases/tcs_ipsBaselineHttp/resolve", TRAINER, {"reservation_id": reservation_id}
    )
    assert resolved.status_code == 200, resolved.text
    resolution = resolved.json()
    assert resolution["status"] == "resolved" and resolution["plan_id"]
    assert resolution["plan"]["bindings"] and all(
        b["rationale"] for b in resolution["plan"]["bindings"]
    )

    # run: the window opens, the run is requested, approved by distinct approvers, started
    env.clock.set(DEFAULT_EPOCH.replace(day=2))
    requested = api.post(
        "/runs",
        TRAINER,
        {"stimulus_plan_id": resolution["plan_id"], "range_id": range_id, "seed": 7},
    )
    assert requested.status_code == 201, requested.text
    run = requested.json()
    assert run["state"] == "draft" and run["signed"] is False
    early_start = api.post(f"/runs/{run['id']}/start", TRAINER)
    assert early_start.status_code == 409 and early_start.json()["code"] == "run_not_approved"
    for role_name in run["approval_required_roles"]:
        approver = Who(f"approver-{role_name}", (Role(role_name),))
        done = api.post(
            f"/runs/{run['id']}/approve",
            approver,
            {"role": role_name, "manifest_hash": run["manifest_hash"]},
        )
        assert done.status_code == 200, done.text
        run = done.json()
    assert run["state"] == "approved" and run["signed"] is True
    started = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert started["status"] == "succeeded", started
    assert started["result"]["state"] == "closed"
    assert started["result"]["validity"] == "valid"

    finished = api.get(f"/runs/{run['id']}", TRAINER).json()
    assert finished["state"] == "closed" and finished["end_condition"] is None
    assert finished["result"]["package_verified"] is True
    assert "package_dir" not in finished["result"]  # a server path never leaves the API
    timeline = api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
    assert timeline["transitions"][-1]["to_state"] == "closed"
    assert {p["phase"] for p in timeline["phases"]} >= {"baseline", "stimulus"}

    # evidence: verified package, scorecard, and a zip that verifies on its own
    evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
    assert evidence["verified"] is True and evidence["validity"] == "valid"
    scorecard = api.get(f"/runs/{run['id']}/scorecard", TRAINER).json()
    assert (
        scorecard["validity"] == "valid" and scorecard["scorecard"]["overall_validity"] == "valid"
    )
    denied = api.get(f"/runs/{run['id']}/evidence/export", TRAINER)
    assert denied.status_code == 403  # trainers view evidence; evaluators and admins export it
    exported = api.get(f"/runs/{run['id']}/evidence/export", EVALUATOR)
    assert exported.status_code == 403  # an evaluator must be a reservation member
    exported = api.get(f"/runs/{run['id']}/evidence/export", ADMIN)
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    archive = tmp_path / "evidence.zip"
    archive.write_bytes(exported.content)
    assert verify_package_zip(archive).ok
    assert "package.json" in zipfile.ZipFile(archive).namelist()

    # teardown: job result carries the lifecycle's own report
    torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    assert torn["status"] == "succeeded", torn
    result = torn["result"]
    assert result["state"] == "archived" and result["reservation_released"] is True
    assert result["reconciliation"]["clean"] is True
    for field in ("already_absent", "empty_evidence_exports", "unverified_steps"):
        assert isinstance(result[field], list)
    assert api.get(f"/ranges/{range_id}", TRAINER).json()["state"] == "archived"
    assert api.get(f"/reservations/{reservation_id}", TRAINER).json()["state"] == "released"
    assert env.services.provider.inventory() == ()

    # the audit trail shows the journey to an auditor, and only this tenant's events
    audit = api.get("/audit", AUDITOR, params={"limit": 500}).json()
    actions = {item["event"]["action"] for item in audit["items"]}
    assert {"topology.submit", "topology.approve", "reservation.create", "run.start"} <= actions
    assert all(item["event"]["tenant"] == "tenant-a" for item in audit["items"])
