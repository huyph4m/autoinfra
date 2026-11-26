"""AC4: content outside the approved allowlist is rejected; nothing is substituted.

Approved content only (invariant 9, no silent fallback invariant 2): an unapproved TRex
/ Ostinato profile, an unvetted Atomic technique ID, or an unapproved Caldera adversary
profile or planner is rejected. The engine is never reconfigured with a substitute.
"""

from __future__ import annotations

from cyberrange.stimulus import (
    APPROVED_ADVERSARIES,
    APPROVED_PLANNERS,
    APPROVED_TECHNIQUES,
    engine_status,
)

from .conftest import RES_A, StimulusEnv, plant_targets, req


def _attach(env: StimulusEnv, adapter, agents=None, targets=None):
    ctx = env.ctx_a
    params = {}
    if agents is not None:
        params["agents"] = agents
    if targets is not None:
        params["targets"] = targets
    adapter.execute(ctx, req("stimulus.engine.attach", "a", "eng", **params)).raise_for_status()
    return ctx


def test_unapproved_trex_profile_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.trex
    ctx = _attach(env, a, targets=["sink"])
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="definitely-not-approved",
            duration_seconds=10,
            targets=["sink"],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "profile_not_approved"
    # nothing substituted: the engine is still unconfigured
    engine = env.provider.by_name(RES_A, "eng", ("engine",))
    assert engine_status(engine.attributes) == "attached"
    assert engine.attributes.get("config") is None


def test_unapproved_ostinato_profile_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.ostinato
    ctx = _attach(env, a, targets=["sink"])
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="rogue-flood",
            duration_seconds=10,
            targets=["sink"],
            streams=[{"protocol": "tcp"}],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "profile_not_approved"


def test_unvetted_atomic_technique_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.atomic
    ctx = _attach(env, a)
    assert "T9999" not in APPROVED_TECHNIQUES
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            technique_ids=["T1082", "T9999"],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "technique_not_approved"


def test_atomic_requires_at_least_one_technique(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.atomic
    ctx = _attach(env, a)
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "technique_not_approved"


def test_unapproved_caldera_adversary_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.caldera
    ctx = _attach(env, a, agents=["host"])
    assert "apt-unknown" not in APPROVED_ADVERSARIES
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            adversary_profile="apt-unknown",
            planner="sequential",
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "adversary_not_approved"


def test_caldera_planner_must_be_approved_for_the_adversary(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.caldera
    ctx = _attach(env, a, agents=["host"])
    # 'atomic' is an approved planner globally but not for discovery-baseline.
    assert "atomic" in APPROVED_PLANNERS
    assert "atomic" not in APPROVED_ADVERSARIES["discovery-baseline"].planners
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            adversary_profile="discovery-baseline",
            planner="atomic",
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "planner_not_approved"


def test_approved_content_is_accepted(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a = env.site.caldera
    ctx = _attach(env, a, agents=["host"])
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["host"],
            adversary_profile="discovery-baseline",
            planner="sequential",
        ),
    )
    assert receipt.ok
