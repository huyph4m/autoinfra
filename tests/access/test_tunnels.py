"""AC6 and the site-to-site lifecycle."""

from __future__ import annotations

import pytest

from cyberrange.access import (
    TEARDOWN_ORDER,
    AccessDeniedError,
    RouteMatrixInvalid,
    StepStatus,
    TeardownRecord,
    TunnelState,
)
from cyberrange.domain import IdempotencyConflictError, InvalidTransitionError

from .world import World, good_matrix


def active_tunnel(world: World):  # type: ignore[no-untyped-def]
    tunnel = world.s2s.create_tunnel(
        world.scope, good_matrix(), actor="poc-owner", peer_public_key="FAKE-PEER-PUBLIC"
    )
    world.clock.advance(15 * 60)  # inside the maintenance window
    report = world.s2s.validate_tunnel(tunnel.id, actor="poc-owner")
    assert report.activated, report
    return world.s2s.get_tunnel(tunnel.id)


def test_create_provisions_vrf_keys_and_default_deny_without_routes(world: World) -> None:
    t = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    assert t.state is TunnelState.PROVISIONED and t.vrf == "vrf-poc_000001"
    assert world.backend.advertised_routes(t.id) == ()
    rules = world.backend.firewall_rules(t.id)
    assert rules[-1].action == "deny" and rules[0].destination == "10.20.5.0/28"
    assert t.key_id and world.keys.exists(t.key_id)


def test_create_is_idempotent_and_conflicts_are_rejected(world: World) -> None:
    a = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    assert world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner") == a
    assert world.keys.calls.count("keys.issue") == 1
    with pytest.raises(IdempotencyConflictError):
        world.s2s.create_tunnel(world.scope, good_matrix(mtu=1400), actor="poc-owner")


def test_invalid_matrix_creates_nothing(world: World) -> None:
    with pytest.raises(RouteMatrixInvalid):
        world.s2s.create_tunnel(world.scope, good_matrix(stop_authority=()), actor="poc-owner")
    assert world.store.tunnels_for(world.scope.reservation_id) == ()
    assert world.log == []
    assert "access.violation" in world.audit.actions()


def test_activation_needs_window_and_validation(world: World) -> None:
    t = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    with pytest.raises(AccessDeniedError):  # before the maintenance window
        world.s2s.validate_tunnel(t.id, actor="poc-owner")
    world.clock.advance(15 * 60)
    world.backend.mtu = 1200
    report = world.s2s.validate_tunnel(t.id, actor="poc-owner")
    assert not report.activated and not next(c for c in report.checks if c.name == "mtu").passed
    assert world.backend.advertised_routes(t.id) == ()
    assert world.s2s.get_tunnel(t.id).state is TunnelState.PROVISIONED
    world.backend.mtu = 1420
    assert world.s2s.validate_tunnel(t.id, actor="poc-owner").activated


def test_unapproved_reachable_path_withdraws_routes_and_suspends(world: World) -> None:
    t = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    world.clock.advance(15 * 60)
    world.backend.leaks[t.id] = ["10.99.0.0/24"]
    report = world.s2s.validate_tunnel(t.id, actor="poc-owner")
    assert not report.activated
    assert world.backend.advertised_routes(t.id) == ()
    assert world.s2s.get_tunnel(t.id).state is TunnelState.SUSPENDED


def test_teardown_runs_in_mandated_order(world: World) -> None:  # AC6
    t = active_tunnel(world)
    world.log.clear()
    record = world.s2s.request_stop(t.id, actor="poc-owner", reason="test finished")
    assert record.complete and record.verify()
    assert [s.name for s in record.steps] == list(TEARDOWN_ORDER)
    assert all(s.status is StepStatus.OK for s in record.steps)
    log = world.log
    idx = {
        "withdraw": log.index("dataplane.withdraw_route:10.20.5.0/28"),
        "revoke": next(i for i, e in enumerate(log) if e.startswith("keys.revoke")),
        "keys": next(i for i, e in enumerate(log) if e.startswith("keys.destroy")),
        "rules": log.index("dataplane.remove_firewall_rules"),
    }
    assert idx["withdraw"] < idx["revoke"] < idx["keys"] < idx["rules"]
    assert world.s2s.get_tunnel(t.id).state is TunnelState.CLOSED
    assert world.backend.remaining_paths(t.id) == () and not world.keys.exists(t.key_id or "")


def test_route_withdrawal_failure_fails_closed(world: World) -> None:  # AC6
    t = active_tunnel(world)
    world.backend.fail("withdraw_route", times=99)
    record = world.s2s.teardown(t.id, actor="poc-owner", reason="closeout")
    assert not record.complete and record.verify()
    by_name = {s.name.value: s.status for s in record.steps}
    assert by_name["withdraw_routes"] is StepStatus.FAILED
    assert by_name["revoke_credentials"] is StepStatus.OK  # credentials still revoked
    assert by_name["remove_keys"] is StepStatus.OK
    assert by_name["remove_firewall_rules"] is StepStatus.SKIPPED  # protection kept
    assert by_name["verify_no_path"] is StepStatus.FAILED
    assert "route:10.20.5.0/28" in record.residual_paths
    assert t.key_id is not None and not world.keys.exists(t.key_id)
    assert world.s2s.get_tunnel(t.id).state is TunnelState.TEARDOWN_INCOMPLETE
    assert world.backend.firewall_rules(t.id)  # default-deny still in place
    # retry once the dataplane recovers: a second record, closed, first record retained
    world.backend.fail("withdraw_route", times=0)
    second = world.s2s.teardown(t.id, actor="poc-owner", reason="retry")
    assert second.complete and second.attempt == 2
    assert world.s2s.get_tunnel(t.id).state is TunnelState.CLOSED
    assert [r.id for r in world.s2s.teardown_records(t.id)] == [record.id, second.id]
    assert world.s2s.teardown(t.id, actor="poc-owner", reason="again") == second


def test_credential_failure_marks_incomplete_and_never_closes(world: World) -> None:
    t = active_tunnel(world)
    world.keys.fail("destroy")
    record = world.s2s.teardown(t.id, actor="poc-owner", reason="closeout")
    assert not record.complete
    assert any(r.startswith("key:") for r in record.residual_paths)
    assert world.s2s.get_tunnel(t.id).state is not TunnelState.CLOSED


def test_teardown_record_hash_verifies_and_detects_tampering(world: World) -> None:  # AC6
    t = active_tunnel(world)
    record = world.s2s.teardown(t.id, actor="poc-owner", reason="closeout")
    assert record.verify()
    stored = world.s2s.teardown_records(t.id)[0]
    assert stored == record and stored.verify()
    forged: TeardownRecord = record.evolve(actor="someone-else")
    assert not forged.verify()
    assert not record.evolve(record_hash=None).verify()
    assert record.final_state_hash != record.matrix_hash


def test_only_stop_authority_may_stop(world: World) -> None:
    t = active_tunnel(world)
    with pytest.raises(AccessDeniedError) as exc:
        world.s2s.request_stop(t.id, actor="intruder", reason="stop")
    assert exc.value.code == "stop_not_authorised"
    assert world.s2s.get_tunnel(t.id).state is TunnelState.ACTIVE


def test_violation_suspends_with_routes_withdrawn_first(world: World) -> None:
    t = active_tunnel(world)
    suspended = world.s2s.report_violation(t.id, kind="unexpected advertisement", actor="monitor")
    assert suspended.state is TunnelState.SUSPENDED
    assert world.backend.advertised_routes(t.id) == ()
    assert t.key_id and world.keys.exists(t.key_id)  # credentials kept for investigation
    assert "access.violation" in world.audit.actions()


def test_expiry_sweep_tears_down(world: World) -> None:
    t = active_tunnel(world)
    assert world.s2s.sweep_expired() == ()
    world.clock.advance(3 * 3600)
    (record,) = world.s2s.sweep_expired()
    assert record.tunnel_id == t.id and record.complete


def test_illegal_transitions_are_rejected(world: World) -> None:
    t = world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    with pytest.raises(InvalidTransitionError):
        t.transition(TunnelState.CLOSED, at=world.clock.now(), actor="x", reason="no")
    with pytest.raises(InvalidTransitionError):
        t.transition(TunnelState.ACTIVE, at=world.clock.now(), actor="x", reason="skip validation")


def test_provision_failure_rolls_back(world: World) -> None:
    world.backend.fail("install_firewall_rules")
    with pytest.raises(Exception, match="rolled back"):
        world.s2s.create_tunnel(world.scope, good_matrix(), actor="poc-owner")
    (t,) = world.store.tunnels_for(world.scope.reservation_id)
    assert t.state is TunnelState.CLOSED
    assert world.backend.remaining_paths(t.id) == ()


def test_audit_events_carry_reservation_correlation(world: World) -> None:
    t = active_tunnel(world)
    world.s2s.teardown(t.id, actor="poc-owner", reason="closeout")
    events = [e for e in world.audit.events if e.subject_type == "tunnel"]
    assert {"access.tunnel.create", "access.tunnel.activate", "access.tunnel.teardown"} <= {
        e.action for e in events
    }
    assert all(e.correlation_id == world.scope.correlation_id for e in events)


def test_teardown_resumes_a_tunnel_stuck_in_tearing_down(world: World) -> None:
    t = active_tunnel(world)
    stuck = t.transition(TunnelState.TEARING_DOWN, at=world.clock.now(), actor="x", reason="crash")
    world.store.update_tunnel(stuck)  # the process died after this transition
    record = world.s2s.teardown(t.id, actor="poc-owner", reason="resume")
    assert record.complete and record.attempt == 1
    assert world.s2s.get_tunnel(t.id).state is TunnelState.CLOSED
