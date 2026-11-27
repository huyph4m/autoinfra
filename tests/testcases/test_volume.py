"""The resolver's implied-volume model matches the stimulus drivers' own (T25)."""

from __future__ import annotations

import pytest

from cyberrange.adapters import InputKind
from cyberrange.stimulus.driver import ResolvedConfig
from cyberrange.stimulus.ostinato import ostinato_driver
from cyberrange.stimulus.trex import trex_driver
from cyberrange.testcases.volume import VOLUME_MODELS, implied_volume_bytes


def _config(**kw) -> ResolvedConfig:
    return ResolvedConfig(profile="p", mode="m", **kw)


@pytest.mark.parametrize("rate", [None, 1, 20000])
@pytest.mark.parametrize("seconds", [1, 90, 600])
def test_trex_model_matches_the_driver(rate, seconds) -> None:
    driver = trex_driver()
    expected = driver.implied_volume_bytes(_config(rate_pps=rate, duration_seconds=seconds))
    got = implied_volume_bytes(
        driver.manifest().tool.tool_type,
        input_kind=InputKind.TRAFFIC_PROFILE,
        rate_pps=rate,
        duration_seconds=seconds,
        stream_count=0,
    )
    assert got == expected


@pytest.mark.parametrize("rate", [None, 7, 20000])
@pytest.mark.parametrize("ports", [(), (80,), (80, 443, 8080)])
def test_ostinato_model_matches_the_driver(rate, ports) -> None:
    driver = ostinato_driver()
    names = [{"protocol": "tcp", "destination_port": p} for p in ports] or [{"protocol": "ipv4"}]
    expected = driver.implied_volume_bytes(
        _config(rate_pps=rate, duration_seconds=90, streams=tuple(names))
    )
    got = implied_volume_bytes(
        driver.manifest().tool.tool_type,
        input_kind=InputKind.CRAFTED_STREAM,
        rate_pps=rate,
        duration_seconds=90,
        stream_count=len(ports),
    )
    assert got == expected


def test_endpoint_tools_imply_no_volume_and_unknown_tools_are_unverifiable() -> None:
    assert "endpoint_emulation" in VOLUME_MODELS and "adversary_emulation" in VOLUME_MODELS
    kw = {
        "input_kind": InputKind.ATTACK_TECHNIQUE,
        "rate_pps": None,
        "duration_seconds": 60,
        "stream_count": 0,
    }
    assert implied_volume_bytes("endpoint_emulation", **kw) == 0
    assert implied_volume_bytes("hypervisor", **kw) is None
