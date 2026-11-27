"""Scenario 1 (plan 10.1): drag-and-drop authoring, provisioning and teardown with an
injected partial failure.

Driven through the HTTP API over the real composition root (mock provider, and the in-memory
fake vCenter for the ESXi variant). The test asserts the scenario's "Evidence and
acceptance" paragraph: the authored graph, revision, review, compiled plan, provider
inventory, connectivity matrix, versions, health checks and cleanup receipts are all
retained, and a failed provisioning either rolls back safely or lists explicit operator
actions and never leaves silent unmanaged resources.

Every test ends with ``assert_clean_world`` (T18 acceptance 2).

ESXi variant stand-in (to be dropped once T31 lets the compiler plan the collector clone):
the collector VM is planted with ``FakeVSphereClient.plant_owned``, tagged to the
reservation exactly as a clone would be, as the T30 tests do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters.mock import FaultMode
from cyberrange.providers.esxi import COLLECTOR_TEMPLATE, FakeVSphereClient

from .harness import (
    AUTHOR,
    OPERATOR,
    TENANT,
    TRAINER,
    World,
    approved_revision,
    assert_clean_world,
    held_reservation,
    provision,
    teardown,
    world,
)

CLONE = "compute.vm.clone"  # the same normalized operation on both providers


def plant_collector_stand_in(w: World, reservation_id: str) -> None:
    """STAND-IN until T31: the compiler does not yet plan the ESXi collector VM clone."""
    client = w.services.sites[w.site].client
    assert isinstance(client, FakeVSphereClient)
    client.plant_owned(
        kind="vm",
        name="collector",
        reservation_id=reservation_id,
        tenant=TENANT,
        annotation=reservation_id,
        attributes={"template": COLLECTOR_TEMPLATE},
    )


def faults_of(w: World) -> Any:
    backend = w.services.sites[w.site].backend
    client = w.services.sites[w.site].client
    return client.faults if client is not None else backend.faults


@pytest.fixture(params=["mock", "esxi"])
def backend_kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


# --------------------------------------------------------------- authoring and review


def test_authoring_validates_diffs_and_freezes_the_approved_revision(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        api = w.api
        inst = api.post("/catalog/templates/inline-dut/instantiate", AUTHOR, {"variables": {}})
        document = inst.json()["topology"]

        # steps 1-2: an invalid graph is diagnosed and can never be approved
        broken = {**document, "links": [dict(link) for link in document["links"]]}
        subnets = [link for link in broken["links"] if link.get("subnet")]
        subnets[1]["subnet"] = subnets[0]["subnet"]
        report = api.post("/topologies/validate", AUTHOR, {"topology": broken}).json()
        assert report["ok"] is False and report["error_count"] >= 1
        draft = api.post("/topologies", AUTHOR, {"topology": broken}).json()
        refused = api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {"comment": "no"})
        assert refused.status_code == 422 and refused.json()["code"] == "revision_has_errors"

        # step 3: the reviewer sees the diff; an approved revision is immutable
        first = approved_revision(w)
        edited = {**document, "description": "reviewed variant"}
        second = api.post(
            f"/topologies/{first['topology_id']}/revisions",
            AUTHOR,
            {"topology": edited, "comment": "edit"},
        ).json()
        diff = api.get(f"/revisions/{second['id']}/diff", AUTHOR, params={"against": first["id"]})
        assert diff.status_code == 200, diff.text
        replace = api.call("PUT", f"/revisions/{first['id']}", AUTHOR, json={"topology": edited})
        assert replace.status_code in (403, 409, 422), replace.text
        assert (
            api.get(f"/revisions/{first['id']}", AUTHOR).json()["content_hash"]
            == (first["content_hash"])
        )
        # nothing was provisioned by authoring
        assert w.provider_owned() == []
        assert w.services.allocations.list() == ()
        assert_clean_world(w)


# ---------------------------------------------------------------- the happy path


def test_provision_records_the_evidence_then_teardown_leaves_nothing(
    tmp_path: Path, backend_kind: str
) -> None:
    with world(tmp_path, esxi=backend_kind == "esxi") as w:
        api = w.api
        revision = approved_revision(w)
        held = held_reservation(w, revision["id"])
        if backend_kind == "esxi":
            plant_collector_stand_in(w, held["id"])

        # step 4: the compiled plan, with idempotency keys and a connectivity matrix
        stored = w.services.api_store.get_execution_plan(held["id"])
        assert stored is not None and stored.steps
        assert all(step.idempotency_key for step in stored.steps)
        assert stored.connectivity.allowed and stored.connectivity.prohibited
        assert stored.adapters and all(a.version and a.manifest_hash for a in stored.adapters)
        assert stored.source_revision.id == revision["id"]
        assert api.get(f"/reservations/{held['id']}/plan", TRAINER).status_code == 200

        # steps 5-6: provisioned, readiness-verified, checkpoint recorded
        job = provision(w, held["id"])
        assert job["status"] == "succeeded", job
        assert job["result"]["state"] == "active", job
        assert job["result"]["workflow_status"] == "succeeded"
        readiness = job["result"]["readiness"]
        assert readiness is not None and readiness["passed"] is True and readiness["checks"]
        range_id = job["result"]["range_id"]
        view = api.get(f"/ranges/{range_id}", TRAINER).json()
        assert view["checkpoint"] is not None
        assert [t["to_state"] for t in view["transitions"]][-1] == "active"

        # provider inventory and receipts are retained
        owned = w.provider_owned()
        assert {r.kind for r in owned} >= {
            "vm",
            "segment" if backend_kind == "mock" else "portgroup",
        }
        receipts = w.services.compute_receipts.receipts(reservation_id=held["id"])
        assert any(r.operation == "compute.workload.snapshot" for r in receipts)
        reconcile = api.post(f"/ranges/{range_id}/reconcile", OPERATOR).json()
        expected_orphans = ["collector"] if backend_kind == "esxi" else []
        assert [o["name"] for o in reconcile["orphans"]] == expected_orphans
        assert reconcile["missing"] == []
        if backend_kind == "esxi":
            client = w.services.sites[w.site].client
            assert isinstance(client, FakeVSphereClient)
            groups = [r for r in client.inventory(held["id"]) if r.kind == "portgroup"]
            assert groups and all(held["id"] in g.name for g in groups)

        # step 7: reverse-order teardown, reconciliation clean, reservation released
        torn = teardown(w, range_id)
        assert torn["status"] == "succeeded", torn
        result = torn["result"]
        assert result["state"] == "archived" and result["reservation_released"] is True
        assert result["reconciliation"]["clean"] is True
        assert result["operator_actions"] == []
        # cleanup receipts are retained after teardown, for the removal as well as the build
        receipt_ops = {
            r.operation for r in w.services.compute_receipts.receipts(reservation_id=held["id"])
        }
        assert {"compute.workload.snapshot", "compute.workload.delete"} <= receipt_ops
        audit = {r.event.action for r in w.services.audit.query(tenant=TENANT)}
        assert audit >= {
            "topology.submit",
            "topology.approve",
            "compiler.compile",
            "range.readiness",
            "range.active",
            "range.access.revoke",
            "workflow.teardown.finish",
            "reservation.release",
            "range.archived",
        }
        if backend_kind == "esxi":
            client = w.services.sites[w.site].client
            assert isinstance(client, FakeVSphereClient)
            assert client.vds_mutations() == (), "the distributed switch itself is never modified"
        assert_clean_world(w)


# ---------------------------------------------------------------- injected partial failure


def test_a_partial_failure_rolls_back_safely(tmp_path: Path, backend_kind: str) -> None:
    """A clone fails part-way through provisioning: the workflow compensates, nothing
    unmanaged is left, and the reservation is released."""
    with world(tmp_path, esxi=backend_kind == "esxi") as w:
        revision = approved_revision(w)
        held = held_reservation(w, revision["id"])
        if backend_kind == "esxi":
            plant_collector_stand_in(w, held["id"])
        faults_of(w).inject(
            FaultMode.FAIL,
            operation=CLONE,
            nth=2,
            times=50,
            reservation_id=held["id"],
        )
        job = provision(w, held["id"])
        result = job["result"]
        assert result["state"] != "active", "the injected fault must bite"
        assert result["workflow_status"] == "compensated", result
        assert result["operator_actions"] == []
        faults_of(w).clear()
        # the range is torn down (idempotently) and ends archived, with nothing left over
        torn = teardown(w, result["range_id"])
        assert torn["status"] == "succeeded", torn
        assert torn["result"]["state"] == "archived"
        assert torn["result"]["reconciliation"]["clean"] is True
        assert_clean_world(w)


def test_a_failed_rollback_lists_operator_actions_never_silent(
    tmp_path: Path, backend_kind: str
) -> None:
    """The clone fails and so does part of the rollback: the outcome is not silently
    'ok'. The range is not active, the reservation stays held, the operator actions name
    what needs doing, and once the fault clears a teardown finishes the job."""
    with world(tmp_path, esxi=backend_kind == "esxi") as w:
        api = w.api
        revision = approved_revision(w)
        held = held_reservation(w, revision["id"])
        if backend_kind == "esxi":
            plant_collector_stand_in(w, held["id"])
        faults_of(w).inject(
            FaultMode.FAIL, operation=CLONE, nth=2, times=50, reservation_id=held["id"]
        )
        faults_of(w).inject(FaultMode.FAIL_ON_CLEANUP, times=2, reservation_id=held["id"])
        job = provision(w, held["id"])
        result = job["result"]
        assert result["state"] != "active"
        assert result["workflow_status"] == "stopped", result
        assert result["operator_actions"], "a failed rollback must list explicit operator actions"
        assert all(a["detail"] and a["code"] for a in result["operator_actions"])
        # the reservation is still held, so capacity is not handed out while cleanup is owed
        state = api.get(f"/reservations/{held['id']}", TRAINER).json()["state"]
        assert state == "held"
        # the fault clears; the operator's teardown completes and everything is released
        faults_of(w).clear()
        torn = teardown(w, result["range_id"])
        assert torn["status"] == "succeeded", torn
        assert torn["result"]["state"] == "archived"
        assert torn["result"]["reservation_released"] is True
        assert torn["result"]["reconciliation"]["clean"] is True
        assert_clean_world(w)
