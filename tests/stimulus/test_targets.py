"""AC3: target ownership, range-only egress and OS prerequisites (plan §5.2, §10.3).

A stimulus target must be a node of the reserved topology flagged ``range_owned``. A
target that is not in the reservation, not range-owned, external / on a non-range plane,
or whose OS does not meet an endpoint technique's prerequisite, is rejected -- fail
closed, nothing substituted.
"""

from __future__ import annotations

from cyberrange.stimulus import plant_range_node

from .conftest import RES_A, RES_B, TENANT, StimulusEnv, req


def _trex(env: StimulusEnv):
    a, ctx = env.site.trex, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    return a, ctx


def _configure(a, ctx, targets, key="c", **extra):
    return a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            key,
            "eng",
            profile="stl-baseline",
            duration_seconds=10,
            targets=targets,
            **extra,
        ),
    )


def test_target_not_in_reservation_is_rejected(env: StimulusEnv) -> None:
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["ghost"])
    assert not receipt.ok
    assert receipt.error_code == "target_not_found"


def test_target_of_another_reservation_is_rejected(env: StimulusEnv) -> None:
    # A node owned by a different reservation is invisible to this one.
    plant_range_node(env.provider, RES_B, "sink", tenant=TENANT, os="linux")
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["sink"])
    assert not receipt.ok
    assert receipt.error_code == "target_not_found"


def test_target_not_range_owned_is_rejected(env: StimulusEnv) -> None:
    plant_range_node(env.provider, RES_A, "infra", tenant=TENANT, range_owned=False)
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["infra"])
    assert not receipt.ok
    assert receipt.error_code == "target_not_range_owned"


def test_external_target_is_an_egress_violation(env: StimulusEnv) -> None:
    plant_range_node(env.provider, RES_A, "cloud", tenant=TENANT, external=True)
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["cloud"])
    assert not receipt.ok
    assert receipt.error_code == "egress_denied"


def test_target_on_non_range_plane_is_an_egress_violation(env: StimulusEnv) -> None:
    plant_range_node(env.provider, RES_A, "mgmt", tenant=TENANT, plane="management")
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["mgmt"])
    assert not receipt.ok
    assert receipt.error_code == "egress_denied"


def test_stimulus_needs_at_least_one_target(env: StimulusEnv) -> None:
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, [], key="c2")
    # an empty target list parses, then is rejected for want of a range-owned target
    assert not receipt.ok
    assert receipt.error_code in {"target_not_found", "invalid_parameters"}


def test_os_prerequisite_unmet_is_rejected(env: StimulusEnv) -> None:
    # Atomic technique T1059.004 (Unix Shell) requires Linux; the target is Windows.
    plant_range_node(env.provider, RES_A, "winbox", tenant=TENANT, os="windows")
    a, ctx = env.site.atomic, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["winbox"],
            technique_ids=["T1059.004"],
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "os_prerequisite_unmet"


def test_os_prerequisite_met_is_accepted(env: StimulusEnv) -> None:
    plant_range_node(env.provider, RES_A, "linbox", tenant=TENANT, os="linux")
    a, ctx = env.site.atomic, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    receipt = a.execute(
        ctx,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="p",
            duration_seconds=10,
            targets=["linbox"],
            technique_ids=["T1059.004"],
        ),
    )
    assert receipt.ok


def test_ownership_check_cannot_reach_across_reservations_by_name(env: StimulusEnv) -> None:
    # Same logical name under two reservations; this reservation must see only its own.
    plant_range_node(env.provider, RES_A, "sink", tenant=TENANT, os="linux")
    plant_range_node(env.provider, RES_B, "sink", tenant=TENANT, os="linux", external=True)
    a, ctx = _trex(env)
    receipt = _configure(a, ctx, ["sink"])
    # resolves this reservation's range-owned sink, not the other's external one
    assert receipt.ok
