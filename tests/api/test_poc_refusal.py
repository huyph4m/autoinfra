"""Runs on POC ranges are refused here (they belong to PocSessionService, T15)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from cyberrange.api.routes.runs import refuse_poc
from cyberrange.domain import (
    DEFAULT_EPOCH,
    ConflictError,
    LinkType,
    NodeType,
    Plane,
    SafetyClass,
)

from .conftest import TRAINER, World


def revision(nodes: list[Any], links: list[Any]) -> Any:
    return SimpleNamespace(topology=SimpleNamespace(nodes=nodes, links=links))


def node(kind: NodeType = NodeType.VM, plane: Plane = Plane.LAB_DATA) -> Any:
    return SimpleNamespace(type=kind, plane=plane)


def plan(safety: SafetyClass = SafetyClass.STANDARD_TRAINING) -> Any:
    return SimpleNamespace(safety_class=safety)


def test_ordinary_ranges_pass() -> None:
    refuse_poc(plan(), revision([node()], [SimpleNamespace(type=LinkType.ROUTED)]))
    refuse_poc(plan(SafetyClass.CONTROLLED_VALIDATION), revision([node()], []))


@pytest.mark.parametrize(
    ("the_plan", "the_revision"),
    [
        (plan(SafetyClass.LIVE_FIRE_POC), revision([node()], [])),
        (plan(), revision([node(NodeType.EXTERNAL_ENCLAVE)], [])),
        (plan(), revision([node(plane=Plane.EXTERNAL_POC)], [])),
        (plan(), revision([node()], [SimpleNamespace(type=LinkType.ENCRYPTED_SITE_TO_SITE)])),
    ],
)
def test_anything_that_can_only_be_a_poc_is_refused(the_plan: Any, the_revision: Any) -> None:
    with pytest.raises(ConflictError) as raised:
        refuse_poc(the_plan, the_revision)
    assert raised.value.code == "poc_run_requires_session_service"


def test_a_live_fire_plan_is_refused_over_http(world: World) -> None:
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=1))
    stored = world.services.api_store.get_stimulus_plan(
        world.api.post(
            "/testcases/tcs_ipsBaselineHttp/resolve",
            TRAINER,
            {"reservation_id": world.ids["reservation"]},
        ).json()["plan_id"]
    )
    assert stored is not None
    live_fire = stored[0].evolve(id="spl_888888", safety_class=SafetyClass.LIVE_FIRE_POC)
    world.services.api_store.put_stimulus_plan(live_fire, reservation_id=stored[1])
    response = world.api.post(
        "/runs", TRAINER, {"stimulus_plan_id": "spl_888888", "range_id": world.ids["range"]}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "poc_run_requires_session_service"
    assert world.api.get("/runs", TRAINER).json()["count"] == 1  # no run was created
