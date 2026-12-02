"""AC5: Atomic Red Team records cleanup state and enforces the snapshot-before rule.

A technique that requires a snapshot (a destructive atomic, e.g. T1059.001 PowerShell or
T1547.001 Registry Run Keys) refuses to start without a snapshot-before receipt. Every
run records its cleanup state in the ground truth.
"""

from __future__ import annotations

from cyberrange.stimulus import APPROVED_TECHNIQUES

from .conftest import RES_A, StimulusEnv, plant_targets, req


def _attach(env: StimulusEnv):
    a, ctx = env.site.atomic, env.ctx_a
    plant_targets(env.provider, RES_A)
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    return a, ctx


def test_snapshot_required_technique_refuses_without_receipt(env: StimulusEnv) -> None:
    assert APPROVED_TECHNIQUES["T1059.001"].requires_snapshot
    a, ctx = _attach(env)
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            technique_ids=["T1059.001"],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "snapshot_required"


def test_snapshot_required_technique_accepts_with_receipt(env: StimulusEnv) -> None:
    a, ctx = _attach(env)
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            technique_ids=["T1059.001"],
            snapshot_receipt_id="rct_000123",
        ),
    )
    assert receipt.ok


def test_malformed_snapshot_receipt_is_rejected(env: StimulusEnv) -> None:
    a, ctx = _attach(env)
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            technique_ids=["T1547.001"],
            snapshot_receipt_id="not-a-receipt-id",
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "snapshot_required"


def test_completed_run_records_cleanup_completed(env: StimulusEnv) -> None:
    a, ctx = _attach(env)
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            technique_ids=["T1082", "T1016"],
        ),
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    env.clock.advance(10)  # the whole planned duration
    export = a.execute(ctx, req("stimulus.results.export", "x", "eng"))
    assert export.ok
    gt = export.outputs["ground_truth"]
    assert gt["cleanup_state"] == "completed"
    assert gt["counters"]["cleanup_state"] == "completed"
    # ATT&CK mapping and endpoint telemetry references are recorded (metadata only).
    assert list(gt["attack_mapping"]) == ["T1082", "T1016"]
    assert any(ref.startswith("edr:") for ref in gt["telemetry_references"])


def test_interrupted_run_records_cleanup_partial(env: StimulusEnv) -> None:
    a, ctx = _attach(env)
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=100,
            targets=["host"],
            technique_ids=["T1082", "T1016"],
        ),
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    env.clock.advance(60)  # some, but not all, techniques have run
    stop = a.execute(ctx, req("stimulus.run.stop", "p", "eng"))
    assert stop.ok
    export = a.execute(ctx, req("stimulus.results.export", "x", "eng"))
    gt = export.outputs["ground_truth"]
    assert gt["cleanup_state"] == "partial"
    assert gt["partial"] is True


def test_stop_before_any_technique_ran_needs_no_cleanup(env: StimulusEnv) -> None:
    a, ctx = _attach(env)
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=100,
            targets=["host"],
            technique_ids=["T1082", "T1016"],
        ),
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    a.execute(ctx, req("stimulus.run.stop", "p", "eng")).raise_for_status()
    gt = a.execute(ctx, req("stimulus.results.export", "x", "eng")).outputs["ground_truth"]
    assert gt["cleanup_state"] == "not_required"
    assert gt["counters"]["executed"] == 0
