"""Harness for the connection routes: the session-authenticated app, people of two tenants with
different rights, and a marker secret provisioned the way an operator does (the environment)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from cyberrange.connections import EnvSecretStore

from ..core.harness import (  # noqa: F401  (fixtures)
    OTHER_TENANT,
    TENANT,
    Person,
    SessionApp,
    make_session_app,
    root,
    sapp,
)

MARKER = "hunter2-MARKER-9f3a"
REF = "secret://tenants/acme/vcenter"
VAR = "CR_SECRET_TENANTS_ACME_VCENTER_PASSWORD"
VAR_V2 = "CR_SECRET_TENANTS_ACME_VCENTER_V2_PASSWORD"
MARKER_V2 = "second-MARKER-77c1"

VCENTER: dict[str, Any] = {
    "name": "Lab vCenter",
    "connection_type": "vcenter",
    "endpoint": "vc1.lab.example:443",
    "settings": {"username": "svc-cyberrange"},
    "credential_ref": REF,
}


@dataclass
class Cast:
    app: SessionApp
    root: Person
    admin: Person
    """tenant_admin of acme: manages."""
    user: Person
    """trainer of acme: uses only."""
    viewer: Person
    """viewer of acme: neither."""
    admin_b: Person
    user_b: Person
    env: dict[str, str]

    def create(self, body: dict[str, Any] | None = None, who: Person | None = None) -> Any:
        return self.app.post("/connections", who or self.admin, body or VCENTER)

    def make(self, body: dict[str, Any] | None = None, who: Person | None = None) -> str:
        response = self.create(body, who)
        assert response.status_code == 201, response.text
        return str(response.json()["id"])


@pytest.fixture
def cast(sapp: SessionApp, root: Person) -> Cast:  # noqa: F811
    env = {VAR: MARKER, VAR_V2: MARKER_V2}
    sapp.services.connections.secrets = EnvSecretStore(env)  # the operator's environment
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
        env=env,
    )
