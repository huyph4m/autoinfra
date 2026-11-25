"""Shared fixtures and conformance-subject builders for the stimulus adapters (T11).

Everything here is simulated: an in-memory :class:`MockProvider`, a :class:`FixedClock`
and a :class:`SequentialIdFactory`. No sockets, subprocesses or real tool libraries.
Range-owned targets are planted directly into the provider-truth inventory as the
compute/network adapters would in a real run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.adapters import AdapterRequest, WorkloadContext
from cyberrange.adapters.conformance import ConformanceSubject
from cyberrange.adapters.mock import FaultMode, MockProvider
from cyberrange.adapters.model import HealthStatus
from cyberrange.adapters.testing import SITE, approve
from cyberrange.domain import (
    AdapterFamily,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.stimulus import StimulusSite, build_stimulus_adapters, plant_range_node

RES_A = "res_000001"
RES_B = "res_000002"
COR_A = "cor_000001"
COR_B = "cor_000002"
TENANT = "tenant-a"

# The credential reference every stimulus WorkloadContext must carry (the privileged
# engine-control reference the tool driver authenticates with). Opaque reference only.
ENGINE_CONTROL = "secret://lab-1/stimulus/engine-control"


def make_context(
    clock: FixedClock,
    reservation_id: str = RES_A,
    correlation_id: str = COR_A,
    *,
    site: str = SITE,
    tenant: str = TENANT,
    hours: float = 4,
    **overrides: Any,
) -> WorkloadContext:
    data: dict[str, Any] = {
        "reservation_id": reservation_id,
        "tenant": tenant,
        "correlation_id": correlation_id,
        "site": site,
        "actor": "run-controller",
        "families": list(AdapterFamily),
        "issued_at": clock.now(),
        "expires_at": clock.now() + timedelta(hours=hours),
        "credentials": {"engine_control": ENGINE_CONTROL},
    }
    data.update(overrides)
    return WorkloadContext.parse(data)


@dataclass
class StimulusEnv:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    provider: MockProvider
    site: StimulusSite
    ctx_a: WorkloadContext
    ctx_b: WorkloadContext


def make_env() -> StimulusEnv:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    provider = MockProvider(site=SITE, ids=ids)
    site = build_stimulus_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve(m, clock, ids),
    )
    return StimulusEnv(
        clock=clock,
        ids=ids,
        audit=audit,
        provider=provider,
        site=site,
        ctx_a=make_context(clock, RES_A, COR_A),
        ctx_b=make_context(clock, RES_B, COR_B),
    )


@pytest.fixture
def env() -> StimulusEnv:
    return make_env()


def req(op: str, key: str, target: str | None = None, **parameters: Any) -> AdapterRequest:
    return AdapterRequest.parse(
        {"operation": op, "idempotency_key": key, "target": target, "parameters": parameters}
    )


# -- per-adapter conformance scenarios ------------------------------------------------
#
# Each scenario attaches one engine, binds an approved profile with budgets, and the
# ``start`` request runs it. Range-owned targets are planted per reservation via
# ``prepare`` (so the conformance suite excludes them from its leak/cleanup checks, just
# as it excludes the VMs a network adapter's port bindings need).

_ENGINE = "eng"


def _attach(**params: Any) -> AdapterRequest:
    return req("stimulus.engine.attach", "s.attach", _ENGINE, **params)


def _configure(**params: Any) -> AdapterRequest:
    return req("stimulus.profile.configure", "s.configure", _ENGINE, **params)


def _start() -> AdapterRequest:
    return req("stimulus.run.start", "s.start", _ENGINE)


_SCENARIOS: dict[str, tuple[tuple[AdapterRequest, ...], AdapterRequest]] = {
    "trex": (
        (
            _attach(roles=["generator"], targets=["sink"]),
            _configure(
                profile="stl-baseline",
                profile_version="1",
                rate_pps=1000,
                duration_seconds=300,
                source_role="generator",
                destination_role="traffic_sink",
                targets=["sink"],
            ),
        ),
        _start(),
    ),
    "ostinato": (
        (
            _attach(roles=["generator"], targets=["sink"]),
            _configure(
                profile="arp-sweep",
                rate_pps=100,
                duration_seconds=300,
                targets=["sink"],
                streams=[{"protocol": "arp", "frame_bytes": 64}, {"protocol": "tcp"}],
            ),
        ),
        _start(),
    ),
    "atomic": (
        (
            _attach(targets=["host"]),
            _configure(
                profile="endpoint-baseline",
                duration_seconds=300,
                targets=["host"],
                technique_ids=["T1082", "T1016"],
            ),
        ),
        _start(),
    ),
    "caldera": (
        (
            _attach(agents=["host", "sink"]),
            _configure(
                profile="op-baseline",
                duration_seconds=300,
                targets=["host", "sink"],
                adversary_profile="discovery-baseline",
                planner="sequential",
            ),
        ),
        _start(),
    ),
}


def plant_targets(provider: MockProvider, reservation_id: str) -> None:
    """Plant the range-owned endpoints the stimulus scenarios target."""
    plant_range_node(provider, reservation_id, "sink", tenant=TENANT, os="linux")
    plant_range_node(provider, reservation_id, "host", tenant=TENANT, os="windows")


def stimulus_subject_factory(tool: str) -> Callable[[], ConformanceSubject]:
    scenario_requests, start = _SCENARIOS[tool]

    def make() -> ConformanceSubject:
        environ = make_env()
        adapter = getattr(environ.site, tool)

        def prepare(ctx: WorkloadContext) -> None:
            plant_targets(environ.provider, ctx.reservation_id)

        def seed() -> None:
            environ.provider.add(kind="engine", name="site-spare-engine", running=True)

        def timeout_next(operation: str) -> None:
            environ.provider.faults.inject(FaultMode.TIMEOUT, operation=operation)

        def break_api() -> None:
            environ.provider.set_health("engine_api", HealthStatus.UNHEALTHY)

        return ConformanceSubject(
            adapter=adapter,
            clock=environ.clock,
            context=environ.ctx_a,
            other_context=environ.ctx_b,
            scenario=scenario_requests,
            start=start,
            inventory=environ.provider.inventory,
            prepare=prepare,
            seed_unowned=seed,
            inject_timeout=timeout_next,
            make_unhealthy=break_api,
        )

    return make


STIMULUS_TOOLS = ("trex", "ostinato", "atomic", "caldera")
