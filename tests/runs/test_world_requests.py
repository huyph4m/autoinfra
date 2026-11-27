"""T28 item 4: the run test world fails loudly when a plan matches no stored revision, and
reads the run catalog through a public handle rather than the resolver's private one."""

from __future__ import annotations

from pathlib import Path

import pytest

from .conftest import World

CASE = "tcs_ipsBaselineHttp"


def test_a_plan_matching_no_stored_revision_raises_instead_of_using_the_default(
    world: World,
) -> None:
    plan = world.plan(CASE)
    other = plan.evolve(
        topology_revision=plan.topology_revision.evolve(content_hash="sha256:" + "8" * 64)
    )
    with pytest.raises(LookupError):
        world.request(other)


def test_the_request_uses_the_revision_the_plan_was_resolved_against(world: World) -> None:
    for case in ("tcs_ipsBaselineHttp", "tcs_edrPersistence"):
        plan = world.plan(case)
        assert world.request(plan).topology_revision is world.topology_for(case)


def test_the_world_does_not_reach_into_the_resolvers_private_catalog() -> None:
    source = (Path(__file__).parent / "conftest.py").read_text("utf-8")
    assert "resolver._" not in source
