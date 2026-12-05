"""Criterion 5: reconciliation reports unaccounted peers and never removes a foreign one."""

from __future__ import annotations

from cyberrange.access_gateway import reconcile_peers

from .harness import RES_A, build, grant_request


def seeded():
    rig = build()
    for name, routes in (("alice", ("10.20.1.10/32",)), ("bob", ("10.20.2.0/24",))):
        assert rig.adapter.execute(rig.ctx(), grant_request(name, routes)).ok
    rig.gateway.plant_foreign_peer("FOREIGN-KEY-1", "10.250.0.9/32", label="by-hand")
    # a hand-made peer that merely *looks* like ours: not managed, so never ours
    rig.gateway.plant_foreign_peer(
        "FOREIGN-KEY-2", "10.250.0.10/32", label=f"cyberrange:lab-1:{RES_A}:mallory"
    )
    # created by this platform (managed) but its grant record is gone: an orphan
    rig.gateway.plant_foreign_peer(
        "ORPHAN-KEY-1",
        "10.250.0.11/32",
        label=f"cyberrange:lab-1:{RES_A}:ghost",
        managed=True,
    )
    # created by another installation of the platform (other site): not ours to remove
    rig.gateway.plant_foreign_peer(
        "OTHER-SITE-KEY", "10.250.0.12/32", label="cyberrange:lab-2:res_000009:x", managed=True
    )
    return rig


def test_reports_foreign_and_orphaned_peers_without_removing_anything() -> None:
    rig = seeded()
    before = rig.gateway.snapshot()
    report = rig.adapter.reconcile(rig.ctx())
    assert report.accounted == 2
    assert report.foreign == ("FOREIGN-KEY-1", "FOREIGN-KEY-2", "OTHER-SITE-KEY")
    assert report.orphaned == ("ORPHAN-KEY-1",) and report.removed == ()
    assert report.missing == () and not report.clean
    assert rig.gateway.snapshot() == before


def test_removing_orphans_touches_only_platform_peers_of_this_installation() -> None:
    rig = seeded()
    report = rig.adapter.reconcile(rig.ctx(), remove_orphans=True)
    assert report.removed == ("ORPHAN-KEY-1",) and report.orphaned == ()
    keys = {p.public_key for p in rig.gateway.snapshot()}
    assert keys == {
        "FAKE-PUBLIC-KEY-0001",
        "FAKE-PUBLIC-KEY-0002",
        "FOREIGN-KEY-1",
        "FOREIGN-KEY-2",
        "OTHER-SITE-KEY",
    }
    # foreign peers were never even asked to be removed
    assert rig.gateway.calls.count("remove_peer") == 1


def test_a_live_grant_whose_peer_vanished_is_reported_missing() -> None:
    rig = seeded()
    rig.gateway.remove_peer("FAKE-PUBLIC-KEY-0002")
    report = rig.adapter.reconcile(rig.ctx())
    assert report.missing == ("FAKE-PUBLIC-KEY-0002",) and report.accounted == 1


def test_a_stopped_grant_is_accounted_and_not_missing() -> None:
    rig = seeded()
    assert rig.adapter.stop(rig.ctx(), "stop").ok
    report = rig.adapter.reconcile(rig.ctx())
    assert report.missing == () and report.accounted == 0
    assert "FAKE-PUBLIC-KEY-0001" not in report.orphaned


def test_a_removal_refusal_never_falls_back_to_removing_a_foreign_peer() -> None:
    rig = seeded()
    # even if the caller wrongly lists a foreign peer as unaccounted, the label/managed
    # re-check refuses it
    report = reconcile_peers(
        rig.gateway, accounted={}, label_prefix="cyberrange:lab-1:", remove_orphans=True
    )
    assert set(report.removed) == {"FAKE-PUBLIC-KEY-0001", "FAKE-PUBLIC-KEY-0002", "ORPHAN-KEY-1"}
    assert {"FOREIGN-KEY-1", "FOREIGN-KEY-2", "OTHER-SITE-KEY"} == set(report.foreign)
    assert {p.public_key for p in rig.gateway.snapshot()} == set(report.foreign)
