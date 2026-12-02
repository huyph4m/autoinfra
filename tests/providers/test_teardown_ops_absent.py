"""T27: on the ESXi adapter, ``telemetry.collection.stop`` and ``telemetry.artifacts.export``
on a collector that was never attached are ``already_absent`` (export yields no artifacts);
ownership is unchanged."""

from __future__ import annotations

from cyberrange.providers.esxi.testing import (
    make_esxi_env,
    prep_telemetry,
    telemetry_scenario,
)


def _call(env, ctx, op: str, key: str, **kwargs):
    return env.site.telemetry.call(ctx, op, key, **kwargs)


def test_collection_stop_on_a_collector_that_was_never_attached_is_already_absent() -> None:
    env = make_esxi_env()
    receipt = _call(env, env.ctx_a, "telemetry.collection.stop", "s", target="collector")
    assert receipt.ok and receipt.outputs["already_absent"] is True


def test_export_from_a_collector_that_was_never_attached_has_no_artifacts() -> None:
    env = make_esxi_env()
    receipt = _call(env, env.ctx_a, "telemetry.artifacts.export", "x", target="collector")
    assert receipt.ok
    assert receipt.outputs["already_absent"] is True
    assert receipt.artifacts == ()


def _attached():
    env = make_esxi_env()
    prep_telemetry(env.site)(env.ctx_a)
    for r in telemetry_scenario(env.ctx_a):
        env.site.telemetry.execute(env.ctx_a, r).raise_for_status()
    return env


def test_stop_and_export_are_unchanged_for_an_attached_collector() -> None:
    env = _attached()
    _call(env, env.ctx_a, "telemetry.collection.start", "st", target="collector").raise_for_status()
    stop = _call(env, env.ctx_a, "telemetry.collection.stop", "sp", target="collector")
    assert stop.ok and "already_absent" not in stop.outputs
    export = _call(env, env.ctx_a, "telemetry.artifacts.export", "x", target="collector")
    assert export.ok and "already_absent" not in export.outputs
    assert len(export.artifacts) >= 1


def test_stop_does_not_reach_another_reservations_collector() -> None:
    env = _attached()
    before = env.client.inventory()
    # Reservation B has no collector: names resolve per reservation, so B sees it absent.
    receipt = _call(env, env.ctx_b, "telemetry.collection.stop", "s", target="collector")
    assert receipt.ok and receipt.outputs["already_absent"] is True
    assert env.client.inventory() == before
