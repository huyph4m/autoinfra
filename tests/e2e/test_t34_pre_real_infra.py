"""T34: what had to be true before real infrastructure, on the served API composition.

* configuration drift during a run stops it and invalidates it (plan 10.4);
* an evidence-store failure mid-run stops it, leaves it ``invalid`` and loses no evidence;
* a quarantine is lifted over the API by an authorised role only, and restores no grant.

Faults are injected through test-only seams: the simulated probe (as in T33) and
``FlakyArtifactStore``, which wraps the real store through the ``build_services(artifacts=...)``
override and starts raising ``OSError`` at an injected moment. Nothing in ``src`` can be told
to fail."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .harness import (
    ADMIN,
    OPERATOR,
    TRAINER,
    World,
    assert_clean_world,
    run_to_completion,
    teardown,
    world,
)
from .test_scenario2_access import COHORT, PEER, open_lab
from .test_t33_section10_clauses import at, probe_of, ready_lab


class FlakyArtifactStore:
    """TEST-ONLY. Delegates to the real store until ``broken()``, then fails every write and
    every verification with ``OSError`` (a disk or service that went away)."""

    def __init__(self, inner: Any, broken: Any) -> None:
        self.inner, self.broken, self.refused = inner, broken, []

    def put(self, spec: Any, content: bytes) -> Any:
        if self.broken():
            self.refused.append(spec.name)
            raise OSError("evidence store unavailable")
        return self.inner.put(spec, content)

    def ping(self) -> None:
        if self.broken():
            raise OSError("evidence store unavailable")
        self.inner.ping()

    def verify(self, tenant: str, artifact_id: str) -> None:
        if self.broken():
            raise OSError("evidence store unavailable")
        self.inner.verify(tenant, artifact_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def _assert_invalid_and_kept(w: World, run: dict[str, Any], held_id: str, range_id: str) -> None:
    api = w.api
    assert run["state"] == "closed" and run["end_condition"] == "invalid", run
    assert run["result"]["validity"] == "invalid"
    evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
    assert evidence["verified"] is True and evidence["validity"] == "invalid"
    names = {e["name"] for e in evidence["entries"]}
    assert "run_manifest.json" in names and "scorecard.json" in names, names
    assert any(n.startswith("ground_truth.") for n in names), names
    card = api.get(f"/runs/{run['id']}/scorecard", TRAINER).json()
    assert card["validity"] == "invalid"
    assert w.services.provider.inventory(held_id, kinds=["engine"]) == ()
    assert teardown(w, range_id)["result"]["state"] == "archived"
    assert_clean_world(w)


def test_configuration_drift_stops_the_run_and_keeps_the_evidence(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        _, held, range_id, plan_id = ready_lab(w)
        probe_of(w).config_drift("sha256:" + "a" * 64, at(120))
        run = run_to_completion(w, range_id, plan_id)

        timeline = w.api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
        (event,) = timeline["monitor_events"]
        assert event["kind"] == "config_drift" and event["behaviour"] == "stop_invalidate"
        assert event["phase"] == "stimulus" and event["subjects"] == ["topology"]
        record = w.services.controller.get(run["id"])
        assert "config_drift" in record.result.flags
        # stopped at the sample after the drift, not at the end of the phase
        assert event["at"] < "2026-01-02T00:03:30"
        _assert_invalid_and_kept(w, run, held["id"], range_id)


def test_an_evidence_store_failure_mid_run_stops_it_invalid_and_loses_nothing(
    tmp_path: Path,
) -> None:
    holder: dict[str, Any] = {}

    def wrap(default: Any) -> FlakyArtifactStore:  # the build_services(artifacts=...) override
        return FlakyArtifactStore(default, lambda: holder["w"].clock.now() >= at(120))

    with world(tmp_path, artifacts=wrap) as w:
        holder["w"] = w
        _, held, range_id, plan_id = ready_lab(w)
        controller = w.services.controller
        flaky = w.services.artifacts
        assert isinstance(flaky, FlakyArtifactStore)

        run = run_to_completion(w, range_id, plan_id)

        timeline = w.api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
        (event,) = timeline["monitor_events"]
        assert event["kind"] == "evidence_store" and event["behaviour"] == "stop_invalidate"
        assert event["phase"] == "stimulus"
        assert flaky.refused, "the store was refused writes after the injected failure"
        record = controller.get(run["id"])
        assert "evidence_store_failed" in record.result.flags
        assert any(f.step.startswith("evidence_store.") for f in record.failures)
        # what the store held before the failure is still there and still verifies
        held_before = flaky.inner.list(record.tenant, run_id=record.id)
        assert "health_check.json" in {a.name for a in held_before}
        for artifact in held_before:
            flaky.inner.verify(record.tenant, artifact.id)
        # the exported package (served by the evidence route) carries what the store refused
        evidence = w.api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
        packaged = {e["name"] for e in evidence["entries"]}
        assert set(flaky.refused) - {"run_manifest.json"} <= packaged
        failures = [
            r.event
            for r in w.services.audit.query(subject_id=run["id"])
            if r.event.action == "run.step.failed"
        ]
        assert failures and all(f.outcome.value == "failure" for f in failures)
        _assert_invalid_and_kept(w, run, held["id"], range_id)


def test_a_quarantine_is_lifted_over_the_api_by_an_authority_and_restores_no_grant(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        access = w.services.access
        grants = [lab.issue(s, ttl_seconds=3600) for s in COHORT[:2]]
        for grant in grants:
            access.start_session(grant.id, peer_address=PEER, mfa_verified=True)
        rid = lab.reservation_id
        assert w.api.post(
            f"/reservations/{rid}/emergency-disconnect", OPERATOR, {"reason": "drill"}
        ).json()["quarantined"]
        lift = f"/reservations/{rid}/quarantine/lift"

        # the trainer whose lab it is, and the operator who stopped it, cannot lift it
        assert w.api.post(lift, TRAINER, {"reason": "my lab, my call"}).status_code == 403
        assert w.api.post(lift, OPERATOR, {"reason": "my stop, my lift"}).status_code == 403
        assert access.quarantine_of(rid) is not None

        lifted = w.api.post(lift, ADMIN, {"reason": "cause fixed, change signed off"})
        assert lifted.status_code == 200 and lifted.json()["lifted"] is True
        assert access.quarantine_of(rid) is None
        # nothing came back: every grant is still revoked and access is requested again
        assert access.active_grants(rid) == () and access.active_sessions(rid) == ()
        again = w.api.post(
            f"/reservations/{rid}/access-grants",
            TRAINER,
            {"protocol": "wireguard", "targets": ["seg-1"]},
        )
        assert again.status_code == 201, again.text
        assert again.json()["id"] not in {g.id for g in grants}
        assert w.api.post(lift, ADMIN, {"reason": "again"}).json()["lifted"] is False
        assert teardown(w, lab.range_id)["result"]["state"] == "archived"
        assert_clean_world(w)
