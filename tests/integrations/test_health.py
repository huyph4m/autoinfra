"""T50 acceptance 1-7 on the service, over in-memory and sqlite stores."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import HealthStatus, NotFoundError
from cyberrange.integrations import (
    HEALTH_REASONS,
    HealthPolicy,
    IntegrationPermissionError,
    IntegrationUnavailableError,
    PreflightDecision,
    Signals,
    platform_id,
)

from .conftest import (
    ADMIN,
    ADMIN_B,
    DEGRADED,
    MARKER,
    OK,
    OTHER,
    ROOT,
    TENANT,
    UNHEALTHY,
    USER,
    USER_B,
    VIEWER,
    Harness,
    build,
)

H, D, X = HealthStatus.HEALTHY, HealthStatus.DEGRADED, HealthStatus.DOWN
BAD = (X, UNHEALTHY)
SLOW = (D, DEGRADED)
GOOD = (H, OK)


# ------------------------------------------------------------ 1. thresholds and damping


def test_status_moves_healthy_degraded_down_and_back_per_thresholds(h: Harness) -> None:
    cid = h.sim()
    assert h.check(cid).status is H  # the first result is taken as it is
    h.adapter.push(cid, BAD)
    one = h.check(cid)
    assert (one.status, one.observed_status, one.consecutive_failures) == (H, X, 1)
    h.adapter.push(cid, BAD)
    assert h.check(cid).status is D  # degrade_after = 2
    h.adapter.push(cid, BAD)
    assert h.check(cid).status is X  # down_after = 3
    h.adapter.push(cid, GOOD)
    assert h.check(cid).status is X  # recover_after = 2
    assert h.check(cid).status is H
    assert [(e.previous, e.current) for e in h.events.events] == [
        (HealthStatus.UNKNOWN, H),
        (H, D),
        (D, X),
        (X, H),
    ]


def test_one_failed_probe_never_flips_a_healthy_status(h: Harness) -> None:
    cid = h.sim()
    h.check(cid)
    for _ in range(4):
        h.adapter.push(cid, BAD, GOOD)
        assert h.check(cid, 2).status is H
    assert len(h.events.events) == 1  # only the first observation


def test_degraded_results_degrade_and_recover_and_down_goes_through_degraded(h: Harness) -> None:
    cid = h.sim()
    h.check(cid)
    h.adapter.push(cid, SLOW, SLOW)
    assert h.check(cid, 2).status is D
    h.adapter.push(cid, GOOD)
    assert h.check(cid).status is D
    assert h.check(cid).status is H
    h.adapter.push(cid, BAD, BAD, BAD, SLOW, SLOW)
    assert h.check(cid, 3).status is X
    assert h.check(cid, 2).status is D  # not-down twice: improves one step


def test_policy_thresholds_are_validated() -> None:
    with pytest.raises(ValueError):
        HealthPolicy(degrade_after=3, down_after=2)
    with pytest.raises(ValueError):
        HealthPolicy(api_versions={"vcenter": "9.0-7.0"})


# --------------------------------------------- 2. status, history, retention, schedule


def test_record_carries_status_reason_latency_and_schedule(h: Harness) -> None:
    cid = h.sim()
    first = h.clock.now()
    health = h.check(cid)
    assert health.latency_ms == 7 and health.reason == "ok"
    assert health.last_checked_at == first
    assert health.next_check_at == first + timedelta(seconds=60)
    h.adapter.push(cid, BAD)
    bad = h.check(cid)
    assert bad.next_check_at is not None and bad.last_checked_at is not None
    assert bad.next_check_at - bad.last_checked_at == timedelta(seconds=15)  # retry interval
    summary = h.health.get(ADMIN, cid)
    assert summary.health.integration_id == cid and summary.may_manage is True
    rows = h.health.history(ADMIN, cid)
    assert [r.seq for r in rows] == [2, 1]  # newest first
    assert rows[0].observed_status is X and rows[0].status is H and rows[0].reason == "unhealthy"


def test_history_is_trimmed_to_retention_and_to_the_sample_cap(tmp_path: Path) -> None:
    for kind in ("memory", "sqlite"):
        h = build(
            tmp_path,
            kind,
            HealthPolicy(probe_timeout_seconds=0.2, retention_seconds=100, max_samples=5),
        )
        cid = h.sim(name=f"sim-{kind}")
        h.check(cid, 8)  # 8 samples, 1 s apart: the cap keeps 5
        assert [r.seq for r in h.health.history(ADMIN, cid, limit=50)] == [8, 7, 6, 5, 4]
        h.clock.advance(200)  # all older than the retention at the next check
        h.check(cid)
        assert [r.seq for r in h.health.history(ADMIN, cid, limit=50)] == [9]
        h.adapter.hang.set()
        h.store.close()
        (tmp_path / "health.db").unlink(missing_ok=True)


def test_sqlite_state_survives_reopening(tmp_path: Path) -> None:
    h = build(tmp_path, "sqlite")
    cid = h.sim()
    h.check(cid, 2)
    h.health.set_maintenance(ADMIN, cid, enabled=True, reason="patching")
    h.store.close()
    again = h.reopen()
    state = again.find(cid)
    assert state is not None and state.maintenance and state.checks_total == 2
    assert len(again.samples(cid, 10)) == 2
    again.close()


# ----------------------------------------------- 3. time-out and isolation of failures


def test_a_hanging_probe_is_cut_off_and_recorded_down_with_reason_timeout(h: Harness) -> None:
    cid = h.sim()
    h.adapter.push(cid, "hang")
    health = h.check(cid)
    assert health.observed_status is X and health.observed_reason == "timeout"
    assert health.status is X  # the very first observation is taken as it is
    h.adapter.hang.set()


def test_an_exception_in_one_probe_stops_neither_scheduler_nor_other_probes(h: Harness) -> None:
    a, b = h.sim(name="a"), h.sim(name="b")
    h.adapter.push(a, "raise")
    report = h.scheduler.tick()
    assert set(report.checked) == {a, b} and report.errors == ()
    bad, good = h.health.get(ADMIN, a).health, h.health.get(ADMIN, b).health
    assert (bad.observed_status, bad.observed_reason) == (X, "probe_error")
    assert good.status is H
    assert MARKER not in json.dumps(bad.model_dump(mode="json"))


def test_scheduler_isolates_unexpected_errors_and_only_runs_what_is_due(h: Harness) -> None:
    a, b = h.sim(name="a"), h.sim(name="b")
    real = h.health.run_check

    def flaky(subject, **kw):  # type: ignore[no-untyped-def]
        if subject.id == a:
            raise RuntimeError("store down")
        return real(subject, **kw)

    h.health.run_check = flaky  # type: ignore[method-assign]
    report = h.scheduler.tick()
    assert report.errors == (a,) and report.checked == (b,)
    h.health.run_check = real  # type: ignore[method-assign]
    assert h.scheduler.tick().checked == (a,)  # b is not due yet
    h.clock.advance(61)
    assert set(h.scheduler.tick().checked) == {a, b}


def test_signal_source_that_raises_or_hangs_degrades_with_its_own_reason(h: Harness) -> None:
    cid = h.sim()

    class Boom:
        def signals(self, target):  # type: ignore[no-untyped-def]
            raise RuntimeError(MARKER)

    h.health.signals = Boom()
    health = h.check(cid)
    assert (health.observed_status, health.observed_reason) == (D, "check_error")

    import threading

    release = threading.Event()

    class Slow:
        def signals(self, target):  # type: ignore[no-untyped-def]
            release.wait(30)
            return Signals()

    h.health.signals = Slow()
    health = h.check(cid)
    assert health.observed_reason == "check_timeout"
    release.set()


def test_deleted_connections_are_pruned_and_serve_loops_until_stopped(h: Harness) -> None:
    cid = h.sim()
    h.scheduler.tick()
    assert h.store.find(cid) is not None
    h.connections.delete(ADMIN, cid)
    assert h.scheduler.tick().pruned == (cid,)
    assert h.store.find(cid) is None
    ticks: list[int] = []
    h.scheduler.serve(
        stopped=lambda: len(ticks) >= 3, sleep=lambda s: ticks.append(1), period_seconds=1
    )
    assert len(ticks) == 3


def test_platform_parts_are_integrations_visible_to_platform_admins_only(tmp_path: Path) -> None:
    state = {"db": True}

    def database() -> int | None:
        if not state["db"]:
            raise RuntimeError(MARKER)
        return 4

    h = build(tmp_path, "memory", platform_checks={"database": database})
    pid = platform_id("database")
    h.scheduler.tick()
    row = h.health.get(ROOT, pid)
    assert row.health.status is H and row.health.latency_ms == 4 and row.subject.name == "database"
    assert pid in [s.subject.id for s in h.health.list_for(ROOT)]
    for who in (ADMIN, USER, ADMIN_B):
        assert pid not in [s.subject.id for s in h.health.list_for(who)]
        with pytest.raises(NotFoundError):
            h.health.get(who, pid)
    state["db"] = False
    h.check(pid, 3)
    down = h.health.get(ROOT, pid).health
    assert (down.status, down.reason) == (X, "unhealthy")
    assert MARKER not in down.to_json()
    with pytest.raises(ValueError):
        build(tmp_path, "memory", platform_checks={"mainframe": database})


# -------------------------------------------------- 4. checks beyond reachability


def _with_policy(tmp_path: Path) -> Harness:
    policy = HealthPolicy(probe_timeout_seconds=0.2, api_versions={"simulated": "7.0-8.9"})
    return build(tmp_path, "memory", policy)


def test_certificate_expiring_soon_is_degraded_with_its_own_reason(tmp_path: Path) -> None:
    h = _with_policy(tmp_path)
    cid = h.sim()
    h.signals.values[cid] = Signals(certificate_expires_at=h.clock.now() + timedelta(days=9))
    health = h.check(cid)
    assert (health.observed_status, health.observed_reason) == (D, "certificate_expiring")
    assert (
        health.detail["certificate_days_left"] == 8 or health.detail["certificate_days_left"] == 9
    )
    assert health.detail["failing_checks"] == "certificate"
    h.signals.values[cid] = Signals(certificate_expires_at=h.clock.now() + timedelta(days=90))
    assert h.check(cid).observed_status is H
    h.signals.values[cid] = Signals(certificate_expires_at=h.clock.now() - timedelta(days=1))
    assert h.check(cid).observed_reason == "certificate_expired"


def test_api_version_out_of_range_is_degraded_with_its_own_reason(tmp_path: Path) -> None:
    h = _with_policy(tmp_path)
    cid = h.sim()
    for version, reason in (
        ("6.7", "api_version_out_of_range"),
        ("9.0", "api_version_out_of_range"),
    ):
        h.signals.values[cid] = Signals(api_version=version)
        health = h.check(cid)
        assert (health.observed_status, health.observed_reason) == (D, reason)
        assert health.detail["api_version"] == version
    for fine in ("7.0", "8.0.3", "8.9"):
        h.signals.values[cid] = Signals(api_version=fine)
        assert h.check(cid).observed_status is H
    h.signals.values[cid] = Signals(api_version="not-a-version")
    assert h.check(cid).observed_reason == "api_version_unreadable"


def test_credential_licence_capacity_signals_and_worst_check_wins(tmp_path: Path) -> None:
    h = _with_policy(tmp_path)
    cid = h.sim()
    h.signals.values[cid] = Signals(licence_remaining=0)
    assert h.check(cid).observed_reason == "licence_low"
    h.signals.values[cid] = Signals(capacity_free_percent=3)
    assert h.check(cid).observed_reason == "capacity_low"
    h.signals.values[cid] = Signals(
        credential_valid=False, capacity_free_percent=3, api_version="1.0"
    )
    both = h.check(cid)
    assert (both.observed_status, both.observed_reason) == (X, "credential_invalid")
    assert both.detail["failing_checks"] == "api_version,auth,capacity"
    assert both.reason in HEALTH_REASONS


def test_a_down_probe_skips_the_signal_checks(tmp_path: Path) -> None:
    h = _with_policy(tmp_path)
    cid = h.sim()
    h.adapter.push(cid, BAD)
    h.signals.values[cid] = Signals(licence_remaining=0)
    assert h.check(cid).observed_reason == "unhealthy"


# --------------------------------------------------------------- 5. pre-flight gate


def test_preflight_refuses_down_and_maintenance_and_warns_when_degraded(h: Harness) -> None:
    cid = h.sim()
    ok = h.health.preflight(TENANT, cid)  # never checked: checked first
    assert (ok.decision, ok.status) == (PreflightDecision.ALLOW, H)
    assert h.store.find(cid) is not None

    h.adapter.push(cid, SLOW, SLOW)
    h.check(cid, 2)
    warn = h.health.preflight(TENANT, cid)
    assert warn.decision is PreflightDecision.WARN and warn.warnings == ("degraded",)
    assert h.health.require_launch(TENANT, cid).decision is PreflightDecision.WARN

    h.adapter.push(cid, BAD, BAD, BAD)
    h.check(cid, 3)
    with pytest.raises(IntegrationUnavailableError) as down:
        h.health.require_launch(TENANT, cid)
    assert down.value.code == "integration_unavailable"
    assert down.value.details["status"] == "down" and down.value.details["reason"] == "unhealthy"

    h.check(cid, 2)  # recovered
    assert h.health.preflight(TENANT, cid).decision is PreflightDecision.ALLOW
    h.health.set_maintenance(ADMIN, cid, enabled=True, reason="vendor patch window")
    with pytest.raises(IntegrationUnavailableError) as maint:
        h.health.require_launch(TENANT, cid)
    assert maint.value.details["status"] == "maintenance" and maint.value.details["reason"] == (
        "maintenance"
    )
    h.health.set_maintenance(ADMIN, cid, enabled=False)
    assert h.health.preflight(TENANT, cid).decision is PreflightDecision.ALLOW


def test_preflight_warns_about_a_fresh_failure_and_rechecks_when_stale(h: Harness) -> None:
    cid = h.sim()
    h.check(cid)
    h.adapter.push(cid, BAD)
    h.check(cid)
    warn = h.health.preflight(TENANT, cid)
    assert warn.decision is PreflightDecision.WARN and warn.warnings == ("unhealthy",)
    before = len(h.adapter.calls)
    h.health.preflight(TENANT, cid)
    assert len(h.adapter.calls) == before  # fresh enough: no new probe
    h.clock.advance(301)
    h.health.preflight(TENANT, cid)
    assert len(h.adapter.calls) == before + 1


def test_preflight_is_the_same_404_for_foreign_and_missing_integrations(h: Harness) -> None:
    cid = h.sim()
    for tenant, target in ((OTHER, cid), (TENANT, "con_missing"), (TENANT, "garbage")):
        with pytest.raises(NotFoundError) as err:
            h.health.preflight(tenant, target)
        assert err.value.code == "integration_not_found"


# --------------------------------------------------- 6. events and audit


def test_a_status_change_emits_exactly_one_event_and_repeats_none(h: Harness) -> None:
    cid = h.sim()
    h.check(cid, 3)
    assert len(h.events.events) == 1
    h.adapter.push(cid, BAD, BAD)
    h.check(cid, 2)  # healthy -> degraded
    h.adapter.push(cid, BAD, BAD, BAD, BAD)
    h.check(cid, 4)  # degraded -> down, then more of the same
    changes = [(e.previous, e.current, e.sequence) for e in h.events.events]
    assert changes == [(HealthStatus.UNKNOWN, H, 1), (H, D, 2), (D, X, 3)]
    last = h.events.events[-1]
    assert last.integration_id == cid and last.tenant == TENANT and last.reason == "unhealthy"
    audited = [e for e in h.audit.events if e.action == "integration.status_change"]
    assert len(audited) == 3


def test_maintenance_and_check_now_are_audited_and_need_manage_rights(h: Harness) -> None:
    cid = h.sim()
    h.health.check_now(ADMIN, cid)
    h.health.set_maintenance(ADMIN, cid, enabled=True, reason="patching")
    actions = [(e.action, e.actor, e.outcome.value) for e in h.audit.events]
    assert ("integration.check", ADMIN.id, "success") in actions
    assert ("integration.maintenance", ADMIN.id, "success") in actions
    maintenance = next(e for e in h.audit.events if e.action == "integration.maintenance")
    assert maintenance.details["enabled"] is True and maintenance.subject_id == cid
    state = h.health.get(ADMIN, cid).health
    assert state.maintenance and state.maintenance_by == ADMIN.id
    # the view-only trainer cannot check or set maintenance; the denial is audited
    for call in (
        lambda: h.health.check_now(USER, cid),
        lambda: h.health.set_maintenance(USER, cid, enabled=False),
    ):
        with pytest.raises(IntegrationPermissionError):
            call()
    assert any(e.outcome.value == "denied" and e.actor == USER.id for e in h.audit.events)
    assert h.health.get(USER, cid).may_manage is False
    # maintenance is not a status change: no extra event
    assert len(h.events.events) == 1


def test_a_tenant_administrator_cannot_manage_platform_integrations(h: Harness) -> None:
    pid = h.sim(ROOT, name="shared", scope=_platform(), shared_with=[TENANT])
    assert h.health.get(ADMIN, pid).may_manage is False
    with pytest.raises(IntegrationPermissionError):
        h.health.set_maintenance(ADMIN, pid, enabled=True)
    h.health.set_maintenance(ROOT, pid, enabled=True, reason="x")
    assert h.health.get(ADMIN, pid).health.maintenance is True  # visible, not manageable
    assert h.health.get(ADMIN, pid).health.maintenance_by == ROOT.id  # service keeps it ...


def _platform():  # type: ignore[no-untyped-def]
    from cyberrange.connections import ConnectionScope

    return ConnectionScope.PLATFORM


# -------------------------------------- 7. no secret in details, visibility by permission


def test_no_output_carries_a_secret_or_an_endpoint(tmp_path: Path) -> None:
    h = build(tmp_path, "sqlite")
    cid = h.connections.create(
        ADMIN,
        name="vc1",
        connection_type="vcenter",
        endpoint="vc1.lab.example:443",
        settings={"username": "svc-cyberrange"},
        credential="secret://tenants/acme/vc1",
    ).id
    h.adapter.push(cid, "raise", BAD, BAD, "hang")
    h.signals.values[cid] = Signals(licence_remaining=0)
    for _ in range(4):
        h.check(cid)
    h.health.set_maintenance(ADMIN, cid, enabled=True, reason="patching")
    h.health.check_now(ADMIN, cid)
    h.adapter.hang.set()
    outputs = [
        h.health.get(ADMIN, cid).health.to_json(),
        json.dumps([s.model_dump(mode="json") for s in h.health.history(ADMIN, cid)]),
        json.dumps([e.model_dump(mode="json") for e in h.events.events]),
        json.dumps([e.model_dump(mode="json") for e in h.audit.events]),
    ]
    raw = (tmp_path / "health.db").read_bytes().decode("latin-1")
    for text in (*outputs, raw):
        assert MARKER not in text
        assert "vc1.lab.example" not in text and "secret://" not in text
    h.store.close()


def test_visibility_follows_permissions_and_tenant_scope(h: Harness) -> None:
    mine = h.sim(name="mine")
    theirs = h.sim(ADMIN_B, name="theirs")
    assert [s.subject.id for s in h.health.list_for(ADMIN)] == [mine]
    assert [s.subject.id for s in h.health.list_for(USER)] == [mine]  # view right: trainer
    assert h.health.list_for(VIEWER) == ()  # no right: nothing, no error
    with pytest.raises(IntegrationPermissionError):
        h.health.get(VIEWER, mine)
    for call in (
        lambda: h.health.get(ADMIN, theirs),
        lambda: h.health.get(ADMIN, "con_nonexistent"),
        lambda: h.health.history(ADMIN, theirs),
        lambda: h.health.check_now(ADMIN, theirs),
        lambda: h.health.set_maintenance(ADMIN, theirs, enabled=True),
    ):
        with pytest.raises(NotFoundError) as err:
            call()
        assert err.value.code == "integration_not_found"
    shared = h.sim(ROOT, name="shared", scope=_platform(), shared_with=[OTHER])
    assert shared in [s.subject.id for s in h.health.list_for(USER_B)]
    assert shared not in [s.subject.id for s in h.health.list_for(ADMIN)]
    assert shared in [s.subject.id for s in h.health.list_for(ROOT)]
