"""T29: charter-bound reservations are reachable only through the POC services, and
attestations are authorized by the T03 action ``poc.session_attest``."""

from __future__ import annotations

import threading

import pytest

from cyberrange.domain import AuditOutcome, ControlClass, Principal, Role, RunState
from cyberrange.poc import AttestationDeniedError
from cyberrange.policy import Action, PolicyEngine, ResourceContext
from cyberrange.runs.controller import PocSessionRequiredError

from ._world import OPERATOR, RESERVATION, RESERVATION_2, TENANT, VENDOR, make_charter

IPS = ControlClass.IPS
BENIGN = "tcs_ipsBaselineHttp"


def test_direct_run_calls_are_refused_once_a_session_binds_the_reservation(world) -> None:
    unbound = world.run.controller.request_run(
        world.request(BENIGN, "free", reservation_id=RESERVATION_2)
    )
    assert unbound.reservation_id == RESERVATION_2  # not bound: the controller works as before

    world.open_session(IPS)
    with pytest.raises(PocSessionRequiredError) as raised:
        world.run.controller.request_run(world.request(BENIGN, "direct"))
    assert raised.value.code == "poc_session_required"
    assert all(r.reservation_id != RESERVATION for r in world.run.controller.list_runs())

    # through the session service the same request is created, and cannot be started directly
    run = world.sessions.request_run(world.request(BENIGN, "via-session"))
    world.run.approve(run.id)
    with pytest.raises(PocSessionRequiredError):
        world.run.controller.start(run.id)
    assert world.run.controller.get(run.id).state is RunState.APPROVED
    started = world.sessions.start_run(run.id, actor=OPERATOR)
    assert started.state is RunState.CLOSED


def test_a_binding_alone_is_enough_to_refuse_direct_calls(world) -> None:
    charter = make_charter(IPS, topology=world.revision(IPS))
    world.approve_charter(charter)
    world.charters.bind_reservation(
        charter.id, RESERVATION, actor=OPERATOR.evolve(roles=(Role.RANGE_OPERATOR,))
    )
    assert world.extra["guard"].refuses(RESERVATION)
    with pytest.raises(PocSessionRequiredError):
        world.run.controller.request_run(world.request(BENIGN, "direct"))


def test_the_passage_is_per_reservation_per_thread_and_always_closed(world) -> None:
    guard = world.extra["guard"]
    world.open_session(IPS)
    assert guard.refuses(RESERVATION)
    with guard.passage(RESERVATION):
        assert not guard.refuses(RESERVATION)
        with guard.passage(RESERVATION):
            assert not guard.refuses(RESERVATION)
        assert not guard.refuses(RESERVATION)  # nested exit keeps the outer passage
        seen: list[bool] = []
        thread = threading.Thread(target=lambda: seen.append(guard.refuses(RESERVATION)))
        thread.start()
        thread.join()
        assert seen == [True]  # another thread is not let through
    assert guard.refuses(RESERVATION)
    with pytest.raises(RuntimeError), guard.passage(RESERVATION):
        raise RuntimeError("boom")
    assert guard.refuses(RESERVATION)  # closed even when the call failed
    other = world.charters.binding_for(RESERVATION_2)
    assert other is None and not guard.refuses(RESERVATION_2)
    with guard.passage(RESERVATION_2):
        assert guard.refuses(RESERVATION)  # a passage for one reservation lets no other through


def test_a_run_refused_by_the_session_gates_is_not_created_via_the_controller(world) -> None:
    world.open_session(IPS)
    with pytest.raises(Exception):  # noqa: B017 - the gate error type is covered in test_session
        world.sessions.request_run(world.request("tcs_ipsMalformedHeader", "neg"))  # no baseline
    assert world.run.controller.list_runs() == ()


def test_attestation_is_authorized_by_the_t03_action(world) -> None:
    world.open_session(IPS)
    evaluator = Principal(id="eval-9", tenant=TENANT, roles=(Role.EVALUATOR,))
    policy = world.run.policy
    context = ResourceContext(tenant=TENANT, resource_type="poc_session", resource_id=RESERVATION)
    assert policy.authorize(
        evaluator, Action.POC_SESSION_ATTEST, context, at=world.clock.now()
    ).allowed
    assert not policy.authorize(
        VENDOR, Action.POC_SESSION_ATTEST, context, at=world.clock.now()
    ).allowed
    world.sessions.record_baseline(RESERVATION, [], actor=evaluator)  # allowed: recorded unhealthy

    stranger = Principal(id="stranger-1", tenant=TENANT, roles=(Role.TRAINER,))
    with pytest.raises(AttestationDeniedError):
        world.sessions.record_baseline(RESERVATION, [], actor=stranger)
    denied = [e for e in world.events("poc.baseline.record") if e.outcome is AuditOutcome.DENIED]
    assert denied and list(denied[-1].details["rules"]) == ["default.deny"]


def test_the_service_cannot_be_given_a_policy_that_allows_the_vendor(world) -> None:
    """Even if a bundle allowed the vendor the action, the session service refuses it."""

    class AllowAll(PolicyEngine):
        def authorize(self, principal, action, resource, *, at):  # type: ignore[no-untyped-def]
            return PolicyEngine.default().authorize(
                principal.evolve(roles=(Role.RANGE_OPERATOR,)), action, resource, at=at
            )

    world.open_session(IPS)
    sessions = type(world.sessions)(
        store=world.store,
        charters=world.charters,
        approvals=world.run.approvals,
        policy=AllowAll.default(),
        clock=world.clock,
        ids=world.run.ids,
        audit=world.run.audit,
    )
    with pytest.raises(AttestationDeniedError):
        sessions.record_baseline(RESERVATION, [], actor=VENDOR)


def test_a_live_fire_requester_must_be_a_named_stop_authority(world) -> None:
    """The manifest's stop authority is the live-fire requester, so the charter must name
    them: an unnamed requester is refused before the controller sees anything."""
    from cyberrange.domain import Role, SafetyClass
    from cyberrange.poc import OutsideCharterError, SiteToSiteRoute

    from ._world import CREATOR
    from .test_models_store import live, matrix

    revision = world.revision(IPS)
    charter = live(
        topology=revision, route_matrices=(SiteToSiteRoute(link_id="l-s2s", matrix=matrix()),)
    )
    world.approve_charter(charter)
    world.sessions.authorize_provisioning(
        charter.id,
        reservation_id=RESERVATION,
        revision=revision,
        actor=CREATOR,
        correlation_id="cor_000900",
    )
    plan = world.plan(BENIGN).evolve(safety_class=SafetyClass.LIVE_FIRE_POC)
    unnamed = world.run.request(plan, "live-1", topology_revision=revision)  # trainer-1
    assert "trainer-1" not in charter.stop_authority.names
    with pytest.raises(OutsideCharterError) as raised:
        world.sessions.request_run(unnamed)
    assert raised.value.code == "stop_authority_mismatch"
    denied = [e for e in world.events("poc.run.refused") if e.outcome is AuditOutcome.DENIED]
    assert denied[-1].details["reason_code"] == "stop_authority_mismatch"
    assert world.run.controller.list_runs() == ()

    named = world.run.request(
        plan,
        "live-2",
        topology_revision=revision,
        requested_by=Principal(id="poc-lead", tenant=TENANT, roles=(Role.TRAINER,)),
    )
    with pytest.raises(Exception) as other:  # refused later (gates), not by the stop authority
        world.sessions.request_run(named)
    assert getattr(other.value, "code", "") != "stop_authority_mismatch"
