"""Engine lifecycle, idempotency and fail-closed state transitions (plan §5.1).

The engine's state is derived from its stored attributes (attached -> configured ->
running / paused -> stopped), so replaying a start or re-binding a profile is idempotent,
and an out-of-order request is rejected rather than guessed.
"""

from __future__ import annotations

from cyberrange.stimulus import engine_status

from .conftest import RES_A, StimulusEnv, plant_targets, req


def _configured(env: StimulusEnv, duration_seconds: int = 600):
    a, ctx = env.site.trex, env.ctx_a
    plant_targets(env.provider, RES_A)
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="stl-baseline",
            duration_seconds=duration_seconds,
            targets=["sink"],
        ),
    ).raise_for_status()
    return a, ctx


def test_start_without_a_bound_profile_is_rejected(env: StimulusEnv) -> None:
    a, ctx = env.site.trex, env.ctx_a
    plant_targets(env.provider, RES_A)
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    receipt = a.execute(ctx, req("stimulus.run.start", "s", "eng"))
    assert not receipt.ok
    assert receipt.error_code == "engine_not_configured"


def test_a_second_start_is_rejected_as_busy(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    receipt = a.execute(ctx, req("stimulus.run.start", "s2", "eng"))
    assert not receipt.ok
    assert receipt.error_code == "engine_busy"


def test_resume_when_not_paused_is_rejected(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    receipt = a.execute(ctx, req("stimulus.run.resume", "rz", "eng"))
    assert not receipt.ok
    assert receipt.error_code == "engine_not_running"


def test_pause_then_resume_round_trips(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    a.execute(ctx, req("stimulus.run.pause", "p", "eng")).raise_for_status()
    assert engine_status(env.provider.by_name(RES_A, "eng", ("engine",)).attributes) == "paused"
    a.execute(ctx, req("stimulus.run.resume", "rz", "eng")).raise_for_status()
    assert engine_status(env.provider.by_name(RES_A, "eng", ("engine",)).attributes) == "running"


def test_replayed_start_is_idempotent(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    first = a.execute(ctx, req("stimulus.run.start", "s", "eng"))
    first.raise_for_status()
    # a repeat with the same key returns the identical cached receipt and re-runs nothing
    env.clock.advance(5)
    again = a.execute(ctx, req("stimulus.run.start", "s", "eng"))
    assert again == first


def test_reconfigure_rebinds_the_profile(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c2",
            "eng",
            profile="astf-http",
            profile_version="2",
            duration_seconds=120,
            targets=["sink"],
        ),
    )
    assert receipt.ok
    assert receipt.outputs["profile_version"] == "2"


def test_export_without_a_run_reports_no_run(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    receipt = a.execute(ctx, req("stimulus.results.export", "x", "eng"))
    assert receipt.ok
    assert receipt.outputs["results"] == "no_run"
    assert not receipt.artifacts


def test_detach_then_cleanup_is_idempotent(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    detach = a.execute(ctx, req("stimulus.engine.detach", "d", "eng"))
    assert detach.ok
    assert detach.outputs["detached"] == "eng"
    # detaching an absent engine is a no-op, not an error (fail-closed, idempotent)
    again = a.execute(ctx, req("stimulus.engine.detach", "d2", "eng"))
    assert again.ok
    assert again.outputs["already_absent"] is True


def test_attach_resolves_targets_eagerly(env: StimulusEnv) -> None:
    # attaching with a target that is not range-owned fails closed at attach time
    a, ctx = env.site.trex, env.ctx_a
    receipt = a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["ghost"]))
    assert not receipt.ok
    assert receipt.error_code == "target_not_found"


def test_state_changing_calls_emit_audit_events(env: StimulusEnv) -> None:
    a, ctx = _configured(env)
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    # the correlation ID of the reservation is carried on the emitted events
    events = env.audit.find(action="adapter.call")
    assert events
    assert all(e.correlation_id == ctx.correlation_id for e in events)
