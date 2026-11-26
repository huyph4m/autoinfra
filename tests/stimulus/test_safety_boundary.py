"""The simulated safety boundary (CLAUDE.md; plan §2, §9, §10.3).

Everything is simulated: the stimulus package opens no socket, starts no subprocess and
loads no real tool library. Emulation content is identifiers and metadata only -- ATT&CK
technique IDs, profile names, declarative stream field specs and counters -- never
payloads, exploit code or commands. Inputs that smuggle a command or a secret are rejected
by the domain guard before they reach a driver.
"""

from __future__ import annotations

import pathlib

import pytest

from cyberrange.domain import DomainValidationError, find_forbidden_content

from .conftest import RES_A, StimulusEnv, plant_targets, req

_STIMULUS_SRC = pathlib.Path(__file__).resolve().parents[2] / "src" / "cyberrange" / "stimulus"
_FORBIDDEN_IMPORTS = (
    "import socket",
    "import subprocess",
    "import asyncio",
    "import http",
    "import urllib",
    "import ssl",
    "requests",
    "paramiko",
    "scapy",
)


@pytest.mark.parametrize("path", sorted(_STIMULUS_SRC.glob("*.py")), ids=lambda p: p.name)
def test_no_networking_or_subprocess_imports(path: pathlib.Path) -> None:
    text = path.read_text()
    for needle in _FORBIDDEN_IMPORTS:
        assert needle not in text, f"{path.name} must not use {needle!r} (simulated only)"


def test_a_command_key_in_a_stream_spec_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a, ctx = env.site.ostinato, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    with pytest.raises(DomainValidationError):
        a.call(
            ctx,
            "stimulus.profile.configure",
            "c",
            target="eng",
            profile="arp-sweep",
            duration_seconds=10,
            targets=["sink"],
            streams=[{"protocol": "tcp", "command": "nc -e /bin/sh"}],
        )


def test_a_secret_value_in_a_stream_spec_is_rejected(env: StimulusEnv) -> None:
    plant_targets(env.provider, RES_A)
    a, ctx = env.site.ostinato, env.ctx_a
    a.execute(ctx, req("stimulus.engine.attach", "a", "eng", targets=["sink"])).raise_for_status()
    with pytest.raises(DomainValidationError):
        a.call(
            ctx,
            "stimulus.profile.configure",
            "c",
            target="eng",
            profile="arp-sweep",
            duration_seconds=10,
            targets=["sink"],
            streams=[{"protocol": "tcp", "password": "s3cr3t-value"}],
        )


def test_ground_truth_carries_no_secret_or_command_content(env: StimulusEnv) -> None:
    # Run every adapter and screen its exported ground truth with the domain guard.
    plant_targets(env.provider, RES_A)
    runs = {
        "trex": dict(profile="stl-baseline", rate_pps=1000, duration_seconds=10, targets=["sink"]),
        "ostinato": dict(
            profile="arp-sweep",
            duration_seconds=10,
            targets=["sink"],
            streams=[{"protocol": "arp"}],
        ),
        "atomic": dict(profile="p", duration_seconds=10, targets=["host"], technique_ids=["T1082"]),
        "caldera": dict(
            profile="p",
            duration_seconds=10,
            targets=["host"],
            adversary_profile="discovery-baseline",
            planner="sequential",
        ),
    }
    for tool, config in runs.items():
        a, ctx = getattr(env.site, tool), env.ctx_a
        a.execute(
            ctx,
            req(
                "stimulus.engine.attach",
                f"a.{tool}",
                f"e.{tool}",
                **(
                    {"agents": config["targets"]}
                    if tool == "caldera"
                    else {"targets": config["targets"]}
                ),
            ),
        ).raise_for_status()
        a.execute(
            ctx, req("stimulus.profile.configure", f"c.{tool}", f"e.{tool}", **config)
        ).raise_for_status()
        a.execute(ctx, req("stimulus.run.start", f"s.{tool}", f"e.{tool}")).raise_for_status()
        env.clock.advance(10)
        export = a.execute(ctx, req("stimulus.results.export", f"x.{tool}", f"e.{tool}"))
        export.raise_for_status()
        forbidden = find_forbidden_content(export.outputs["ground_truth"])
        assert forbidden == [], f"{tool} ground truth has forbidden content: {forbidden}"
