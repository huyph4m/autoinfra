"""Review round 1: path violation in the dry health check, executed content bound to the
signed manifest, and the nits."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import EvidenceValidity, RunPhase, RunState
from cyberrange.runs import (
    Behaviour,
    EndCondition,
    ManifestIntegrityError,
    MonitorKind,
    SqliteRunStore,
)

from .conftest import OPERATOR, World, build_world

CASE = "tcs_runIpsBaseline"


def at(world: World, seconds: int):
    return world.clock.now() + timedelta(seconds=seconds)


# --- finding 2 ---------------------------------------------------------------------------


def test_path_violation_in_the_dry_health_check_gets_the_full_behaviour(world: World) -> None:
    world.probe.path_violation("gen", "203.0.113.9", at(world, 5))
    record = world.run(CASE)
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.TRAFFIC_PATH
    assert event.behaviour is Behaviour.STOP_REVOKE_ISOLATE
    assert event.phase is RunPhase.HEALTH_CHECK
    assert record.end_condition is EndCondition.STOPPED
    assert record.stop is not None and record.stop.source == "monitor"
    assert [t.to_state for t in record.history][-3:] == ["stopped", "cleaning", "closed"]
    assert record.identity_revoked and world.identities.is_revoked(record.identity)
    assert record.isolated_nodes == ("gen",)
    assert [r.nodes for r in world.isolator.receipts] == [("gen",)]
    assert world.receipts(record, "stimulus.run.start") == []  # nothing was ever started
    names = {a.name for a in world.artifacts.list("tenant-a", run_id=record.id)}
    assert {"health_check.json", "stop.json", "scorecard.json"} <= names
    assert record.result.package_verified
    assert record.result.validity is not EvidenceValidity.VALID
    actions = [r.event.action for r in world.audit.query(subject_id=record.id)]
    assert actions.index("run.identity.revoke") < actions.index("run.cleanup")


# --- finding 3 ---------------------------------------------------------------------------


def _tamper_request(world: World, run_id: str, mutate) -> None:
    record = world.controller.get(run_id)
    world.store.update(record.evolve(request=mutate(record.request)))


def test_a_plan_changed_after_approval_cannot_start(world: World) -> None:
    approved = world.approved_run(CASE)

    def raise_rate(request):
        binding = request.plan.bindings[0]
        bumped = binding.evolve(rate_ceiling_pps=binding.rate_ceiling_pps + 1)
        return request.evolve(plan=request.plan.evolve(bindings=(bumped,)))

    _tamper_request(world, approved.id, raise_rate)
    with pytest.raises(ManifestIntegrityError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "plan_changed_after_approval"
    after = world.controller.get(approved.id)
    assert after.state is RunState.APPROVED and after.engines == ()
    assert world.receipts(after) == []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.evolve(expect_detect={"req_baseline_http": True}),
        lambda r: r.evolve(seed=r.seed + 1),
        lambda r: r.evolve(thresholds=r.thresholds.evolve(max_clock_drift_seconds=50.0)),
        lambda r: r.evolve(snapshot_receipts={"ep": "rct_000099"}),
        lambda r: r.evolve(range_id="rng_000042"),
    ],
    ids=["expect_detect", "seed", "thresholds", "snapshot_receipts", "range_id"],
)
def test_any_executed_request_parameter_changed_after_approval_is_refused(
    world: World, mutate
) -> None:
    approved = world.approved_run(CASE)
    _tamper_request(world, approved.id, mutate)
    with pytest.raises(ManifestIntegrityError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "plan_changed_after_approval"
    assert world.receipts(world.controller.get(approved.id)) == []


def test_an_untampered_request_still_starts(world: World) -> None:
    assert world.run(CASE).state is RunState.CLOSED


# --- nit: every monitor that fires is recorded ----


def test_telemetry_loss_and_drift_in_one_sample_are_both_recorded(world: World) -> None:
    world.probe.outage("ips_alert", at(world, 100), at(world, 130))
    world.probe.drift("flow", 6.0, at(world, 100), at(world, 130))
    record = world.run(CASE)
    kinds = {e.kind for e in record.monitor_events}
    assert kinds == {MonitorKind.TELEMETRY_LOSS, MonitorKind.CLOCK_DRIFT}
    assert all(e.resolved for e in record.monitor_events)


def test_a_path_violation_does_not_hide_a_coincident_telemetry_loss(world: World) -> None:
    world.probe.path_violation("gen", "203.0.113.9", at(world, 100))
    world.probe.outage("ips_alert", at(world, 100))
    record = world.run(CASE)
    # priority order: the trigger that decided the outcome is first
    assert [e.kind for e in record.monitor_events] == [
        MonitorKind.TRAFFIC_PATH,
        MonitorKind.TELEMETRY_LOSS,
    ]
    assert record.end_condition is EndCondition.STOPPED


# --- nit: the operator's reason ----


def test_the_operator_stop_reason_is_in_stop_info_and_the_evidence(world: World) -> None:
    done: list = []

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 30 and not done:
            done.append(
                world.controller.emergency_stop(
                    run_id, principal=OPERATOR, reason="customer asked to abort"
                )
            )

    world.on_tick(hook)
    record = world.run(CASE)
    assert record.stop.reason == "customer asked to abort"
    stop = world.package_json(record, "stop.json")
    assert stop["reason"] == "customer asked to abort"
    assert stop["source"] == "operator" and stop["requested_by"] == OPERATOR.id
    assert stop["halted_engines"] == ["req_baseline_http"]


# --- nit: sqlite cross-connection duplicate-request race ----


class BlindFirstLookup(SqliteRunStore):
    """Loses the race: the first ``find_by_key`` does not see the other connection's run."""

    blind = True

    def find_by_key(self, tenant, key):
        if self.blind:
            self.blind = False
            return None
        return super().find_by_key(tenant, key)


def test_a_cross_connection_duplicate_request_returns_the_existing_run(tmp_path: Path) -> None:
    path = tmp_path / "shared.db"
    first = build_world(tmp_path / "a", store=SqliteRunStore(path))
    second = build_world(tmp_path / "b", store=BlindFirstLookup(path))
    plan = first.plan(CASE)
    request = first.request(plan, "race-1")
    winner = first.controller.request_run(request)
    again = second.controller.request_run(request)
    assert again == winner
    assert len(SqliteRunStore(path).list()) == 1


# --- nit: config drift in the qualification notes ----


def test_config_drift_is_recorded_in_the_qualification_reasons(world: World) -> None:
    world.probe.config_drift("sha256:" + "a" * 64, at(world, 120))
    record = world.run(CASE)
    qualification = world.package_json(record, "qualification.json")
    stimulus = next(p for p in qualification["phases"] if p["phase"] == "stimulus")
    assert stimulus["validity"] == "valid"  # flagged, not invalidated
    assert any("configuration drift flagged: topology" in r for r in stimulus["reasons"])


# --- round 2: topology, range and snapshot receipts bound to the manifest ----------------------


def _rehash(record, request):
    from cyberrange.domain import canonical_hash

    return record.evolve(request=request, request_hash=canonical_hash(request))


def _tamper_and_rehash(world: World, run_id: str, mutate) -> None:
    record = world.controller.get(run_id)
    world.store.update(_rehash(record, mutate(record.request)))


def test_a_substituted_topology_revision_with_a_recomputed_request_hash_is_refused(
    world: World,
) -> None:
    from . import _fixtures as fx

    other_topology = fx.range_topology().evolve(name="Another approved range")
    other = fx.approved(other_topology)
    assert other.content_hash != world.topology.content_hash
    approved = world.approved_run(CASE)
    _tamper_and_rehash(world, approved.id, lambda r: r.evolve(topology_revision=other))
    with pytest.raises(ManifestIntegrityError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "plan_changed_after_approval"
    assert world.provider.inventory(approved.reservation_id) == ()  # nothing was planted
    assert world.receipts(world.controller.get(approved.id)) == []


def test_range_and_snapshot_receipts_are_pinned_in_the_signed_manifest(world: World) -> None:
    record = world.controller.request_run(
        world.request(
            world.plan("tcs_runEdrPersistence"),
            "pin-1",
            range_id="rng_000001",
            snapshot_receipts={"ep": "rct_000007"},
        )
    )
    params = record.manifest.parameters
    assert params["range_id"] == "rng_000001"
    assert params["snapshot_receipts"] == ("ep=rct_000007",)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.evolve(range_id="rng_000042"),
        lambda r: r.evolve(snapshot_receipts={"ep": "rct_000099"}),
    ],
    ids=["range_id", "snapshot_receipts"],
)
def test_range_or_receipts_swapped_with_a_recomputed_request_hash_are_refused(
    world: World, mutate
) -> None:
    approved = world.approved_run(
        "tcs_runEdrPersistence",
        "pin-2",
        range_id="rng_000001",
        snapshot_receipts={"ep": "rct_000007"},
    )
    _tamper_and_rehash(world, approved.id, mutate)
    with pytest.raises(ManifestIntegrityError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "plan_changed_after_approval"
    assert world.receipts(world.controller.get(approved.id)) == []
