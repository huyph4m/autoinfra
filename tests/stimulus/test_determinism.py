"""AC7: the same seed and inputs give a byte-identical ground-truth record (plan §9).

The simulated drivers never read the wall clock or an unseeded RNG; their RNG is derived
from the tool, profile and run inputs (``SimulatedDriver.rng``). Two independent runs with
the same seed and inputs therefore produce the same canonical JSON and the same digest.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from .conftest import RES_A, make_env, plant_targets, req

_CONFIGS: dict[str, dict[str, Any]] = {
    "trex": {
        "attach": {"targets": ["sink"]},
        "configure": {
            "profile": "stl-imix",
            "seed": 7,
            "rate_pps": 2500,
            "duration_seconds": 60,
            "targets": ["sink"],
        },
    },
    "ostinato": {
        "attach": {"targets": ["sink"]},
        "configure": {
            "profile": "tcp-syn-variation",
            "seed": 11,
            "rate_pps": 300,
            "duration_seconds": 60,
            "targets": ["sink"],
            "streams": [{"protocol": "tcp", "frame_bytes": 128}, {"protocol": "udp"}],
        },
    },
    "atomic": {
        "attach": {"targets": ["host"]},
        "configure": {
            "profile": "p",
            "seed": 3,
            "duration_seconds": 60,
            "targets": ["host"],
            "technique_ids": ["T1082", "T1016"],
        },
    },
    "caldera": {
        "attach": {"agents": ["host", "sink"]},
        "configure": {
            "profile": "p",
            "seed": 99,
            "duration_seconds": 60,
            "targets": ["host", "sink"],
            "adversary_profile": "discovery-baseline",
            "planner": "sequential",
        },
    },
}


def _run(tool: str, elapsed: int) -> tuple[dict[str, Any], str, int]:
    env = make_env()
    plant_targets(env.provider, RES_A)
    a, ctx = getattr(env.site, tool), env.ctx_a
    cfg = _CONFIGS[tool]
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", **cfg["attach"])).raise_for_status()
    a.execute(
        ctx, req("stimulus.profile.configure", "c", "eng", **cfg["configure"])
    ).raise_for_status()
    a.execute(ctx, req("stimulus.run.start", "s", "eng")).raise_for_status()
    env.clock.advance(elapsed)
    a.execute(ctx, req("stimulus.run.stop", "p", "eng")).raise_for_status()
    export = a.execute(ctx, req("stimulus.results.export", "x", "eng"))
    export.raise_for_status()
    artifact = export.artifacts[0]
    return export.outputs["ground_truth"], artifact.content_hash, artifact.size_bytes


@pytest.mark.parametrize("tool", ["trex", "ostinato", "atomic", "caldera"])
def test_same_seed_and_inputs_give_identical_records(tool: str) -> None:
    gt1, hash1, size1 = _run(tool, 60)
    gt2, hash2, size2 = _run(tool, 60)
    assert json.dumps(gt1, sort_keys=True) == json.dumps(gt2, sort_keys=True)
    assert hash1 == hash2
    assert size1 == size2


@pytest.mark.parametrize("tool", ["trex", "ostinato", "atomic", "caldera"])
def test_different_seed_changes_the_record(tool: str) -> None:
    cfg = _CONFIGS[tool]

    def digest(seed: int) -> str:
        e = make_env()
        plant_targets(e.provider, RES_A)
        ad, c = getattr(e.site, tool), e.ctx_a
        ad.execute(c, req("stimulus.engine.attach", "a", "eng", **cfg["attach"])).raise_for_status()
        ad.execute(
            c,
            req("stimulus.profile.configure", "c", "eng", **{**cfg["configure"], "seed": seed}),
        ).raise_for_status()
        ad.execute(c, req("stimulus.run.start", "s", "eng")).raise_for_status()
        e.clock.advance(60)
        ad.execute(c, req("stimulus.run.stop", "p", "eng")).raise_for_status()
        return ad.execute(c, req("stimulus.results.export", "x", "eng")).artifacts[0].content_hash

    assert digest(1) != digest(2)


def test_partial_record_is_a_prefix_in_time_not_a_reseed() -> None:
    # The elapsed window changes counters deterministically; the seed stays the key.
    gt_full, _, _ = _run("trex", 60)
    gt_part, _, _ = _run("trex", 30)
    assert gt_full["elapsed_seconds"] == 60
    assert gt_part["elapsed_seconds"] == 30
    assert gt_part["partial"] is True
    assert gt_full["partial"] is False
    # same rate, half the time => half the packets sent
    assert gt_part["counters"]["packets_sent"] * 2 == gt_full["counters"]["packets_sent"]
