"""Destination roles of the traffic adapters (T24; plan section 7).

The database-firewall cases send generator traffic to a ``database``-role node, so the TRex
and Ostinato manifests declare ``database`` (and ``application``) next to the original
destination roles. The roles are a closed set re-checked at configure time: a role the
sealed manifest does not declare is refused, not mapped.
"""

from __future__ import annotations

import pytest

from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.domain import NodeRole
from cyberrange.stimulus import ostinato_manifest, plant_range_node, trex_manifest

from .conftest import RES_A, TENANT, StimulusEnv, req

_ORIGINAL = {"traffic_sink", "inline_dut", "endpoint"}
_ADDED = {"application", "database"}


@pytest.mark.parametrize("make", [trex_manifest, ostinato_manifest], ids=["trex", "ostinato"])
def test_traffic_manifests_declare_the_database_and_application_roles(make) -> None:
    manifest: CapabilityManifest = make()
    declared = {r.value for r in manifest.inputs.destination_roles}
    assert declared == _ORIGINAL | _ADDED
    assert NodeRole.DATABASE in manifest.inputs.destination_roles
    # re-sealed: the checksum covers the new roles
    assert manifest.checksum_ok()
    assert manifest.content_hash() == manifest.checksum


@pytest.mark.parametrize("tool", ["trex", "ostinato"])
@pytest.mark.parametrize("role", sorted(_ADDED))
def test_configure_accepts_a_declared_added_destination_role(
    env: StimulusEnv, tool: str, role: str
) -> None:
    plant_range_node(env.provider, RES_A, "db", tenant=TENANT, os="linux")
    adapter = getattr(env.site, tool)
    adapter.execute(env.ctx_a, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    params: dict = {
        "profile": "stl-baseline" if tool == "trex" else "tcp-syn-variation",
        "duration_seconds": 10,
        "rate_pps": 100,
        "targets": ["db"],
        "source_role": "generator",
        "destination_role": role,
    }
    if tool == "ostinato":
        params["streams"] = [{"protocol": "tcp"}]
    receipt = adapter.execute(env.ctx_a, req("stimulus.profile.configure", "c", "eng", **params))
    assert receipt.ok, receipt.error_code


@pytest.mark.parametrize("tool", ["trex", "ostinato"])
def test_configure_still_refuses_an_undeclared_destination_role(
    env: StimulusEnv, tool: str
) -> None:
    plant_range_node(env.provider, RES_A, "db", tenant=TENANT, os="linux")
    adapter = getattr(env.site, tool)
    adapter.execute(env.ctx_a, req("stimulus.engine.attach", "a", "eng")).raise_for_status()
    receipt = adapter.execute(
        env.ctx_a,
        req(
            "stimulus.profile.configure",
            "c",
            "eng",
            profile="stl-baseline" if tool == "trex" else "tcp-syn-variation",
            duration_seconds=10,
            rate_pps=100,
            targets=["db"],
            source_role="generator",
            destination_role="collector",
            **({"streams": [{"protocol": "tcp"}]} if tool == "ostinato" else {}),
        ),
    )
    assert not receipt.ok
    assert receipt.error_code == "invalid_config"
