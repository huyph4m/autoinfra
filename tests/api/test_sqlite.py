"""``storage="sqlite"``: the control plane survives a restart (new process, same data_dir)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.store import JobRecord, JobStatus
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import DEFAULT_EPOCH, FixedClock

from .conftest import (
    AUTHOR,
    BIG_QUOTA,
    OPERATOR,
    TENANT,
    TRAINER,
    Api,
    instantiate,
    window,
)


def boot(tmp_path: Path) -> tuple[Api, TestClient, FixedClock]:
    clock = FixedClock(DEFAULT_EPOCH)
    settings = Settings(
        storage="sqlite",
        data_dir=tmp_path / "state",
        tenant_quotas={TENANT: BIG_QUOTA},
    )
    app = create_app(
        settings, clock=clock, identity_provider=TestHeaderIdentityProvider()
    )  # random IDs, as in production
    client = TestClient(app, raise_server_exceptions=False)
    return Api(client, app.state.services), client, clock


def test_state_survives_a_restart(tmp_path: Path) -> None:
    api, client, clock = boot(tmp_path)
    document = instantiate(api)
    revision = api.post("/topologies", AUTHOR, {"topology": document}).json()
    api.post(f"/revisions/{revision['id']}/approve", AUTHOR, {})
    body = {"revision_id": revision["id"], "window": window()}
    key = {"Idempotency-Key": "persist-1"}
    held = api.post("/reservations", TRAINER, body, headers=key).json()
    api.post(f"/reservations/{held['id']}/approve", OPERATOR)
    job = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    range_id = job["result"]["range_id"]
    # a job that was running when the process died
    now = clock.now()
    api.services.api_store.put_job(
        JobRecord(
            id="op_zzz900",
            tenant=TENANT,
            requested_by=TRAINER.id,
            kind="range.reset",
            subject_type="range",
            subject_id=range_id,
            reservation_id=held["id"],
            view_action="range.view",
            status=JobStatus.RUNNING,
            created_at=now,
            updated_at=now,
        )
    )
    head = api.services.audit.head_hash()
    client.close()
    api.services.close()

    api, client, clock = boot(tmp_path)  # a new process over the same files
    try:
        assert api.get(f"/revisions/{revision['id']}", AUTHOR).json()["status"] == "approved"
        restored = api.get(f"/reservations/{held['id']}", TRAINER).json()
        assert restored["approval_status"] == "approved" and restored["plan"] is not None
        assert len(restored["allocations"]) == len(held["allocations"])
        assert api.get(f"/ranges/{range_id}", TRAINER).json()["state"] == "active"
        assert api.get(f"/jobs/{job['id']}", TRAINER).json()["status"] == "succeeded"
        interrupted = api.get("/jobs/op_zzz900", TRAINER).json()
        assert interrupted["status"] == "failed" and interrupted["error"]["code"] == "interrupted"
        # the idempotency record survived: the same key replays instead of reserving again
        replay = api.post("/reservations", TRAINER, body, headers=key)
        assert replay.status_code == 201 and replay.json()["id"] == held["id"]
        assert replay.headers["idempotent-replayed"] == "true"
        # the audit chain is intact across the restart and only grew
        assert api.services.audit.verify_chain().ok
        assert api.services.audit.count() > 0 and head != api.services.audit.head_hash()
        # the simulated provider forgot its infrastructure: reconcile says so, truthfully
        report = api.post(f"/ranges/{range_id}/reconcile", OPERATOR).json()
        assert report["clean"] is False and report["missing"]
        # and teardown still closes the range out and releases the reservation
        clock.set(DEFAULT_EPOCH + timedelta(days=1))
        torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
        assert torn["status"] == "succeeded", torn
        assert torn["result"]["state"] == "archived"
        assert torn["result"]["reservation_released"] is True
        assert torn["result"]["already_absent"] or torn["result"]["unverified_steps"]
    finally:
        client.close()
        api.services.close()
