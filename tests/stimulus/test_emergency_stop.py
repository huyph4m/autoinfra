"""AC6: emergency stop yields a stop receipt, preserves partial ground truth, and a
cleanup afterwards leaves the stimulus inventory empty (invariants 3, 5; plan §9).

``lifecycle.stop`` is the emergency stop for the stimulus family: it halts every running
stimulus of the reservation and returns a stop receipt while retaining the results so
far. It removes nothing. A subsequent ``lifecycle.cleanup`` removes the engines it holds,
never the range-owned targets (those belong to other adapters).
"""

from __future__ import annotations

from cyberrange.stimulus import engine_status

from .conftest import RES_A, StimulusEnv, plant_targets, req


def _running_engines(env: StimulusEnv) -> None:
    a, ctx = env.site.trex, env.ctx_a
    plant_targets(env.provider, RES_A)
    for name, profile in (("eng1", "stl-baseline"), ("eng2", "astf-http")):
        a.execute(
            ctx, req("stimulus.engine.attach", f"a.{name}", name, targets=["sink"])
        ).raise_for_status()
        a.execute(
            ctx,
            req(
                "stimulus.profile.configure",
                f"c.{name}",
                name,
                profile=profile,
                rate_pps=1000,
                duration_seconds=600,
                targets=["sink"],
            ),
        ).raise_for_status()
        a.execute(ctx, req("stimulus.run.start", f"s.{name}", name)).raise_for_status()


def test_emergency_stop_halts_every_running_engine_with_a_receipt(env: StimulusEnv) -> None:
    _running_engines(env)
    env.clock.advance(120)
    a, ctx = env.site.trex, env.ctx_a
    stop = a.execute(ctx, req("lifecycle.stop", "estop"))
    assert stop.ok
    receipts = stop.outputs["stop_receipts"]
    assert len(receipts) == 2
    for receipt in receipts:
        assert receipt["reason"] == "emergency_stop"
        assert receipt["results_retained"] is True
        assert receipt["partial"] is True
        assert receipt["elapsed_seconds"] == 120
        assert receipt["ground_truth_digest"].startswith("sha256:")
    # both engines are stopped, none still running
    for name in ("eng1", "eng2"):
        engine = env.provider.by_name(RES_A, name, ("engine",))
        assert engine_status(engine.attributes) == "stopped"
        assert engine.running is False


def test_emergency_stop_preserves_partial_ground_truth(env: StimulusEnv) -> None:
    _running_engines(env)
    env.clock.advance(120)
    a, ctx = env.site.trex, env.ctx_a
    a.execute(ctx, req("lifecycle.stop", "estop")).raise_for_status()
    export = a.execute(ctx, req("stimulus.results.export", "x", "eng1"))
    assert export.ok
    gt = export.outputs["ground_truth"]
    assert gt["partial"] is True
    assert gt["elapsed_seconds"] == 120
    assert gt["stop_reason"] == "emergency_stop"
    assert export.outputs["partial"] is True
    assert export.artifacts and export.artifacts[0].kind == "ground_truth"


def test_emergency_stop_removes_nothing(env: StimulusEnv) -> None:
    _running_engines(env)
    before = env.provider.snapshot()
    a, ctx = env.site.trex, env.ctx_a
    stop = a.execute(ctx, req("lifecycle.stop", "estop"))
    assert not stop.resources_released
    after = env.provider.snapshot()
    assert set(after) == set(before)  # same resources exist; none destroyed


def test_cleanup_after_emergency_stop_empties_the_stimulus_inventory(env: StimulusEnv) -> None:
    _running_engines(env)
    env.clock.advance(120)
    a, ctx = env.site.trex, env.ctx_a
    a.execute(ctx, req("lifecycle.stop", "estop")).raise_for_status()
    cleanup = a.execute(ctx, req("lifecycle.cleanup", "cl"))
    assert cleanup.ok
    assert len(cleanup.resources_released) == 2
    # the stimulus adapter holds no engines of the reservation afterwards
    assert a.provider_inventory(RES_A) == ()
    # range-owned targets are NOT owned by the stimulus adapter: they survive cleanup
    assert env.provider.by_name(RES_A, "sink", ("range_node",)) is not None


def test_emergency_stop_is_idempotent_and_safe_when_idle(env: StimulusEnv) -> None:
    a, ctx = env.site.trex, env.ctx_a
    idle = a.execute(ctx, req("lifecycle.stop", "idle"))
    assert idle.ok
    assert not idle.outputs["stopped"]

    _running_engines(env)
    env.clock.advance(30)
    first = a.execute(ctx, req("lifecycle.stop", "e1"))
    assert len(first.outputs["stop_receipts"]) == 2
    second = a.execute(ctx, req("lifecycle.stop", "e2"))
    # everything already stopped: a second emergency stop halts nothing more
    assert second.ok
    assert not second.outputs["stop_receipts"]


def test_operator_stop_returns_a_receipt_and_retains_results(env: StimulusEnv) -> None:
    _running_engines(env)
    env.clock.advance(45)
    a, ctx = env.site.trex, env.ctx_a
    stop = a.execute(ctx, req("stimulus.run.stop", "op", "eng1"))
    assert stop.ok
    receipt = stop.outputs["stop_receipt"]
    assert receipt["reason"] == "operator_stop"
    assert receipt["results_retained"] is True
    assert engine_status(env.provider.by_name(RES_A, "eng1", ("engine",)).attributes) == "stopped"
    # the other engine keeps running: run.stop is per-engine, unlike the emergency stop
    assert engine_status(env.provider.by_name(RES_A, "eng2", ("engine",)).attributes) == "running"
