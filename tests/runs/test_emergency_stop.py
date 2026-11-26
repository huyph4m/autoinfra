"""Acceptance 6: an emergency stop halts all running adapters, retains evidence, and a
second stop is a no-op."""

from __future__ import annotations

import pytest

from cyberrange.domain import EvidenceValidity, PolicyDeniedError, RunPhase, RunState
from cyberrange.runs import EndCondition
from cyberrange.stimulus import engine_status

from .conftest import OPERATOR, OUTSIDER, REQUESTER, TENANT, World

BUNDLE = "tcs_bundleIpsEdr"  # three adapters running at once


def test_operator_stop_halts_every_running_adapter_and_retains_results(world: World) -> None:
    observed: dict[str, object] = {}

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 30 and "stopped" not in observed:
            before = [
                engine_status(r.attributes)
                for a in world.site.adapters
                for r in a.provider_inventory("res_000001")
            ]
            observed["running"] = before
            world.controller.emergency_stop(run_id, principal=OPERATOR, reason="operator abort")
            observed["stopped"] = [
                engine_status(r.attributes)
                for a in world.site.adapters
                for r in a.provider_inventory("res_000001")
            ]

    world.on_tick(hook)
    record = world.run(BUNDLE)

    assert observed["running"] == ["running"] * 3
    assert observed["stopped"] == ["stopped"] * 3  # every running adapter halted at once
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.STOPPED
    assert record.stop is not None and record.stop.source == "operator"
    assert record.stop.requested_by == OPERATOR.id
    assert set(record.stop.halted_engines) == {
        "req_bundle_baseline",
        "req_bundle_craft",
        "req_bundle_endpoint",
    }
    assert len(record.stop.receipt_digests) == 3
    # results retained: partial ground truth of every engine is in the package
    for engine in record.stop.halted_engines:
        truth = world.package_json(record, f"ground_truth.{engine}.json")
        assert truth["stop_reason"] == "emergency_stop" and truth["partial"] is True
        assert truth["elapsed_seconds"] == 30
        world.package_json(record, f"stop_receipt.{engine}.json")
    assert record.result.package_verified
    # the interrupted stimulus phase did not complete: failed (never a pass or a fail result)
    assert record.result.validity is EvidenceValidity.FAILED
    # the stimulus phase was interrupted: never scored, later phases never ran
    card = world.package_json(record, "scorecard.json")
    scored = [p["phase"] for p in card["phases"] if p["scored"]]
    assert scored == ["health_check", "baseline"]
    assert record.phase(RunPhase.STIMULUS).note.startswith("phase interrupted: operator abort")
    assert RunPhase.RECOVERY not in {p.phase for p in record.phases}
    # cleanup still ran
    assert [r for a in world.site.adapters for r in a.provider_inventory("res_000001")] == []
    assert world.identities.is_revoked(record.identity)


def test_a_second_stop_is_a_no_op(world: World) -> None:
    calls: list = []

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 30 and not calls:
            first = world.controller.emergency_stop(run_id, principal=OPERATOR, reason="first")
            receipts_after_first = len(world.receipts(first))
            audit_after_first = world.audit.count()
            second = world.controller.emergency_stop(run_id, principal=OPERATOR, reason="second")
            calls.append((first, second, receipts_after_first, audit_after_first))
            assert len(world.receipts(second)) == receipts_after_first
            assert world.audit.count() == audit_after_first

    world.on_tick(hook)
    record = world.run(BUNDLE)
    ((first, second, _, _),) = calls
    assert second == first  # unchanged record
    assert record.stop.reason == "first"  # the second stop never overwrites the first
    assert [t.to_state for t in record.history].count("stopped") == 1


def test_stopping_a_closed_run_is_a_no_op(world: World) -> None:
    record = world.run("tcs_ipsBaselineHttp")
    receipts = len(world.receipts(record))
    after = world.controller.emergency_stop(record.id, principal=OPERATOR, reason="late")
    assert after == record
    assert len(world.receipts(after)) == receipts


def test_stop_before_the_run_starts_closes_it_without_any_stimulus(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    stopped = world.controller.emergency_stop(approved.id, principal=OPERATOR, reason="cancel")
    assert stopped.state is RunState.CLOSED
    assert stopped.end_condition is EndCondition.STOPPED
    assert [t.to_state for t in stopped.history][-3:] == ["stopped", "cleaning", "closed"]
    assert world.receipts(stopped) == []  # no stimulus was ever created or started
    assert stopped.result is not None and stopped.result.package_verified
    assert stopped.result.validity is EvidenceValidity.FAILED  # nothing ran: failed, never a pass
    # a stopped run can no longer be started
    again = world.controller.start(approved.id)
    assert again == stopped and world.receipts(again) == []


def test_stop_of_a_draft_run_is_a_no_op_for_adapters(world: World) -> None:
    draft = world.controller.request_run(world.request(world.plan("tcs_ipsBaselineHttp")))
    stopped = world.controller.emergency_stop(draft.id, principal=OPERATOR, reason="withdrawn")
    assert stopped.state is RunState.CLOSED and world.receipts(stopped) == []


def test_only_a_stop_authority_may_stop_a_run(world: World) -> None:
    record = world.approved_run("tcs_ipsBaselineHttp")
    with pytest.raises(PolicyDeniedError):
        world.controller.emergency_stop(record.id, principal=OUTSIDER, reason="nope")
    # a trainer needs reservation membership (policy), so without it the stop is refused
    with pytest.raises(PolicyDeniedError):
        world.controller.emergency_stop(record.id, principal=REQUESTER, reason="nope")
    assert world.controller.get(record.id).stop is None


def test_stop_is_never_blocked_by_the_reservation_window(world: World) -> None:
    record = world.approved_run("tcs_ipsBaselineHttp")
    world.clock.advance(10 * 86400)  # far outside any window
    stopped = world.controller.emergency_stop(record.id, principal=OPERATOR, reason="late")
    assert stopped.state is RunState.CLOSED


def test_cross_tenant_principal_cannot_stop(world: World) -> None:
    from cyberrange.domain import Principal, Role

    record = world.approved_run("tcs_ipsBaselineHttp")
    foreign = Principal(id="op-b", tenant="tenant-b", roles=(Role.RANGE_OPERATOR,))
    with pytest.raises(PolicyDeniedError):
        world.controller.emergency_stop(record.id, principal=foreign, reason="x")
    assert TENANT == "tenant-a"
