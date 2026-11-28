"""Scenario 3 (plan 10.3): fine-grained test-case selection and stimulus resolution through
to a scorecard.

Over the HTTP API on the mock provider: the resolver explains its choice (engines, reasoning,
rate caps, phases, evidence sources, approval requirement), refuses incompatible pairs, never
substitutes an unapproved engine (a missing mapping is ``NEEDS_AUTHORING``), the run needs
approvals bound to the manifest hash, baseline/stimulus/recovery/cooldown phases share one
correlation ID, and the scorecard reports a validity (never pass or fail) with a verified,
exportable evidence package. A stop mid-run never produces a ``valid`` result and never
erases the evidence.
"""

from __future__ import annotations

import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.domain import DEFAULT_EPOCH, Principal, Role
from cyberrange.evidence import verify_package_zip
from cyberrange.testcases import ResolutionStatus, ResolveRequest, StimulusResolver

from .harness import (
    ADMIN,
    OPERATOR,
    TRAINER,
    World,
    approve_run,
    approved_revision,
    assert_clean_world,
    held_reservation,
    provision,
    resolve,
    run_to_completion,
    teardown,
    world,
)

BUNDLE = "tcs_bundleIpsEdr"  # TRex baseline + an endpoint technique (inline IPS + endpoint)
BASELINE = "tcs_ipsBaselineHttp"


def active_lab(w: World, template: str = "inline-dut", **variables: Any) -> tuple[Any, ...]:
    revision = approved_revision(w, template, **variables)
    held = held_reservation(w, revision["id"])
    job = provision(w, held["id"])
    assert job["result"]["state"] == "active", job
    return revision, held, job["result"]["range_id"]


def test_the_resolver_explains_its_plan_and_the_run_scores_it(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        api = w.api
        _, held, range_id = active_lab(w, "inline-dut", with_endpoint=True)

        # steps 1-5: a composed bundle, with the reasoning and the approval requirement
        resolved = resolve(w, held["id"], BUNDLE)
        assert resolved["status"] == "resolved"
        plan = resolved["plan"]
        adapters = {b["adapter"]["name"] for b in plan["bindings"]}
        assert len(adapters) >= 2, "a bundle composes more than one engine"
        for binding in plan["bindings"]:
            assert binding["rationale"], "every binding explains itself"
            assert binding["fallback_used"] is False and binding["override_used"] is False
            assert binding["expected_telemetry"] is not None
        assert [p["phase"] for p in plan["phases"]] == [
            "baseline",
            "stimulus",
            "recovery",
            "cooldown",
        ]
        assert plan["limits"]["max_rate_pps"] and plan["safety_class"]
        assert plan["approval_requirement"]["effect"] in ("approval_required", "allow")
        # the same inputs resolve to the same bindings (deterministic)
        again = resolve(w, held["id"], BUNDLE)["plan"]
        assert again["bindings"] == plan["bindings"] and again["phases"] == plan["phases"]

        # step 6: nothing starts without the approvals bound to the manifest hash
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1))
        created = api.post(
            "/runs",
            TRAINER,
            {"stimulus_plan_id": resolved["plan_id"], "range_id": range_id, "seed": 3},
        )
        assert created.status_code == 201, created.text
        run = created.json()
        assert run["state"] == "draft" and run["signed"] is False  # signed on approval
        if run["approval_required_roles"]:
            early = api.post(f"/runs/{run['id']}/start", TRAINER)
            assert early.status_code in (403, 409), early.text
        run = approve_run(w, run)
        assert run["signed"] is True and run["approvals"]
        job = w.api.job(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
        assert job["status"] == "succeeded", job
        final = api.get(f"/runs/{run['id']}", TRAINER).json()
        assert final["state"] == "closed" and final["result"]["validity"] == "valid"
        assert final["result"]["package_verified"] is True

        # phases ran in order under one correlation ID shared with the audit trail
        timeline = api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
        assert timeline["state"] == "closed"
        seen = [t["to_state"] for t in timeline["transitions"]]
        for earlier, later in (
            ("approved", "closed"),
            ("provisioning", "closed"),
        ):
            assert seen.index(earlier) < seen.index(later)
        record = w.services.controller.get(run["id"])
        correlated = w.services.audit.query(correlation_id=record.correlation_id)
        assert correlated, "run events share the run's correlation ID"

        # step 7: the scorecard carries a validity and every measure it can compute
        card = api.get(f"/runs/{run['id']}/scorecard", TRAINER).json()
        assert card["validity"] == "valid"
        assert card["scorecard"]["overall_validity"] in ("valid", "partial", "invalid", "failed")
        assert card["scorecard"]["overall_validity"] == "valid"
        assert "pass" not in {card["validity"], card["scorecard"]["overall_validity"]}
        evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
        assert evidence["verified"] is True and evidence["problems"] == []
        assert {e["kind"] for e in evidence["entries"]} >= {"ground_truth", "dut_evidence"}

        # the exported package verifies off-line, and tampering with it is detected
        exported = api.get(f"/runs/{run['id']}/evidence/export", ADMIN)
        assert exported.status_code == 200
        archive = tmp_path / "evidence.zip"
        archive.write_bytes(exported.content)
        assert verify_package_zip(archive).ok
        tampered = tmp_path / "tampered.zip"
        with zipfile.ZipFile(archive) as zin, zipfile.ZipFile(tampered, "w") as zout:
            for name in zin.namelist():
                data = zin.read(name)
                if name.startswith("artifacts/ground_truth"):
                    data = data + b" "
                zout.writestr(name, data)
        assert not verify_package_zip(tampered).ok

        # cleanup: the run's engines and planted target rows are gone; the range is intact
        assert w.services.provider.inventory(held["id"], kinds=["engine", "range_node"]) == ()
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_an_incompatible_case_is_rejected_and_cannot_be_run(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        _, held, range_id = active_lab(w)
        wrong = w.api.post(
            "/testcases/tcs_dbfwBaselineSql/resolve", TRAINER, {"reservation_id": held["id"]}
        )
        assert wrong.status_code == 200, wrong.text
        body = wrong.json()
        assert body["status"] == "rejected" and body["plan_id"] is None and body["plan"] is None
        assert {r["code"] for r in body["rejections"]} & {
            "control_class_mismatch",
            "missing_role",
        }
        # without a plan there is nothing to run: a made-up plan ID is refused
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1))
        refused = w.api.post(
            "/runs",
            TRAINER,
            {"stimulus_plan_id": "spl_999999", "range_id": range_id, "seed": 1},
        )
        assert refused.status_code == 404
        assert w.services.controller is not None
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_a_missing_engine_is_needs_authoring_never_a_substitute(tmp_path: Path) -> None:
    """The adapter registry the resolver sees lacks the Caldera adapter: the multi-step
    endpoint case is NEEDS_AUTHORING naming the requirement, with no plan and no fallback to
    another engine."""
    with world(tmp_path) as w:
        s = w.services
        revision = approved_revision(w, "edr")
        everything = s.resolver.resolve(
            ResolveRequest(
                test_case_id="tcs_edrAdversary",
                topology_revision=s.revisions.get(revision["id"]),
                site=w.site,
            )
        )
        assert everything.status is ResolutionStatus.RESOLVED
        engines = {b.adapter.name for b in everything.plan.bindings}
        assert "caldera" in engines

        registry = AdapterRegistry(clock=s.clock, ids=s.ids, audit=s.audit)
        for adapter in s.sites[w.site].stimulus_adapters:
            if adapter.name not in engines:
                registry.register(adapter.manifest, adapter, site=w.site)
        reduced = StimulusResolver(
            catalog=s.test_cases,
            registry=registry,
            policy=s.policy,
            clock=s.clock,
            ids=s.ids,
            approvals=s.components,
            audit=s.audit,
        )
        result = reduced.resolve(
            ResolveRequest(
                test_case_id="tcs_edrAdversary",
                topology_revision=s.revisions.get(revision["id"]),
                site=w.site,
            )
        )
        assert result.status is ResolutionStatus.NEEDS_AUTHORING
        assert result.plan is None and result.unmet
        assert all(u.requirement_id for u in result.unmet)
        assert_clean_world(w)


@pytest.mark.parametrize("stop_phase", ["stimulus"])
def test_a_stop_mid_run_is_never_valid_and_keeps_the_evidence(
    tmp_path: Path, stop_phase: str
) -> None:
    holder: dict[str, Any] = {}

    def stop_once(run_id: str, phase: Any, elapsed: int) -> None:
        if holder.get("fired") or getattr(phase, "value", phase) != stop_phase:
            return
        holder["fired"] = True
        services = holder["services"]
        record = services.controller.get(run_id)
        operator = Principal(id=OPERATOR.id, tenant=record.tenant, roles=(Role.RANGE_OPERATOR,))
        services.controller.emergency_stop(
            run_id,
            principal=operator,
            reason="operator abort",
            reservation=services.reservations.get(record.reservation_id).reservation,
        )

    with world(tmp_path, tick_hook=stop_once) as w:
        holder["services"] = w.services
        _, held, range_id = active_lab(w)
        plan = resolve(w, held["id"], BASELINE)
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1))
        run = run_to_completion(w, range_id, plan["plan_id"])
        assert holder.get("fired"), "the hook never saw the stimulus phase"
        assert run["state"] == "closed" and run["end_condition"] == "stopped"
        assert run["stop"]["source"] == "operator"
        assert run["result"]["validity"] != "valid"
        # the evidence is kept and verifies; it just never claims the run passed
        evidence = w.api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
        assert evidence["verified"] is True and evidence["validity"] != "valid"
        assert w.services.provider.inventory(held["id"], kinds=["engine", "range_node"]) == ()
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)
