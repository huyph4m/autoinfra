"""AC2: budgets are enforced before start, and a run stops itself at its duration budget.

A request whose rate, duration or volume exceeds the adapter's safety limits (or the
accepted input range) is rejected at ``profile.configure`` -- before anything starts.
A running stimulus whose duration budget is reached stops itself (settled on the next
mutating call), keeping the results gathered so far.
"""

from __future__ import annotations

from cyberrange.stimulus import engine_status

from .conftest import RES_A, StimulusEnv, plant_targets, req


def _attach_configure(env: StimulusEnv, **config):
    plant_targets(env.provider, RES_A)
    a = env.site.trex
    ctx = env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    params = {"profile": "stl-baseline", "targets": ["sink"], **config}
    return a.execute(ctx, req("stimulus.profile.configure", "c", "eng", **params))


def test_rate_over_budget_is_rejected(env: StimulusEnv) -> None:
    receipt = _attach_configure(env, rate_pps=2_000_000, duration_seconds=10)
    assert not receipt.ok
    assert receipt.error_code == "rate_budget_exceeded"


def test_duration_over_budget_is_rejected(env: StimulusEnv) -> None:
    receipt = _attach_configure(env, duration_seconds=100_000)
    assert not receipt.ok
    assert receipt.error_code == "duration_budget_exceeded"


def test_zero_duration_is_rejected(env: StimulusEnv) -> None:
    # Fail closed: a stimulus must have a bounded, positive duration.
    receipt = _attach_configure(env, duration_seconds=0)
    assert not receipt.ok
    assert receipt.error_code == "duration_budget_exceeded"


def test_volume_over_budget_is_rejected(env: StimulusEnv) -> None:
    receipt = _attach_configure(env, duration_seconds=10, volume_bytes=99_000_000_000)
    assert not receipt.ok
    assert receipt.error_code == "volume_budget_exceeded"


def test_budget_rejection_happens_before_start(env: StimulusEnv) -> None:
    # The engine is never put into a running state by a rejected configure.
    _attach_configure(env, duration_seconds=100_000)
    engine = env.provider.by_name(RES_A, "eng", ("engine",))
    assert engine is not None
    assert engine_status(engine.attributes) == "attached"
    assert engine.attributes.get("config") is None


def test_negative_budget_is_rejected(env: StimulusEnv) -> None:
    receipt = _attach_configure(env, duration_seconds=10, rate_pps=-1)
    assert not receipt.ok
    assert receipt.error_code == "rate_budget_exceeded"


def test_run_stops_itself_at_duration_budget(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a, ctx = env.site.trex, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="stl-baseline",
            rate_pps=1000,
            duration_seconds=5,
            targets=["sink"],
        ),
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    assert engine_status(env.provider.by_name(RES_A, "eng", ("engine",)).attributes) == "running"

    env.clock.advance(60)  # past the 5s budget
    # The next mutating call settles the run: it stops itself at the budget.
    a.execute(ctx, req("stimulus.run.pause", "p", "eng")).raise_for_status()

    engine = env.provider.by_name(RES_A, "eng", ("engine",))
    assert engine_status(engine.attributes) == "stopped"
    assert engine.attributes["stop"]["reason"] == "duration_budget_reached"

    export = a.execute(ctx, req("stimulus.results.export", "x", "eng"))
    assert export.ok
    # It ran exactly its planned duration: a full (non-partial) record is retained.
    assert export.outputs["ground_truth"]["elapsed_seconds"] == 5
    assert export.outputs["partial"] is False


def test_emergency_stop_settles_duration_on_every_running_engine(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a, ctx = env.site.trex, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="stl-baseline",
            duration_seconds=5,
            targets=["sink"],
        ),
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    env.clock.advance(60)
    stop = a.execute(ctx, req("lifecycle.stop", "e"))
    assert stop.ok
    # settled by duration before the emergency stop could act (already stopped).
    engine = env.provider.by_name(RES_A, "eng", ("engine",))
    assert engine.attributes["stop"]["reason"] == "duration_budget_reached"
