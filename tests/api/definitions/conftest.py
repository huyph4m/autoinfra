"""Harness for the definition routes: the real app, a header identity that can carry platform
and custom roles, and a permission map for the (not yet catalogued) definition permissions."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.testing import (
    TEST_PRINCIPAL_HEADER,
    TEST_ROLES_HEADER,
    TEST_TENANT_HEADER,
)
from cyberrange.audit import InMemoryAuditStore
from cyberrange.catalog import (
    PERMISSION_APPROVE,
    PERMISSION_MANAGE,
    DefinitionRegistry,
    InMemoryDefinitionStore,
    install_starters,
)
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    Principal,
    SequentialIdFactory,
    UnauthenticatedError,
)

TENANT = "tenant-a"
OTHER = "tenant-b"
MARKER = "hunter2-MARKER-9f3a"

PERMISSIONS = {
    "acme.definition_author": {PERMISSION_MANAGE},
    "acme.definition_approver": {PERMISSION_APPROVE},
}


class RoleHeaderIdentity:
    """NON-PRODUCTION test identity carrying any role names (built-in or custom)."""

    name = "test_roles"
    production_ready = False

    def authenticate(self, request: Request) -> Principal:
        h = request.headers
        if not (
            h.get(TEST_PRINCIPAL_HEADER) and h.get(TEST_TENANT_HEADER) and h.get(TEST_ROLES_HEADER)
        ):
            raise UnauthenticatedError("authentication is required", code="unauthenticated")
        return Principal(
            id=h[TEST_PRINCIPAL_HEADER],
            tenant=h[TEST_TENANT_HEADER],
            roles=tuple(r.strip() for r in h[TEST_ROLES_HEADER].split(",")),
        )

    def openapi_security(self) -> dict[str, Any] | None:
        return None


class TestPermissions:
    __test__ = False

    def holds(self, principal: Principal, permission: str) -> bool:
        return any(permission in PERMISSIONS.get(r, ()) for r in principal.roles)


@dataclass(frozen=True)
class Who:
    id: str
    roles: str
    tenant: str = TENANT

    def headers(self) -> dict[str, str]:
        return {
            TEST_PRINCIPAL_HEADER: self.id,
            TEST_TENANT_HEADER: self.tenant,
            TEST_ROLES_HEADER: self.roles,
        }


AUTHOR = Who("author-1", "viewer,acme.definition_author")
APPROVER = Who("approver-1", "viewer,acme.definition_approver")
READER = Who("reader-1", "viewer")
OTHER_AUTHOR = Who("author-9", "viewer,acme.definition_author", OTHER)
OTHER_APPROVER = Who("approver-9", "viewer,acme.definition_approver", OTHER)


class Api:
    def __init__(self, client: TestClient, registry: DefinitionRegistry) -> None:
        self.client = client
        self.registry = registry

    def call(self, method: str, path: str, who: Who | None = None, **kw: Any) -> Any:
        headers = dict(kw.pop("headers", {}) or {})
        if who is not None:
            headers.update(who.headers())
        return self.client.request(method, f"/api/v1/definitions{path}", headers=headers, **kw)

    def get(self, path: str, who: Who | None = None, **kw: Any) -> Any:
        return self.call("GET", path, who, **kw)

    def post(self, path: str, who: Who | None = None, body: Any = None, **kw: Any) -> Any:
        if body is not None:
            kw["json"] = body
        return self.call("POST", path, who, **kw)


@pytest.fixture
def api(tmp_path: Path) -> Iterator[Api]:
    app = create_app(
        Settings(job_executor="inline"),
        identity_provider=RoleHeaderIdentity(),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    services = app.state.services
    registry = DefinitionRegistry(
        store=InMemoryDefinitionStore(),
        clock=services.clock,
        ids=services.ids,
        # its own audit store: the app's registry already audited its starter installs
        audit=InMemoryAuditStore(),
        permissions=TestPermissions(),
    )
    install_starters(registry)
    app.state.definition_registry = registry
    with TestClient(app) as client:
        yield Api(client, registry)


def sample_manifest(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "acme-sensor",
        "version": "1.0.0",
        "display_name": "Acme sensor",
        "category": "security",
        "kind": "sensor",
        "description": "A sensor appliance for tests.",
        "ports": [{"id": "mgmt", "type": "management"}],
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string", "format": "hostname"}},
        },
        "engine": {"name": "simulated", "entry_point": "iac/main.sim.yaml"},
    }
    data.update(over)
    return data


SIM = "engine: simulated\noutputs:\n- management_address\n"


def register_body(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"manifest": sample_manifest(), "files": {"iac/main.sim.yaml": SIM}}
    body.update(over)
    return body
