"""Rework round 1: session attestations are authorized (the vendor never vouches for its own
gates), baselines age out, enforcement lapses with its approval, and run limits are checked."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.domain import AuditOutcome, ControlClass, Principal, Role
from cyberrange.poc import (
    AttestationDeniedError,
    BypassTestResult,
    OutsideCharterError,
    PocGateError,
    VendorTargetRef,
    is_negative,
    management_boundary,
    scope_violations,
)
from cyberrange.testcases import EnforcementMode

from ._world import (
    CREATOR,
    OPERATOR,
    RESERVATION,
    TENANT,
    VENDOR,
    healthy_readings,
    make_charter,
    management_topology,
    runs_conftest,
    runs_fixtures,
)

IPS = ControlClass.IPS
NEGATIVE = "tcs_ipsMalformedHeader"
EVALUATOR = Principal(id="eval-1", tenant=TENANT, roles=(Role.EVALUATOR,))
DEPUTY = Principal(id="operator-1", tenant=TENANT, roles=(Role.TRAINER,))  # named in the charter
TRAINEE = Principal(id="trainee-1", tenant=TENANT, roles=(Role.TRAINEE,))
VENDOR_NAMED = Principal(id="poc-lead", tenant=TENANT, roles=(Role.VENDOR_OPERATOR,))


def bypass(world, forwarded=False):
    return BypassTestResult(
        path="hw-bypass",
        induced_failure="power_loss",
        traffic_forwarded_when_failed=forwarded,
        observed_at=world.clock.now(),
    )


def calls(world, actor):
    revision = world.revision(IPS)
    s = world.sessions
    return {
        "baseline": lambda: s.record_baseline(RESERVATION, healthy_readings(), actor=actor),
        "observations": lambda: s.record_observations(
            RESERVATION, actor=actor, bypass_test=bypass(world)
        ),
        "revoke_baseline": lambda: s.revoke_baseline(RESERVATION, actor=actor, reason="drift"),
        "disable": lambda: s.disable_enforcement(RESERVATION, actor=actor, reason="drift"),
        "attach": lambda: s.attach_range(RESERVATION, "rng_000009", actor=actor),
        "request_enf": lambda: s.request_enforcement(RESERVATION, revision, requester=actor),
        "enable_enf": lambda: s.enable_enforcement(RESERVATION, revision, actor=actor),
    }


@pytest.mark.parametrize(
    "name",
    [
        "baseline",
        "observations",
        "revoke_baseline",
        "disable",
        "attach",
        "request_enf",
        "enable_enf",
    ],
)
@pytest.mark.parametrize("actor", [VENDOR, VENDOR_NAMED, TRAINEE])
def test_vendors_and_bystanders_cannot_change_session_state(world, name, actor) -> None:
    world.open_session(IPS)
    before = world.sessions.get(RESERVATION, tenant=TENANT)
    with pytest.raises(AttestationDeniedError) as err:
        calls(world, actor)[name]()
    assert err.value.code == "attestation_not_permitted"
    assert world.sessions.get(RESERVATION, tenant=TENANT) == before  # nothing changed
    denied = [e for e in world.events() if e.outcome is AuditOutcome.DENIED and e.actor == actor.id]
    assert denied and denied[-1].details["reason_code"] == "attestation_not_permitted"


@pytest.mark.parametrize("actor", [OPERATOR, EVALUATOR, DEPUTY, CREATOR])
def test_operators_evaluators_and_named_stop_authority_may_attest(world, actor) -> None:
    world.open_session(IPS)
    session = calls(world, actor)["baseline"]()
    assert session.baseline_healthy and session.baseline.recorded_by == actor.id
    session = calls(world, actor)["observations"]()
    assert session.observations_by == actor.id and session.observations.bypass_test
    assert calls(world, actor)["revoke_baseline"]().baseline is None
    assert calls(world, actor)["disable"]().enforcement is None
    assert calls(world, actor)["attach"]().range_attached_by == actor.id
    events = [e for e in world.events() if e.actor == actor.id]
    assert {"poc.baseline.record", "poc.observations.record", "poc.session.range"} <= {
        e.action for e in events
    }


def test_the_active_operator_named_in_the_charter_may_attest(world) -> None:
    revision = world.revision(IPS)
    charter = make_charter(IPS, topology=revision, active_operator="shift-lead")
    world.open_session(IPS, charter=charter)
    shift = Principal(id="shift-lead", tenant=TENANT, roles=(Role.TRAINER,))
    assert world.sessions.record_baseline(
        RESERVATION, healthy_readings(), actor=shift
    ).baseline_healthy


def test_a_vendor_cannot_self_attest_the_bypass_test_to_open_enforcement(world) -> None:
    revision = world.revision(IPS)
    world.open_session(IPS)
    with pytest.raises(AttestationDeniedError):
        world.sessions.record_observations(RESERVATION, actor=VENDOR, bypass_test=bypass(world))
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant=TENANT)
    assert "ips.bypass_test_observed" in gate.failed_codes


# ---- baseline age ---------------------------------------------------------------------


def test_a_stale_baseline_blocks_negative_stimulus(world) -> None:
    world.sessions._baseline_max_age = timedelta(hours=1)
    world.open_session(IPS)
    world.baseline()
    world.clock.advance(3600)  # exactly the maximum age: still fine
    assert world.sessions.request_run(world.request(NEGATIVE, "n1")).id
    world.clock.advance(1)
    with pytest.raises(PocGateError) as err:
        world.sessions.request_run(world.request(NEGATIVE, "n2"))
    assert err.value.code == "baseline_not_healthy"
    world.baseline()
    assert world.sessions.request_run(world.request(NEGATIVE, "n2")).id


# ---- enforcement lapses with its approval ------------------------------------------------


def test_a_lapsed_or_revoked_enforcement_approval_switches_enforcement_off(world) -> None:
    from .test_session import bypass_ok, finish_observe_run

    revision = world.revision(IPS)
    world.open_session(IPS)
    world.baseline()
    finish_observe_run(world)
    world.sessions.record_observations(RESERVATION, actor=OPERATOR, bypass_test=bypass_ok(world))
    request = world.sessions.request_enforcement(RESERVATION, revision, requester=CREATOR)
    session = world.sessions.get(RESERVATION, tenant=TENANT)
    subject = world.sessions.enforcement_subject_hash(session, revision)
    for role in (Role.TEST_OWNER, Role.RANGE_OPERATOR):
        world.run.approvals.approve(
            request.id, approver=runs_conftest.approver(role), role=role, subject_hash=subject
        )
    world.sessions.enable_enforcement(RESERVATION, revision, actor=OPERATOR)
    assert world.sessions.get(RESERVATION, tenant=TENANT).enforcement_enabled
    # the approval lapses (revoked here; expiry takes the same path: the T03 decision is
    # no longer `allow`, and the charter's own approval is untouched)
    world.run.approvals.revoke(request.id, actor=CREATOR, reason="withdrawn")
    assert world.charters.is_approved("poc_000001")
    with pytest.raises(PocGateError) as err:
        world.sessions.request_run(world.request(NEGATIVE, "e2", EnforcementMode.ENFORCEMENT))
    assert err.value.code == "enforcement_not_enabled"
    assert not world.sessions.get(RESERVATION, tenant=TENANT).enforcement_enabled
    assert world.events("poc.enforcement.lapse")


# ---- run limits and classification -----------------------------------------------------------


def test_the_runs_end_must_fit_inside_the_charter_window(world) -> None:
    world.open_session(IPS)
    plan = world.plan("tcs_ipsBaselineHttp")
    limit = plan.limits.max_duration_seconds
    charter = world.charters.stored("poc_000001").charter
    edge = charter.window.end - timedelta(seconds=limit)
    ok = world.request("tcs_ipsBaselineHttp", "w1", starts_at=edge)
    assert world.sessions.request_run(ok).id
    late = world.request("tcs_ipsBaselineHttp", "w2", starts_at=edge + timedelta(seconds=1))
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.request_run(late)
    assert err.value.code == "outside_charter_window"


def test_a_plan_above_standard_training_is_always_negative(world) -> None:
    world.open_session(ControlClass.FIREWALL_NGFW)
    standard = world.request("tcs_ngfwAppidMix", "s1")
    assert standard.plan.safety_class.value == "standard_training" and not is_negative(standard)
    raised = standard.model_copy(
        update={
            "plan": standard.plan.model_copy(
                update={
                    "safety_class": standard.plan.safety_class.__class__("controlled_validation")
                }
            )
        }
    )
    assert is_negative(raised)


# ---- vendor management boundary: switches only ------------------------------------------------


def test_only_switches_and_networks_may_share_the_dut_management_segment(world) -> None:
    topology = management_topology()
    # a lab router (role forwarding) joined to the DUT's management switch is not allowed
    router = next(n for n in topology.nodes if n.id == "oob-dut").evolve(
        id="lab-router", type="router", role="forwarding", plane="lab_data"
    )
    nodes = (*topology.nodes, router)
    from cyberrange.domain import Link

    links = (
        *topology.links,
        Link(id="m-router", type="oob_management", endpoints=("lab-router:m1", "oob-dut:m2")),
    )
    revision = runs_fixtures.approved(topology.evolve(nodes=nodes, links=links))
    assert "lab-router" in management_boundary(revision, "dut")
    found = scope_violations(
        revision=revision,
        dut_nodes=("dut",),
        tenant=TENANT,
        targets=[VendorTargetRef(tenant=TENANT, node="dut")],
    )
    assert [v.code for v in found] == ["vendor_boundary_not_separate"]
    assert "lab-router" in found[0].detail
