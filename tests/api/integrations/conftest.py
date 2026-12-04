"""Harness for the integration routes: two tenants, people with different rights, a marker
secret provisioned the way an operator does, and a scheduler driven by the app's clock."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from cyberrange.connections import EnvSecretStore
from cyberrange.integrations import HealthScheduler

from ..core.harness import (  # noqa: F401  (fixtures)
    OTHER_TENANT,
    Person,
    SessionApp,
    make_session_app,
    root,
    sapp,
)

MARKER = "hunter2-MARKER-9f3a"
REF = "secret://tenants/acme/vcenter"
VAR = "CR_SECRET_TENANTS_ACME_VCENTER_PASSWORD"


@dataclass
class Cast:
    app: SessionApp
    root: Person
    admin: Person
    user: Person
    viewer: Person
    admin_b: Person
    user_b: Person
    scheduler: HealthScheduler

    def connection(self, name: str = "sim", who: Person | None = None, **settings: Any) -> str:
        response = self.app.post(
            "/connections",
            who or self.admin,
            {"name": name, "connection_type": "simulated", "settings": settings},
        )
        assert response.status_code == 201, response.text
        return str(response.json()["id"])

    def set_mode(self, connection_id: str, mode: str) -> None:
        response = self.app.patch(
            f"/connections/{connection_id}", self.admin, {"settings": {"simulate": mode}}
        )
        assert response.status_code == 200, response.text

    def tick(self, times: int = 1, seconds: float = 61) -> None:
        for _ in range(times):
            self.scheduler.tick()
            self.app.clock.advance(seconds)


@pytest.fixture
def cast(sapp: SessionApp, root: Person) -> Cast:  # noqa: F811
    sapp.services.connections.secrets = EnvSecretStore({VAR: MARKER})
    return Cast(
        app=sapp,
        root=root,
        admin=sapp.invite(root, "tadmin", "tenant_admin"),
        user=sapp.invite(root, "trainer", "trainer"),
        viewer=sapp.invite(root, "viewer", "viewer"),
        admin_b=sapp.invite(
            root, "badmin", "tenant_admin", tenants=[OTHER_TENANT], scope="platform"
        ),
        user_b=sapp.invite(root, "btrainer", "trainer", tenants=[OTHER_TENANT], scope="platform"),
        scheduler=HealthScheduler(sapp.services.integration_health),
    )
