"""T35 items 1-3 for the run controller: the mid-run ``ping``, the read-back check, and the
audited recovery of what the store refused (plan §8, §10.4; invariant 5)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    AuditOutcome,
    EvidenceValidity,
    RunPhase,
    RunState,
)
from cyberrange.evidence import (
    EvidencePackage,
    InMemoryArtifactStore,
    verify_package_dir,
)
from cyberrange.runs import Behaviour, EndCondition, MonitorKind
from cyberrange.runs.errors import RunNotFoundError, RunStateError

from .conftest import TENANT, World
from .test_t34_store_failure import FlakyArtifactStore, after, install

CASE = "tcs_ipsBaselineHttp"


class SilentWriteStore(InMemoryArtifactStore):
    """A store whose writes are silently dropped once ``broken()`` - no error, nothing kept -
    while everything already stored still reads and verifies. Only a write probe sees it."""

    broken = staticmethod(lambda: False)

    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        if not type(self).broken():
            super()._write_blob(tenant, content_hash, content)

    def _save_meta(self, record: Any) -> None:
        if not type(self).broken():
            super()._save_meta(record)


def _silent_world(world: World, broken: Any) -> SilentWriteStore:
    store = SilentWriteStore(clock=world.clock, ids=world.ids, audit=world.audit)
    store.broken = broken  # type: ignore[assignment,method-assign]
    world.controller._artifacts = store  # test-only seam (tests/runs build the controller)
    return store


def test_a_store_whose_reads_succeed_but_writes_silently_fail_stops_the_run_at_the_next_sample(
    world: World,
) -> None:
    moment = world.clock.now() + timedelta(seconds=120)
    store = SilentWriteStore(clock=world.clock, ids=world.ids, audit=world.audit)
    store.__class__.broken = staticmethod(lambda: world.clock.now() >= moment)
    try:
        world.controller._artifacts = store  # test-only seam
        verified: list[str] = []
        real_verify = store.verify

        def verify(tenant: str, artifact_id: str) -> None:
            real_verify(tenant, artifact_id)  # reads keep succeeding throughout
            verified.append(artifact_id)

        store.verify = verify  # type: ignore[method-assign]
        record = world.run(CASE)
    finally:
        store.__class__.broken = staticmethod(lambda: False)

    (event,) = record.monitor_events
    assert event.kind is MonitorKind.EVIDENCE_STORE
    assert event.behaviour is Behaviour.STOP_INVALIDATE
    assert event.phase is RunPhase.STIMULUS
    assert event.subjects == ("store_ping",), "only the write probe saw the failure"
    # at the very next sample after the failure began, not at the end of the phase
    start = DEFAULT_EPOCH + timedelta(seconds=120)
    assert start <= event.at < start + timedelta(seconds=30)
    assert verified, "the read-back kept succeeding, so it could not have caught this"
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.INVALID
    assert record.result is not None
    assert record.result.validity is EvidenceValidity.INVALID
    assert "evidence_store_failed" in record.result.flags
    assert record.result.package_verified


def test_the_ping_never_writes_into_run_evidence(world: World) -> None:
    pings: list[int] = []
    real_ping = world.artifacts.ping

    def ping() -> None:
        pings.append(len(world.artifacts.list(TENANT)))
        real_ping()
        assert len(world.artifacts.list(TENANT)) == pings[-1]

    world.artifacts.ping = ping  # type: ignore[method-assign]
    record = world.run(CASE)
    assert len(pings) > 5  # sampled throughout the run
    assert record.monitor_events == ()
    assert record.result.validity is EvidenceValidity.VALID
    names = {a.name for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert not any("ping" in n for n in names)
    package = Path(record.result.package_dir) / "artifacts"
    assert not any("ping" in p.name for p in package.iterdir())


def test_a_ping_failure_ranks_with_the_store_check_after_path_and_health(world: World) -> None:
    """The ping takes the position the T34 store check held: a coincident path violation is
    still the decisive event."""
    moment = world.clock.now() + timedelta(seconds=120)
    store = SilentWriteStore(clock=world.clock, ids=world.ids, audit=world.audit)
    store.__class__.broken = staticmethod(lambda: world.clock.now() >= moment)
    try:
        world.controller._artifacts = store
        world.probe.path_violation("gen", "203.0.113.9", moment)
        record = world.run(CASE)
    finally:
        store.__class__.broken = staticmethod(lambda: False)
    first, *rest = record.monitor_events
    assert first.kind is MonitorKind.TRAFFIC_PATH
    assert [e.kind for e in rest] == [MonitorKind.EVIDENCE_STORE]


def test_the_read_back_catches_a_stored_artifact_that_no_longer_hashes_true(
    world: World,
) -> None:
    """The ping cannot see corruption of what is already stored; the read-back can. Here the
    first (and, at sample time, only) stored artifact is the one corrupted."""

    def corrupt(run_id: str, phase: Any, elapsed: int) -> None:
        if phase is RunPhase.STIMULUS and elapsed >= 20:
            first = world.artifacts.list(TENANT, run_id=run_id)[0]  # first stored only
            world.artifacts._blobs[TENANT][first.content_hash] = b"tampered"

    world.on_tick(corrupt)
    record = world.run(CASE)
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.EVIDENCE_STORE and event.phase is RunPhase.STIMULUS
    assert event.subjects == ("store_check",)
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.INVALID


# --------------------------------------------------------------------------- recovery


def _failed_run(world: World) -> tuple[Any, FlakyArtifactStore, dict[str, bool]]:
    state = {"broken": False}
    moment = after(world, 120)
    flaky = install(world, lambda: state["broken"] or moment())
    record = world.run(CASE)
    assert flaky.refused
    return record, flaky, state


def _heal(world: World, flaky: FlakyArtifactStore) -> None:
    flaky.broken = lambda: False  # the store is back


def test_the_package_marks_exactly_the_entries_the_store_refused(world: World) -> None:
    record, flaky, _ = _failed_run(world)
    package = EvidencePackage.from_json(
        (Path(record.result.package_dir) / "package.json").read_text("utf-8")
    )
    refused = set(package.manifest.refused_by_store)
    assert refused and refused <= {e.name for e in package.manifest.entries}
    assert refused == set(flaky.refused) & {e.name for e in package.manifest.entries}
    held = {a.name for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert not (refused & held), "a refused entry is by definition not in the store"
    assert "health_check.json" in held and "health_check.json" not in refused


def test_a_healthy_run_marks_nothing(world: World) -> None:
    record = world.run(CASE)
    raw = json.loads((Path(record.result.package_dir) / "package.json").read_text("utf-8"))
    assert "refused_by_store" not in raw["manifest"]


@pytest.mark.parametrize("bad", ["art_00", "art_05", "art_11"])
def test_the_read_back_eventually_checks_every_stored_artifact_not_just_one(
    world: World, bad: str
) -> None:
    """T36 bounded it (new artifacts plus a rotating window of older ones), so the guarantee
    is "eventually": whichever stored artifact is the corrupt one (first, middle or last),
    repeated samples find it. Pinned on the loop directly, since a real run samples few."""
    from types import SimpleNamespace

    record = world.run(CASE)
    verified: list[str] = []

    class Store:
        def ping(self) -> None:
            return None

        def verify(self, tenant: str, artifact_id: str) -> None:
            verified.append(artifact_id)
            if artifact_id == bad:
                raise OSError("corrupt")

    noted: list[str] = []
    controller = world.controller
    controller._artifacts = Store()  # type: ignore[assignment]
    controller._note_store_failure = lambda run_id, work, name, exc: (  # type: ignore[method-assign]
        noted.append(name),
        work.store_failures.setdefault(name, "x"),
    )
    work = SimpleNamespace(
        store_failures={},
        artifact_ids=[f"art_{i:02d}" for i in range(12)],
        readback_seen=0,
        readback_cursor=0,
    )
    samples = 0
    while not work.store_failures:
        samples += 1
        assert samples <= 12, "the corrupt artifact was never found"
        controller._check_store(record.id, work)
    assert noted == ["store_check"] and bad in verified


def test_recovery_restores_the_store_but_not_the_validity(world: World) -> None:
    record, flaky, _ = _failed_run(world)
    package_dir = Path(record.result.package_dir)
    package_json = (package_dir / "package.json").read_bytes()
    refused = EvidencePackage.from_json(package_json).manifest.refused_by_store
    _heal(world, flaky)

    result = world.controller.recover_evidence(record.id, tenant=TENANT, actor="operator-1")

    assert set(result.recovered) == set(refused) and result.already_present == ()
    held = {a.name: a for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert set(refused) <= set(held)
    for artifact in held.values():
        world.artifacts.verify(TENANT, artifact.id)
    # the package and the run's result are untouched, and the run stays INVALID
    assert (package_dir / "package.json").read_bytes() == package_json
    assert verify_package_dir(package_dir).ok
    after_record = world.controller.get(record.id)
    assert after_record.result == record.result
    assert after_record.result.validity is EvidenceValidity.INVALID
    assert after_record.end_condition is EndCondition.INVALID
    assert world.package_json(after_record, "scorecard.json")["overall_validity"] == "invalid"
    # audited under the run's correlation ID, by the named actor
    events = [
        r.event
        for r in world.audit.query(subject_id=record.id)
        if r.event.action == "evidence.package.recover"
    ]
    (event,) = events
    assert event.actor == "operator-1" and event.outcome is AuditOutcome.SUCCESS
    assert event.correlation_id == record.correlation_id and event.subject_id == record.id
    # repeating it changes nothing
    again = world.controller.recover_evidence(record.id, tenant=TENANT, actor="operator-1")
    assert again.recovered == () and set(again.already_present) == set(refused)
    assert len(world.artifacts.list(TENANT, run_id=record.id)) == len(held)


def test_recovery_while_the_store_is_still_down_fails_and_is_audited(world: World) -> None:
    record, _flaky, state = _failed_run(world)
    state["broken"] = True
    with pytest.raises(OSError):
        world.controller.recover_evidence(record.id, tenant=TENANT, actor="operator-1")
    (event,) = [
        r.event
        for r in world.audit.query(subject_id=record.id)
        if r.event.action == "evidence.package.recover"
    ]
    assert event.outcome is AuditOutcome.FAILURE
    assert verify_package_dir(record.result.package_dir).ok  # nothing lost; try again later


def test_recovery_refuses_a_tampered_package(world: World) -> None:
    record, flaky, _ = _failed_run(world)
    package = EvidencePackage.from_json(
        (Path(record.result.package_dir) / "package.json").read_text("utf-8")
    )
    victim = package.manifest.refused_by_store[0]
    (Path(record.result.package_dir) / "artifacts" / victim).write_bytes(b"{}")
    _heal(world, flaky)
    before = world.artifacts.list(TENANT)
    with pytest.raises(Exception) as raised:
        world.controller.recover_evidence(record.id, tenant=TENANT, actor="operator-1")
    assert getattr(raised.value, "code", "") == "package_verification_failed"
    assert world.artifacts.list(TENANT) == before


def test_recovery_refuses_a_forged_but_self_consistent_package(world: World) -> None:
    """Reviewer's attack: change a refused artifact's bytes and entry hash, recompute the
    digest. The package verifies on its own but is not the package the run recorded."""
    import hashlib

    from cyberrange.evidence.package import PackageManifest, manifest_digest

    record, flaky, _ = _failed_run(world)
    root = Path(record.result.package_dir)
    package = EvidencePackage.from_json((root / "package.json").read_text("utf-8"))
    victim = package.manifest.refused_by_store[0]
    forged_bytes = b'{"forged": true}'
    (root / "artifacts" / victim).write_bytes(forged_bytes)
    doc = json.loads((root / "package.json").read_text("utf-8"))
    entry = next(e for e in doc["manifest"]["entries"] if e["name"] == victim)
    entry["content_hash"] = "sha256:" + hashlib.sha256(forged_bytes).hexdigest()
    entry["size_bytes"] = len(forged_bytes)
    manifest = PackageManifest.parse(doc["manifest"])
    forged = EvidencePackage(manifest=manifest, digest=manifest_digest(manifest))
    (root / "package.json").write_text(forged.to_json(), "utf-8")
    assert verify_package_dir(root).ok and forged.digest != record.result.package_digest
    _heal(world, flaky)
    before = world.artifacts.list(TENANT)

    with pytest.raises(Exception) as raised:
        world.controller.recover_evidence(record.id, tenant=TENANT, actor="operator-1")
    assert getattr(raised.value, "code", "") == "recovery_package_mismatch"
    assert world.artifacts.list(TENANT) == before
    events = [
        r.event
        for r in world.audit.query(subject_id=record.id)
        if r.event.action == "evidence.package.recover"
    ]
    (event,) = events
    assert event.outcome is AuditOutcome.FAILURE and event.details["result"] == "package_mismatch"


def test_recovery_is_scoped_to_the_runs_tenant_and_to_closed_runs(world: World) -> None:
    record, flaky, _ = _failed_run(world)
    _heal(world, flaky)
    with pytest.raises(RunNotFoundError):
        world.controller.recover_evidence(record.id, tenant="tenant-b", actor="operator-1")
    draft = world.controller.request_run(world.request(world.plan(CASE), "key-draft"))
    with pytest.raises(RunStateError):
        world.controller.recover_evidence(draft.id, tenant=TENANT, actor="operator-1")
