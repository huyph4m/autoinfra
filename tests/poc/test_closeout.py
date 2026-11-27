"""Acceptance 6: closeout records vendor access revocation, DUT restore, secret and licence
removal, and release -- in an order that never releases with an open item."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cyberrange.domain import (
    AuditOutcome,
    ControlClass,
    RangeState,
    Role,
    SecretRef,
    canonical_hash,
)
from cyberrange.poc import (
    CloseoutIncompleteError,
    CloseoutStep,
    ProductBaseline,
    RestoreReceipt,
    VendorAccessDeniedError,
    VendorGrantStatus,
    VendorTargetRef,
)

from ._world import (
    CREATOR,
    OPERATOR,
    RESERVATION,
    SECURITY,
    TENANT,
    VENDOR,
    make_charter,
    management_topology,
    reservation_for,
    runs_fixtures,
)

IPS = ControlClass.IPS
BASELINE_HASH = canonical_hash({"policy": "pol-1"})
SECRET = SecretRef(ref="secret://tenant-a/poc/vendor-api")


def setup(world, *, with_run: bool = True, policy_hash: str | None = None):
    revision = runs_fixtures.approved(management_topology())
    overrides = {}
    if policy_hash is not None:
        overrides["product"] = ProductBaseline(
            vendor="acme",
            product="shield",
            version="7.2.1",
            firmware_version="fw-3.1",
            policy_version="pol-1",
            policy_hash=policy_hash,
        )
    charter = make_charter(IPS, topology=revision, **overrides)
    world.open_session(IPS, charter=charter, revision=revision)
    world.sessions.attach_range(RESERVATION, "rng_000001", actor=CREATOR)
    runs = []
    if with_run:
        request = world.request("tcs_ipsBaselineHttp", "run-1", revision=revision)
        run = world.sessions.request_run(request)
        world.run.approve(run.id)
        runs.append(world.sessions.start_run(run.id, actor=OPERATOR))
    return revision, runs


def vendor_grant(world, revision):
    reservation = reservation_for(members=(VENDOR,))
    grant = world.vendor.request_access(
        principal=VENDOR,
        reservation=reservation,
        revision=revision,
        targets=[VendorTargetRef(tenant=TENANT, node="dut")],
        duration_seconds=1800,
    )
    world.vendor.approve(grant.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    return world.vendor.activate(grant.id, actor=OPERATOR)


def restores(world, *, policy_hash=BASELINE_HASH):
    return [
        RestoreReceipt(node="dut", receipt_ids=("rct_000001",), restored_policy_hash=policy_hash),
        RestoreReceipt(node="db", receipt_ids=("rct_000002",)),
        RestoreReceipt(node="sink", receipt_ids=("rct_000003",)),
    ]


def teardown(
    *, released=True, state=RangeState.ARCHIVED, range_id="rng_000001", reservation=RESERVATION
):
    return SimpleNamespace(
        reservation_released=released,
        state=state,
        range=SimpleNamespace(id=range_id, reservation_id=reservation),
    )


def refused(world, step: CloseoutStep) -> list[str]:
    return [
        e.details["reason_code"]
        for e in world.events(f"poc.closeout.{step.value}")
        if e.outcome is AuditOutcome.DENIED
    ]


def complete_all_but_release(world, revision, runs):
    vendor_grant(world, revision)
    world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    world.closeout.record_evidence_retained(RESERVATION, runs, actor=OPERATOR)
    world.closeout.record_restore(RESERVATION, restores(world), actor=OPERATOR)
    world.closeout.record_secret_removal(RESERVATION, [SECRET], actor=OPERATOR)
    world.closeout.record_licence_removal(RESERVATION, ["shield-eval-licence"], actor=OPERATOR)


def test_closeout_records_every_step_and_completes(world) -> None:
    revision, runs = setup(world, policy_hash=BASELINE_HASH)
    grant = vendor_grant(world, revision)
    assert world.closeout.get(RESERVATION, tenant=TENANT).done_steps == ()

    record = world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    assert record.entry(CloseoutStep.VENDOR_ACCESS_REVOKED).refs == (grant.id,)
    assert world.vendor.get(grant.id, tenant=TENANT).status is VendorGrantStatus.REVOKED

    world.closeout.record_evidence_retained(RESERVATION, runs, actor=OPERATOR)
    record = world.closeout.record_restore(RESERVATION, restores(world), actor=OPERATOR)
    assert record.entry(CloseoutStep.DUT_RESTORED).refs == (
        "rct_000001",
        "rct_000002",
        "rct_000003",
    )
    record = world.closeout.record_secret_removal(RESERVATION, [SECRET], actor=OPERATOR)
    assert record.entry(CloseoutStep.SECRETS_REMOVED).refs == (SECRET.ref,)
    record = world.closeout.record_licence_removal(
        RESERVATION, ["shield-eval-licence"], actor=OPERATOR
    )
    assert record.entry(CloseoutStep.LICENCES_REMOVED).refs == ("shield-eval-licence",)
    assert not record.complete and record.completed_at is None

    record = world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR)
    assert record.complete and record.completed_at is not None
    assert set(record.done_steps) == set(CloseoutStep)
    assert record.entry(CloseoutStep.RANGE_RELEASED).refs == ("rng_000001",)
    assert all(e.done_by == "operator-1" for e in record.entries)
    # every step is in the audit trail under the session's correlation ID
    session = world.sessions.get(RESERVATION, tenant=TENANT)
    steps = [e for e in world.events() if e.action.startswith("poc.closeout.")]
    assert {e.action.removeprefix("poc.closeout.") for e in steps} == {
        s.value for s in CloseoutStep
    }
    assert {e.correlation_id for e in steps} == {session.correlation_id}
    # persisted: a fresh read returns the same record
    assert world.closeout.get(RESERVATION, tenant=TENANT) == record


def test_vendor_access_is_revoked_even_when_nothing_else_is_ready(world) -> None:
    revision, _ = setup(world, with_run=False)
    grant = vendor_grant(world, revision)
    record = world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    assert record.entry(CloseoutStep.VENDOR_ACCESS_REVOKED) is not None
    assert world.vendor.get(grant.id, tenant=TENANT).status is VendorGrantStatus.REVOKED
    # repeated: unchanged
    assert world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR) == record


def test_closeout_without_any_vendor_access_records_that_none_was_granted(world) -> None:
    setup(world, with_run=False)
    record = world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    assert "0 vendor grant(s)" in record.entry(CloseoutStep.VENDOR_ACCESS_REVOKED).detail


@pytest.mark.parametrize("step", ["restore", "secrets", "licences"])
def test_nothing_proceeds_before_vendor_access_is_revoked(world, step) -> None:
    revision, _ = setup(world, with_run=False)
    vendor_grant(world, revision)
    call = {
        "restore": lambda: world.closeout.record_restore(
            RESERVATION, restores(world), actor=OPERATOR
        ),
        "secrets": lambda: world.closeout.record_secret_removal(
            RESERVATION, [SECRET], actor=OPERATOR
        ),
        "licences": lambda: world.closeout.record_licence_removal(
            RESERVATION, ["shield-eval-licence"], actor=OPERATOR
        ),
    }[step]
    with pytest.raises(CloseoutIncompleteError) as err:
        call()
    assert err.value.code == "vendor_access_not_revoked"
    world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    call()


def test_no_vendor_access_can_be_requested_approved_or_activated_after_the_revoke_step(
    world,
) -> None:
    revision, _ = setup(world, with_run=False)
    reservation = reservation_for(members=(VENDOR,))
    target = [VendorTargetRef(tenant=TENANT, node="dut")]
    pending = world.vendor.request_access(
        principal=VENDOR,
        reservation=reservation,
        revision=revision,
        targets=target,
        duration_seconds=900,
    )
    world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)  # ends `pending` too
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.request_access(
            principal=VENDOR,
            reservation=reservation,
            revision=revision,
            targets=target,
            duration_seconds=900,
        )
    assert err.value.code == "vendor_access_closed"
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.approve(pending.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    assert err.value.code == "vendor_access_closed"
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.activate(pending.id, actor=OPERATOR)
    assert err.value.code == "vendor_access_closed"
    assert (
        world.vendor.grants_for(RESERVATION, tenant=TENANT)[0].status is VendorGrantStatus.REVOKED
    )


def test_release_rechecks_live_vendor_grants(world) -> None:
    revision, runs = setup(world)
    grant = vendor_grant(world, revision)
    complete_all_but_release(world, revision, runs)  # revokes its own, fresh grant too
    ended = world.vendor.get(grant.id, tenant=TENANT)
    # simulate a grant that somehow became live again after the step was recorded
    world.store.replace("vendor_grant", grant.id, ended.evolve(status=VendorGrantStatus.ACTIVE))
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR)
    assert err.value.code == "vendor_access_not_revoked"
    assert not world.closeout.get(RESERVATION, tenant=TENANT).complete


def test_release_must_be_the_teardown_of_this_sessions_range(world) -> None:
    revision, runs = setup(world)
    complete_all_but_release(world, revision, runs)
    for bad in (
        teardown(range_id="rng_OTHER"),
        teardown(reservation="res_000002"),
    ):
        with pytest.raises(CloseoutIncompleteError) as err:
            world.closeout.record_release(RESERVATION, bad, actor=OPERATOR)
        assert err.value.code == "teardown_not_this_session"
    assert not world.closeout.get(RESERVATION, tenant=TENANT).complete
    assert world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR).complete


def test_release_needs_the_session_to_have_a_range(world) -> None:
    revision, runs = setup(world)
    complete_all_but_release(world, revision, runs)
    stored = world.sessions.get(RESERVATION, tenant=TENANT)
    world.store.replace("session", RESERVATION, stored.evolve(range_id=None))
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR)
    assert err.value.code == "teardown_not_this_session"


def test_dut_restore_needs_a_receipt_for_every_node_and_the_baseline_policy(world) -> None:
    setup(world, with_run=False, policy_hash=BASELINE_HASH)
    world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    missing = restores(world)[:2]  # no receipt for the sink
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_restore(RESERVATION, missing, actor=OPERATOR)
    assert err.value.code == "dut_not_restored" and "sink" in err.value.details["nodes"]
    drifted = restores(world, policy_hash=canonical_hash({"policy": "changed"}))
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_restore(RESERVATION, drifted, actor=OPERATOR)
    assert "restored policy differs" in err.value.details["nodes"]
    no_receipt = [RestoreReceipt(node=r.node, receipt_ids=()) for r in restores(world)]
    with pytest.raises(CloseoutIncompleteError):
        world.closeout.record_restore(RESERVATION, no_receipt, actor=OPERATOR)
    assert "dut_not_restored" in refused(world, CloseoutStep.DUT_RESTORED)
    world.closeout.record_restore(RESERVATION, restores(world), actor=OPERATOR)


def test_secret_and_licence_removal_must_cover_everything_agreed(world) -> None:
    setup(world, with_run=False)
    world.closeout.revoke_vendor_access(RESERVATION, actor=OPERATOR)
    other = SecretRef(ref="secret://tenant-a/poc/other")
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_secret_removal(RESERVATION, [other], actor=OPERATOR)
    assert err.value.code == "secrets_not_removed" and SECRET.ref in err.value.details["refs"]
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_licence_removal(RESERVATION, [], actor=OPERATOR)
    assert err.value.code == "licences_not_removed"
    world.closeout.record_secret_removal(RESERVATION, [other, SECRET], actor=OPERATOR)
    world.closeout.record_licence_removal(RESERVATION, ["shield-eval-licence"], actor=OPERATOR)


def test_evidence_must_be_retained_for_every_run_never_erased(world) -> None:
    _, runs = setup(world)
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_evidence_retained(RESERVATION, [], actor=OPERATOR)
    assert err.value.code == "evidence_not_retained"
    unverified = runs[0].model_copy(
        update={"result": runs[0].result.model_copy(update={"package_verified": False})}
    )
    with pytest.raises(CloseoutIncompleteError):
        world.closeout.record_evidence_retained(RESERVATION, [unverified], actor=OPERATOR)
    record = world.closeout.record_evidence_retained(RESERVATION, runs, actor=OPERATOR)
    assert record.entry(CloseoutStep.EVIDENCE_RETAINED).refs == (runs[0].id,)
    # the package the run exported is still on disk after closeout
    from pathlib import Path

    assert Path(runs[0].result.package_dir).exists()


def test_the_range_is_never_released_with_an_open_item(world) -> None:
    revision, runs = setup(world)
    with pytest.raises(CloseoutIncompleteError) as err:
        world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR)
    assert err.value.code == "closeout_steps_open"
    assert set(err.value.details["open_items"].split(",")) == {
        s.value for s in CloseoutStep if s is not CloseoutStep.RANGE_RELEASED
    }
    complete_all_but_release(world, revision, runs)
    for bad in (
        teardown(released=False),
        teardown(state=RangeState.TEARDOWN),
        teardown(released=False, state=RangeState.INVALID),
    ):
        with pytest.raises(CloseoutIncompleteError) as err:
            world.closeout.record_release(RESERVATION, bad, actor=OPERATOR)
        assert err.value.code == "range_not_released"
    assert not world.closeout.get(RESERVATION, tenant=TENANT).complete
    assert world.closeout.record_release(RESERVATION, teardown(), actor=OPERATOR).complete
    assert "closeout_steps_open" in refused(world, CloseoutStep.RANGE_RELEASED)


def test_closeout_is_tenant_scoped(world) -> None:
    setup(world, with_run=False)
    from cyberrange.poc import CharterNotFoundError

    with pytest.raises(CharterNotFoundError):
        world.closeout.get(RESERVATION, tenant="tenant-b")
