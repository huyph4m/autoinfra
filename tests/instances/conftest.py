"""A composed service stack (the API's composition root, no HTTP) for the instance suites."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.api import Services, Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    Principal,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.instances import LaunchRequest, LaunchTicket
from cyberrange.scenarios import Caller

TENANT = "tenant-a"
OTHER = "tenant-b"
BIG_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}


def person(login: str, *roles: Role, tenant: str = TENANT) -> Principal:
    return Principal(id=login, tenant=tenant, roles=tuple(r.value for r in roles))


OWNER = person("owner-1", Role.TEMPLATE_OWNER, Role.TRAINER)
OPERATOR = person("operator-1", Role.RANGE_OPERATOR)
ADMIN = person("admin-1", Role.TENANT_ADMIN)
TRAINEE = person("trainee-1", Role.TRAINEE)
OUTSIDER = person("admin-b", Role.TENANT_ADMIN, tenant=OTHER)


def window(*, start_hours: int = 1, hours: int = 4, days: int = 0) -> TimeWindow:
    begin = DEFAULT_EPOCH + timedelta(hours=start_hours, days=days)
    return TimeWindow(start=begin, end=begin + timedelta(hours=hours))


@dataclass
class Stack:
    services: Services
    clock: FixedClock

    @property
    def instances(self) -> Any:
        return self.services.instances

    def scenario(
        self, owner: Principal = OWNER, template: str = "inline-dut", shared: bool = False
    ) -> str:
        scenarios = self.services.scenarios
        caller = Caller.of(owner)
        made = scenarios.create_from_template(caller, template_id=template)
        scenarios.submit(caller, made.id)
        scenarios.approve(caller, made.id)
        return made.id

    def launch(
        self,
        owner: Principal = OWNER,
        scenario_id: str | None = None,
        *,
        key: str | None = None,
        win: TimeWindow | None = None,
        **extra: Any,
    ) -> LaunchTicket:
        sid = scenario_id or self.scenario(owner)
        return self.instances.launch(
            owner,
            LaunchRequest(scenario_id=sid, window=win or window(), idempotency_key=key, **extra),
        )

    def launched(self, owner: Principal = OWNER, **kw: Any) -> str:
        """Launch and provision; returns the instance ID (active)."""
        ticket = self.launch(owner, **kw)
        result = self.instances.run_launch(owner.tenant, ticket.instance.id, actor=owner.id)
        assert result.state.value == "active", result.state
        return ticket.instance.id

    def state(self, instance_id: str, tenant: str = TENANT) -> str:
        return self.instances.get(tenant, instance_id).state


StackFactory = Callable[..., Stack]


@pytest.fixture
def make_stack(tmp_path: Any) -> Iterator[StackFactory]:
    made: list[Services] = []

    def factory(*, quotas: dict[str, Any] | None = None, sqlite: bool = False) -> Stack:
        clock = FixedClock(DEFAULT_EPOCH)
        limits = quotas or {TENANT: BIG_QUOTA, OTHER: BIG_QUOTA}
        settings = (
            Settings(storage="sqlite", data_dir=tmp_path / "state", tenant_quotas=limits)
            if sqlite
            else Settings(tenant_quotas=limits)
        )
        app = create_app(
            settings,
            clock=clock,
            ids=SequentialIdFactory(),
            identity_provider=TestHeaderIdentityProvider(),
        )
        services: Services = app.state.services
        made.append(services)
        return Stack(services, clock)

    yield factory
    for services in made:
        services.close()


@pytest.fixture
def stack(make_stack: StackFactory) -> Stack:
    return make_stack()
