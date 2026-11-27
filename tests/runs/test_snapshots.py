"""The Atomic Red Team snapshot-before receipt is verified against the T13 reset checkpoint
(T11 only checks its format)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.adapters import ExecutionReceipt
from cyberrange.adapters.mock import build_mock_adapters
from cyberrange.adapters.store import InMemoryReceiptStore
from cyberrange.adapters.testing import SITE, approve, make_context
from cyberrange.domain import EvidenceValidity, RunState, range_state_machine
from cyberrange.runs import RunPreconditionError, verify_snapshot_receipt
from cyberrange.workflow import Checkpoint, InMemoryWorkflowStore, RangeRecord

from .conftest import RESERVATION, TENANT, World, build_world

CASE = "tcs_edrPersistence"  # T1547.001: a technique that requires a snapshot first
RANGE = "rng_000001"
CORRELATION = "cor_000050"


@dataclass
class SnapWorld:
    world: World
    workflow: InMemoryWorkflowStore
    receipts: InMemoryReceiptStore
    compute: object
    ctx: object
    snapshot: ExecutionReceipt
    checkpoint: Checkpoint


def _range_to_active(world: World, store: InMemoryWorkflowStore) -> None:
    machine = range_state_machine(world.clock, subject_id=RANGE)
    for state in (
        "validating",
        "waiting_for_approval",
        "scheduled",
        "provisioning",
        "configuring",
        "readiness_verification",
        "active",
    ):
        store.append_transition(machine.transition(state, actor="workflow", reason="test"))


@pytest.fixture
def snap(tmp_path: Path) -> SnapWorld:
    receipts = InMemoryReceiptStore()
    workflow = InMemoryWorkflowStore()
    holder: list = []
    world = build_world(
        tmp_path,
        unprovisioned=("ep",),  # the lifecycle's compute adapter clones it below
        workflow_store=workflow,
        snapshot_stores=(receipts,),
        snapshot_inventory=lambda reservation: holder[0].inventory(reservation),
    )
    holder.append(world.provider)
    site = build_mock_adapters(
        world.provider,
        clock=world.clock,
        ids=world.ids,
        audit=world.audit,
        approve=lambda m: approve(m, world.clock, world.ids),
        receipts=lambda: receipts,
    )
    ctx = make_context(world.clock, RESERVATION, CORRELATION, tenant=TENANT)
    site.compute.clone_vm(ctx, "c1", "ep", template="windows-2022").raise_for_status()
    # A stopped VM is not a provisioned stimulus target: the endpoint is powered on.
    site.compute.power_on(ctx, "p1", "ep").raise_for_status()
    snapshot = site.compute.snapshot(ctx, "s1", "ep", snapshot="ready").raise_for_status()
    checkpoint = Checkpoint(
        id="chk_000001", snapshot="ready", workloads=("ep",), created_at=world.clock.now()
    )
    now = world.clock.now()
    workflow.create_range(
        RangeRecord(
            id=RANGE,
            tenant=TENANT,
            site=SITE,
            plan_id="pln_000001",
            reservation_id=RESERVATION,
            correlation_id=CORRELATION,
            checkpoint=checkpoint,
            created_at=now,
            updated_at=now,
        )
    )
    _range_to_active(world, workflow)
    return SnapWorld(world, workflow, receipts, site.compute, ctx, snapshot, checkpoint)


def _request(s: SnapWorld, receipt_id: str, **overrides):
    return s.world.request(
        s.world.plan(CASE),
        overrides.pop("key", "snap-1"),
        range_id=overrides.pop("range_id", RANGE),
        snapshot_receipts={"ep": receipt_id},
        **overrides,
    )


def _run(s: SnapWorld, receipt_id: str, **overrides):
    record = s.world.controller.request_run(_request(s, receipt_id, **overrides))
    s.world.approve(record.id)
    return s.world.controller.start(record.id)


def test_a_verified_snapshot_receipt_lets_the_technique_run(snap: SnapWorld) -> None:
    record = _run(snap, snap.snapshot.id)
    assert record.state is RunState.CLOSED
    assert record.failures == ()
    assert record.result.validity is EvidenceValidity.VALID
    assert [e.snapshot_receipt_id for e in record.engines] == [snap.snapshot.id]
    assert record.engines[0].name == "req_persistence-ep"  # one engine per snapshotted target


def test_a_missing_snapshot_receipt_is_refused_before_anything_is_created(snap: SnapWorld) -> None:
    request = snap.world.request(snap.world.plan(CASE), "snap-none", range_id=RANGE)
    with pytest.raises(RunPreconditionError) as err:
        snap.world.controller.request_run(request)
    assert err.value.code == "snapshot_receipt_required"
    assert snap.world.controller.list_runs() == ()


def _bad_receipt_ids(snap: SnapWorld) -> dict[str, str]:
    clone = snap.receipts.receipts(adapter="mock-compute", reservation_id=RESERVATION)[0]
    return {
        "snapshot_receipt_unknown": "rct_999999",  # the format T11 accepts, but not a receipt
        "snapshot_receipt_not_a_snapshot": clone.id,  # a real receipt of another operation
    }


@pytest.mark.parametrize("code", ["snapshot_receipt_unknown", "snapshot_receipt_not_a_snapshot"])
def test_a_receipt_t11_would_accept_but_that_is_not_the_snapshot_is_rejected(
    snap: SnapWorld, code: str
) -> None:
    receipt_id = _bad_receipt_ids(snap)[code]
    assert receipt_id.startswith("rct_")  # passes T11's format check
    record = _run(snap, receipt_id)
    assert record.state is RunState.CLOSED
    assert [f.code for f in record.failures][:1] == [code]
    assert record.engines == () and record.end_condition.value == "invalid"
    assert record.result.validity is EvidenceValidity.FAILED
    assert snap.world.receipts(record, "stimulus.run.start") == []  # nothing started
    assert snap.world.receipts(record, "stimulus.engine.attach") == []


def test_a_receipt_for_another_node_or_snapshot_is_rejected(snap: SnapWorld) -> None:
    site_ctx = snap.ctx
    snap.compute.clone_vm(site_ctx, "c2", "other", template="windows-2022").raise_for_status()
    other = snap.compute.snapshot(site_ctx, "s2", "other", snapshot="ready").raise_for_status()
    later = snap.compute.snapshot(site_ctx, "s3", "ep", snapshot="later").raise_for_status()
    for receipt, code in (
        (other, "snapshot_receipt_wrong_target"),
        (later, "snapshot_receipt_wrong_snapshot"),
    ):
        with pytest.raises(RunPreconditionError) as err:
            verify_snapshot_receipt(
                receipt_id=receipt.id,
                node="ep",
                reservation_id=RESERVATION,
                tenant=TENANT,
                checkpoint=snap.checkpoint,
                stores=(snap.receipts,),
                now=snap.world.clock.now(),
            )
        assert err.value.code == code


def test_stale_future_foreign_and_deleted_snapshots_are_rejected(snap: SnapWorld) -> None:
    now = snap.world.clock.now()
    common = dict(
        receipt_id=snap.snapshot.id,
        node="ep",
        reservation_id=RESERVATION,
        tenant=TENANT,
        checkpoint=snap.checkpoint,
        stores=(snap.receipts,),
    )
    assert verify_snapshot_receipt(now=now, **common).id == snap.snapshot.id
    with pytest.raises(RunPreconditionError) as stale:
        verify_snapshot_receipt(now=now + timedelta(hours=25), **common)
    assert stale.value.code == "snapshot_receipt_stale"
    with pytest.raises(RunPreconditionError) as future:
        verify_snapshot_receipt(now=now - timedelta(hours=1), **common)
    assert future.value.code == "snapshot_receipt_stale"
    with pytest.raises(RunPreconditionError) as foreign_reservation:
        verify_snapshot_receipt(now=now, **{**common, "reservation_id": "res_000002"})
    assert foreign_reservation.value.code == "snapshot_receipt_unknown"
    with pytest.raises(RunPreconditionError) as foreign_tenant:
        verify_snapshot_receipt(now=now, **{**common, "tenant": "tenant-b"})
    assert foreign_tenant.value.code == "snapshot_receipt_foreign"
    # the snapshot no longer exists at the provider
    (row,) = [r for r in snap.world.provider.inventory(RESERVATION) if r.kind == "snapshot"]
    snap.world.provider.remove(row.id)
    with pytest.raises(RunPreconditionError) as gone:
        verify_snapshot_receipt(now=now, inventory=snap.world.provider.inventory, **common)
    assert gone.value.code == "snapshot_missing"


def test_a_target_outside_the_checkpoint_is_rejected(snap: SnapWorld) -> None:
    narrow = snap.checkpoint.evolve(workloads=("other",))
    with pytest.raises(RunPreconditionError) as err:
        verify_snapshot_receipt(
            receipt_id=snap.snapshot.id,
            node="ep",
            reservation_id=RESERVATION,
            tenant=TENANT,
            checkpoint=narrow,
            stores=(snap.receipts,),
            now=snap.world.clock.now(),
        )
    assert err.value.code == "snapshot_receipt_wrong_target"


def test_the_range_must_be_active_and_named(snap: SnapWorld) -> None:
    # no range given: the checkpoint cannot be consulted
    record = _run(snap, snap.snapshot.id, key="snap-norange", range_id=None)
    assert [f.code for f in record.failures][:1] == ["range_required"]
    # a range whose lifecycle left Active
    machine_history = snap.workflow.transitions(RANGE)
    from cyberrange.domain import RANGE_LIFECYCLE, StateMachine

    machine = StateMachine.restore(
        RANGE_LIFECYCLE, snap.world.clock, subject_id=RANGE, history=machine_history
    )
    snap.workflow.append_transition(machine.transition("teardown", actor="workflow"))
    record = _run(snap, snap.snapshot.id, key="snap-down")
    assert [f.code for f in record.failures][:1] == ["range_not_active"]
    # an unknown range
    record = _run(snap, snap.snapshot.id, key="snap-unknown", range_id="rng_000099")
    assert [f.code for f in record.failures][:1] == ["range_checkpoint_missing"]
