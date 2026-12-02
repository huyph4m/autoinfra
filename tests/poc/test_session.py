"""Acceptance 1 and 3: provisioning needs an approved charter and test cases outside the
charter are refused; negative stimulus needs a healthy baseline; enforcement needs the
explicit gate."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from cyberrange.domain import (
    AuditOutcome,
    ControlClass,
    EvidenceValidity,
    Role,
    RunState,
)
from cyberrange.poc import (
    BaselineCheck,
    BusinessBaselineResult,
    BypassTestResult,
    CharterNotApprovedError,
    CharterNotFoundError,
    DutAgreements,
    GateStage,
    OutsideCharterError,
    PocGateError,
    PocProvisioner,
    is_negative,
)
from cyberrange.testcases import EnforcementMode

from ._world import (
    CREATOR,
    OPERATOR,
    OTHER_TENANT,
    RESERVATION,
    RESERVATION_2,
    SECURITY,
    make_charter,
    runs_conftest,
)

IPS = ControlClass.IPS
BENIGN = "tcs_ipsBaselineHttp"
NEGATIVE = "tcs_ipsMalformedHeader"


def codes(world, action: str) -> list[str]:
    return [
        e.details.get("reason_code", "")
        for e in world.events(action)
        if e.outcome is AuditOutcome.DENIED
    ]


# ---- acceptance 1: no provisioning without an approved charter --------------------


def test_unapproved_charter_cannot_be_provisioned(world) -> None:
    revision = world.revision(IPS)
    charter = make_charter(IPS, topology=revision)
    world.create(charter)  # created, never submitted
    with pytest.raises(CharterNotApprovedError):
        world.sessions.authorize_provisioning(
            charter.id,
            reservation_id=RESERVATION,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )
    world.charters.submit(charter.id, principal=CREATOR)  # submitted, not yet approved
    with pytest.raises(CharterNotApprovedError):
        world.sessions.authorize_provisioning(
            charter.id,
            reservation_id=RESERVATION,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )
    assert world.charters.binding_for(RESERVATION) is None
    with pytest.raises(CharterNotFoundError):
        world.sessions.get(RESERVATION, tenant="tenant-a")


class RecordingLifecycle:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def provision(self, plan, *, actor, idempotency_key=None):
        self.calls.append((plan, actor, idempotency_key))
        return SimpleNamespace(range=SimpleNamespace(id="rng_000001"))


def fake_plan(revision, reservation_id=RESERVATION):
    return SimpleNamespace(
        source_revision=SimpleNamespace(id=revision.id, content_hash=revision.content_hash),
        tenant="tenant-a",
        reservation_id=reservation_id,
        correlation_id="cor_000900",
    )


def test_provisioner_never_calls_the_lifecycle_without_an_approved_charter(world) -> None:
    revision = world.revision(IPS)
    charter = make_charter(IPS, topology=revision)
    world.create(charter)
    lifecycle = RecordingLifecycle()
    provisioner = PocProvisioner(sessions=world.sessions, lifecycle=lifecycle)
    with pytest.raises(CharterNotApprovedError):
        provisioner.provision(
            fake_plan(revision), revision=revision, charter_id=charter.id, actor=CREATOR
        )
    assert lifecycle.calls == []

    world.approve_charter(charter)
    result = provisioner.provision(
        fake_plan(revision),
        revision=revision,
        charter_id=charter.id,
        actor=CREATOR,
        idempotency_key="prov-1",
    )
    assert len(lifecycle.calls) == 1 and lifecycle.calls[0][2] == "prov-1"
    assert result.range.id == "rng_000001"
    session = world.sessions.get(RESERVATION, tenant="tenant-a")
    assert session.range_id == "rng_000001" and session.charter_id == charter.id

    # approval revoked after the fact: a new reservation cannot be provisioned
    world.charters.revoke(charter.id, actor=SECURITY, reason="withdrawn")
    with pytest.raises(CharterNotApprovedError):
        provisioner.provision(
            fake_plan(revision, RESERVATION_2),
            revision=revision,
            charter_id=charter.id,
            actor=CREATOR,
        )
    assert len(lifecycle.calls) == 1


def test_provisioner_refuses_a_plan_from_another_revision_or_tenant(world) -> None:
    revision = world.revision(IPS)
    other = world.revision(ControlClass.IDS)
    charter = make_charter(IPS, topology=revision)
    world.approve_charter(charter)
    lifecycle = RecordingLifecycle()
    provisioner = PocProvisioner(sessions=world.sessions, lifecycle=lifecycle)
    with pytest.raises(OutsideCharterError) as err:
        provisioner.provision(
            fake_plan(other), revision=revision, charter_id=charter.id, actor=CREATOR
        )
    assert err.value.code == "plan_revision_mismatch"
    with pytest.raises(CharterNotFoundError):
        provisioner.provision(
            fake_plan(revision), revision=revision, charter_id=charter.id, actor=OTHER_TENANT
        )
    assert lifecycle.calls == []


def test_provisioning_checks_topology_pin_gate_and_safety(world) -> None:
    revision = world.revision(IPS)
    ids_revision = world.revision(ControlClass.IDS)

    # the charter pins another topology revision
    pinned = make_charter(IPS, topology=ids_revision)
    world.approve_charter(pinned)
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.authorize_provisioning(
            pinned.id,
            reservation_id=RESERVATION,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )
    assert err.value.code == "topology_outside_charter"

    # the special gate fails at design time: no fail mode agreed for an IPS
    gated = make_charter(
        IPS, charter_id="poc_000002", topology=revision, agreements=DutAgreements()
    )
    world.approve_charter(gated)
    with pytest.raises(PocGateError) as err:
        world.sessions.authorize_provisioning(
            gated.id,
            reservation_id=RESERVATION,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )
    assert "ips.fail_mode_agreed" in err.value.details["failed"]
    assert world.charters.binding_for(RESERVATION) is None

    # the class's T03 safety rule fails (duration over the limit)
    long = make_charter(
        IPS, charter_id="poc_000003", topology=revision, max_run_duration_seconds=50_000
    )
    world.approve_charter(long)
    with pytest.raises(Exception) as err:
        world.sessions.authorize_provisioning(
            long.id,
            reservation_id=RESERVATION,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )
    assert err.value.code == "policy_denied"
    assert world.charters.binding_for(RESERVATION) is None


def test_authorize_is_idempotent_and_a_reservation_never_changes_charter(world) -> None:
    session = world.open_session(IPS)
    again = world.open_session(IPS)
    assert again == session
    other = make_charter(IPS, charter_id="poc_000002", topology=world.revision(IPS), title="other")
    with pytest.raises(Exception) as err:
        world.open_session(IPS, charter=other)
    assert err.value.code == "reservation_bound_elsewhere"


# ---- acceptance 1: test cases outside the charter are refused ---------------------


def test_test_case_outside_the_charter_is_refused(world) -> None:
    world.open_session(IPS)
    outside = world.request("tcs_ipsPcapReplay", "run-x")
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.request_run(outside)
    assert err.value.code == "test_case_outside_charter"
    assert world.run.controller.list_runs() == ()
    assert "test_case_outside_charter" in codes(world, "poc.run.refused")
    # a permitted one goes through, and the T14 idempotency is preserved
    run = world.sessions.request_run(world.request(BENIGN, "run-1"))
    assert run.state is RunState.DRAFT
    assert world.sessions.request_run(world.request(BENIGN, "run-1")).id == run.id
    assert len(world.run.controller.list_runs()) == 1
    assert len(world.sessions.get(RESERVATION, tenant="tenant-a").runs) == 1


def test_run_for_a_reservation_without_a_poc_session_is_refused(world) -> None:
    world.open_session(IPS)
    request = world.request(BENIGN, "run-2", reservation_id=RESERVATION_2)
    with pytest.raises(CharterNotFoundError):
        world.sessions.request_run(request)
    assert world.run.controller.list_runs() == ()


def test_run_limits_window_targets_and_topology_are_charter_bound(world) -> None:
    charter = make_charter(IPS, topology=world.revision(IPS), max_run_duration_seconds=60)
    world.open_session(IPS, charter=charter)
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.request_run(world.request(BENIGN, "r1"))
    assert err.value.code == "duration_outside_charter"


def test_run_outside_window_or_aimed_at_unnamed_targets_is_refused(world) -> None:
    from cyberrange.poc import PocScope

    revision = world.revision(IPS)
    narrow = make_charter(
        IPS,
        topology=revision,
        scope=PocScope(target_nodes=("db",), dut_nodes=("dut",)),
    )
    world.open_session(IPS, charter=narrow)
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.request_run(world.request(BENIGN, "r1"))  # targets the sink
    assert err.value.code == "target_outside_charter"
    assert "sink" in err.value.details["targets"]


def test_run_starting_outside_the_charter_window_is_refused(world) -> None:
    world.open_session(IPS)
    late = world.request(BENIGN, "r1", starts_at=world.clock.now() + timedelta(days=90))
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.request_run(late)
    assert err.value.code == "outside_charter_window"


def test_revoked_charter_stops_run_requests(world) -> None:
    world.open_session(IPS)
    world.charters.revoke("poc_000001", actor=SECURITY, reason="withdrawn")
    with pytest.raises(CharterNotApprovedError):
        world.sessions.request_run(world.request(BENIGN, "r1"))


# ---- acceptance 3: baseline before negative stimulus ---------------------------------


def test_negative_stimulus_classification_fails_closed(world) -> None:
    world.open_session(IPS)
    assert not is_negative(world.request(BENIGN))
    assert is_negative(world.request(NEGATIVE, "k2"))
    assert is_negative(world.request("tcs_ipsPcapReplay", "k3"))
    benign_flagged = world.request(BENIGN, "k4", expect_detect={"req_baseline_http": True})
    assert is_negative(benign_flagged)


def test_negative_stimulus_cannot_start_before_a_healthy_baseline(world) -> None:
    world.open_session(IPS)
    # no baseline at all
    with pytest.raises(PocGateError) as err:
        world.sessions.request_run(world.request(NEGATIVE, "n1"))
    assert err.value.code == "baseline_not_healthy"
    assert world.run.controller.list_runs() == ()
    # a benign run is allowed (it is how a baseline is built)
    world.sessions.request_run(world.request(BENIGN, "b1"))
    # every baseline check is mandatory: omitting or failing any one blocks
    for check in BaselineCheck:
        for kw in ({"fail": (check,)}, {"omit": (check,)}):
            world.baseline(**kw)
            with pytest.raises(PocGateError) as err:
                world.sessions.request_run(world.request(NEGATIVE, "n2"))
            assert err.value.code == "baseline_not_healthy", (check, kw)
    assert len(world.run.controller.list_runs()) == 1
    # healthy baseline: it may be requested
    session = world.baseline()
    assert session.baseline_healthy
    run = world.sessions.request_run(world.request(NEGATIVE, "n3"))
    assert run.state is RunState.DRAFT


def test_baseline_revoked_before_start_blocks_the_start(world) -> None:
    world.open_session(IPS)
    world.baseline()
    run = world.sessions.request_run(world.request(NEGATIVE, "n1"))
    world.run.approve(run.id)
    world.sessions.revoke_baseline(RESERVATION, actor=OPERATOR, reason="drift")
    with pytest.raises(PocGateError) as err:
        world.sessions.start_run(run.id, actor=OPERATOR)
    assert err.value.code == "baseline_not_healthy"
    assert world.run.controller.get(run.id).state is RunState.APPROVED
    world.baseline()
    done = world.sessions.start_run(run.id, actor=OPERATOR)
    assert done.state is RunState.CLOSED


def test_ngfw_business_baseline_is_part_of_the_gate_before_negative_stimulus(world) -> None:
    control = ControlClass.FIREWALL_NGFW
    world.open_session(control)
    world.baseline()
    request = world.request("tcs_ngfwEnforcementBlock", "n1")
    with pytest.raises(PocGateError) as err:
        world.sessions.request_run(request)
    assert "ngfw.business_baseline_validated" in err.value.details["failed"]
    now = world.clock.now()
    world.sessions.record_observations(
        RESERVATION,
        actor=OPERATOR,
        business_baseline=BusinessBaselineResult(
            flows_validated=("f1", "f2"), healthy=True, observed_at=now
        ),
    )
    assert world.sessions.request_run(request).state is RunState.DRAFT


def test_unhealthy_baseline_is_audited_as_a_failure(world) -> None:
    world.open_session(IPS)
    world.baseline(fail=(BaselineCheck.TIME_SYNC,))
    events = world.events("poc.baseline.record")
    assert events[-1].outcome is AuditOutcome.FAILURE
    assert list(events[-1].details["failed"]) == ["time_sync"]
    assert world.sessions.get(RESERVATION, tenant="tenant-a").baseline.failed == (
        BaselineCheck.TIME_SYNC,
    )


# ---- acceptance 3: enforcement only through the explicit gate -----------------------

ENFORCE = EnforcementMode.ENFORCEMENT
OBSERVE = EnforcementMode.OBSERVATION


def bypass_ok(world, forwarded: bool = False):
    return BypassTestResult(
        path="hw-bypass",
        induced_failure="power_loss",
        traffic_forwarded_when_failed=forwarded,
        observed_at=world.clock.now(),
    )


def finish_observe_run(world, key: str = "obs-1"):
    run = world.sessions.request_run(world.request(NEGATIVE, key, OBSERVE))
    world.run.approve(run.id)
    done = world.sessions.start_run(run.id, actor=OPERATOR)
    assert done.result.validity is EvidenceValidity.VALID
    return done


def test_enforcement_cannot_be_enabled_without_the_explicit_gate(world) -> None:
    revision = world.revision(IPS)
    world.open_session(IPS)
    world.baseline()

    # an enforcement-mode run is refused: enforcement has not been enabled
    with pytest.raises(PocGateError) as err:
        world.sessions.request_run(world.request(NEGATIVE, "e0", ENFORCE))
    assert err.value.code == "enforcement_not_enabled"

    # the gate reports every missing reason: no observe-only run yet, no bypass test
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant="tenant-a")
    assert not gate.passed
    assert {"poc.observe_only_completed", "ips.bypass_test_observed"} <= set(gate.failed_codes)
    assert gate.stage is GateStage.ENFORCEMENT
    with pytest.raises(PocGateError):
        world.sessions.request_enforcement(RESERVATION, revision, requester=CREATOR)
    with pytest.raises(PocGateError):
        world.sessions.enable_enforcement(RESERVATION, revision, actor=OPERATOR)

    # observe-only run with valid evidence, and the bypass test observed as agreed
    finish_observe_run(world)
    world.sessions.record_observations(RESERVATION, actor=OPERATOR, bypass_test=bypass_ok(world))
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant="tenant-a")
    assert gate.passed, gate.failed_codes

    # gate passes but there is no approval yet: still not enabled
    with pytest.raises(PocGateError) as err:
        world.sessions.enable_enforcement(RESERVATION, revision, actor=OPERATOR)
    assert err.value.code == "enforcement_not_requested"
    request = world.sessions.request_enforcement(RESERVATION, revision, requester=CREATOR)
    with pytest.raises(PocGateError) as err:
        world.sessions.enable_enforcement(RESERVATION, revision, actor=OPERATOR)
    assert err.value.code == "enforcement_not_approved"
    assert set(err.value.details["required_approver_roles"]) == {"test_owner", "range_operator"}
    assert not world.sessions.get(RESERVATION, tenant="tenant-a").enforcement_enabled
    with pytest.raises(PocGateError):
        world.sessions.request_run(world.request(NEGATIVE, "e1", ENFORCE))

    session = world.sessions.get(RESERVATION, tenant="tenant-a")
    subject = world.sessions.enforcement_subject_hash(session, revision)
    for role in (Role.TEST_OWNER, Role.RANGE_OPERATOR):
        world.run.approvals.approve(
            request.id,
            approver=runs_conftest.approver(role),
            role=role,
            subject_hash=subject,
        )
    enabled = world.sessions.enable_enforcement(RESERVATION, revision, actor=OPERATOR)
    assert enabled.enforcement_enabled and not enabled.enforcement.observe_waived
    assert enabled.enforcement.observe_run_ids

    # now an enforcement-mode run may be requested and runs
    run = world.sessions.request_run(world.request(NEGATIVE, "e2", ENFORCE))
    world.run.approve(run.id)
    assert world.sessions.start_run(run.id, actor=OPERATOR).state is RunState.CLOSED

    # re-baselining voids the enablement
    world.baseline()
    assert not world.sessions.get(RESERVATION, tenant="tenant-a").enforcement_enabled
    with pytest.raises(PocGateError):
        world.sessions.request_run(world.request(NEGATIVE, "e3", ENFORCE))


def test_observe_only_can_be_waived_only_by_the_charter(world) -> None:
    revision = world.revision(IPS)
    waived = make_charter(
        IPS, topology=revision, observe_first=False, observe_waiver_reason="vendor-agreed"
    )
    world.open_session(IPS, charter=waived)
    world.baseline()
    world.sessions.record_observations(RESERVATION, actor=OPERATOR, bypass_test=bypass_ok(world))
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant="tenant-a")
    assert gate.passed
    assert any(
        "waived" in f.detail for f in gate.findings if f.code == "poc.observe_only_completed"
    )


def test_observation_that_contradicts_the_agreement_blocks_enforcement(world) -> None:
    revision = world.revision(IPS)
    world.open_session(IPS)
    world.baseline()
    finish_observe_run(world)
    # fail-closed was agreed but the DUT passed traffic when failed
    world.sessions.record_observations(
        RESERVATION, actor=OPERATOR, bypass_test=bypass_ok(world, forwarded=True)
    )
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant="tenant-a")
    assert "ips.bypass_test_observed" in gate.failed_codes
    with pytest.raises(PocGateError):
        world.sessions.request_enforcement(RESERVATION, revision, requester=CREATOR)


def test_a_failed_or_partial_observe_run_does_not_count(world) -> None:
    world.open_session(IPS)
    world.baseline()
    revision = world.revision(IPS)
    run = world.sessions.request_run(world.request(NEGATIVE, "obs-1", OBSERVE))
    world.run.approve(run.id)
    # never started: the run exists but no valid evidence does
    gate = world.sessions.enforcement_gate(RESERVATION, revision, tenant="tenant-a")
    assert "poc.observe_only_completed" in gate.failed_codes
    assert world.sessions.get(RESERVATION, tenant="tenant-a").observe_run_ids() == ()


def test_a_run_that_was_not_requested_through_the_session_cannot_start_here(world) -> None:
    world.open_session(IPS)
    with world.extra["guard"].passage(RESERVATION):  # a run made outside the session service
        outside = world.run.controller.request_run(world.request(BENIGN, "direct"))
    with pytest.raises(OutsideCharterError) as err:
        world.sessions.start_run(outside.id, actor=OPERATOR)
    assert err.value.code == "run_not_in_session"


def test_tenant_isolation_of_sessions(world) -> None:
    world.open_session(IPS)
    with pytest.raises(CharterNotFoundError):
        world.sessions.get(RESERVATION, tenant="tenant-b")
    with pytest.raises(CharterNotFoundError):
        world.sessions.record_baseline(RESERVATION, [], actor=OTHER_TENANT)
