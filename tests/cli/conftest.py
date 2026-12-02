"""Helpers for the CLI tests: run the CLI in-process, and build small deployments for the
``health`` and ``reconcile`` commands through the injectable services factory."""

from __future__ import annotations

import io
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Services, Settings, build_services
from cyberrange.cli import main
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory, TimeWindow
from cyberrange.inventory import ReservationState

TENANT = "tenant-a"
QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}


@dataclass
class Result:
    code: int
    out: str
    err: str

    def json(self) -> dict[str, Any]:
        return json.loads(self.out)


Cli = Callable[..., Result]


@pytest.fixture
def cli() -> Cli:
    """``cli("validate", "f.yaml", services=factory)`` -> :class:`Result`."""

    def run(*argv: str, **kwargs: Any) -> Result:
        out, err = io.StringIO(), io.StringIO()
        kwargs.setdefault("environ", {})
        code = main(list(argv), stdout=out, stderr=err, **kwargs)
        return Result(code, out.getvalue(), err.getvalue())

    return run


@dataclass
class Deployment:
    services: Services
    clock: FixedClock

    def factory(self, environ: Any) -> Services:
        """A services factory that hands out this deployment (and is not closed by the CLI
        test, so the test can inspect it afterwards)."""
        return _Borrowed(self.services)  # type: ignore[return-value]

    def compile_and_hold(self, days: int = 1) -> str:
        """Instantiate, approve and compile the default template; returns the reservation id
        (held, not provisioned)."""
        return self.compile_plan(days)[0]

    def compile_plan(self, days: int = 1) -> tuple[str, Any]:
        s = self.services
        topology, report = s.templates.instantiate_validated("inline-dut", {}, tenant=TENANT)
        assert report.ok
        revision = s.revisions.approve(s.revisions.submit(topology, actor="a").id, actor="b")
        start = self.clock.now() + timedelta(days=days)
        compiled = s.compiler.compile(
            revision, window=TimeWindow(start=start, end=start + timedelta(hours=4)), actor="op"
        )
        s.reservations.approve(compiled.reservation.id, actor="op")
        return compiled.reservation.id, compiled.plan

    def provision(self) -> str:
        """Compile and provision the default template; returns the range id (active)."""
        _, plan = self.compile_plan()
        provisioned = self.services.lifecycle.provision(plan, actor="op")
        assert provisioned.state.value == "active"
        return provisioned.range.id


class _Borrowed:
    """Wraps services so ``close()`` (called by the CLI) is a no-op for the test."""

    def __init__(self, services: Services) -> None:
        self._services = services

    def __getattr__(self, name: str) -> Any:
        if name == "close":
            return lambda: None
        return getattr(self._services, name)


@pytest.fixture
def deployment() -> Iterator[Deployment]:
    clock = FixedClock(DEFAULT_EPOCH)
    services = build_services(
        Settings(job_executor="inline", tenant_quotas={TENANT: QUOTA}),
        clock=clock,
        ids=SequentialIdFactory(),
    )
    yield Deployment(services, clock)
    services.close()


def write_topology(tmp_path: Path, name: str = "topology.yaml", **vars_: Any) -> Path:
    """Instantiate the inline-dut template to a file via the library."""
    from cyberrange.catalog import TemplateCatalog

    topology = TemplateCatalog.load_default().instantiate("inline-dut", vars_, tenant=TENANT)
    path = tmp_path / name
    path.write_text(topology.to_yaml(), encoding="utf-8")
    return path


__all__ = ["ReservationState", "Result", "write_topology"]
