"""An API world for the role routes: real sessions and the real assignment-backed role source."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Services, Settings, create_app
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.rbac import Assignment, AssignmentScope, RbacRoleSource, role_content_hash

from ..core.harness import (
    API,
    BIG_QUOTA,
    BOOTSTRAP_ENV,
    BOOTSTRAP_REF,
    OTHER_TENANT,
    ROOT_LOGIN,
    ROOT_PASSWORD,
    TENANT,
    USER_PASSWORD,
    Person,
)

__all__ = ["OTHER_TENANT", "TENANT", "Person", "RbacApp"]

TENANT_HEADER = "X-Cyberrange-Tenant"


def settings(**over: Any) -> Settings:
    return Settings(
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1), max_failed_attempts=3),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant=TENANT, password_ref=BOOTSTRAP_REF
        ),
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
        job_executor="inline",
        **over,
    )


@dataclass
class RbacApp:
    client: TestClient
    services: Services
    clock: FixedClock
    people: dict[str, Person] = field(default_factory=dict)
    seeded: int = 0

    @property
    def source(self) -> RbacRoleSource:
        source = self.services.role_source
        assert isinstance(source, RbacRoleSource)
        return source

    def call(
        self,
        method: str,
        path: str,
        who: Person | None = None,
        *,
        tenant: str | None = None,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged = dict(headers or {})
        if who is not None:
            merged.update(who.headers())
        if tenant is not None:
            merged[TENANT_HEADER] = tenant
        return self.client.request(method, f"{API}{path}", headers=merged, **kwargs)

    def get(self, path: str, who: Person | None = None, **kw: Any) -> Any:
        return self.call("GET", path, who, **kw)

    def post(self, path: str, who: Person | None = None, body: Any = None, **kw: Any) -> Any:
        if body is not None:
            kw["json"] = body
        return self.call("POST", path, who, **kw)

    def put(self, path: str, who: Person | None = None, body: Any = None, **kw: Any) -> Any:
        return self.call("PUT", path, who, json=body, **kw)

    def patch(self, path: str, who: Person | None = None, body: Any = None, **kw: Any) -> Any:
        return self.call("PATCH", path, who, json=body, **kw)

    def delete(self, path: str, who: Person | None = None, **kw: Any) -> Any:
        return self.call("DELETE", path, who, **kw)

    def sign_in(self, login: str, password: str) -> Person:
        response = self.post(
            "/auth/sign-in", None, {"login": login, "password": password, "delivery": "bearer"}
        )
        assert response.status_code == 200, response.text
        body = response.json()
        person = Person(login, body["user"]["id"], body["token"], TENANT)
        self.people[login] = person
        return person

    def invite(self, admin: Person, login: str, *tenants: str) -> Person:
        """Invite (platform scope when tenants are named), accept and sign in. No roles."""
        body: dict[str, Any] = {"login": login, "display_name": login.title()}
        params = None
        if tenants:
            body["tenants"] = list(tenants)
            params = {"scope": "platform"}
        created = self.post("/users", admin, body, params=params)
        assert created.status_code == 201, created.text
        token = created.json()["invitation"]["token"]
        accepted = self.post(
            "/auth/accept-invitation", None, {"token": token, "password": USER_PASSWORD}
        )
        assert accepted.status_code == 200, accepted.text
        person = self.sign_in(login, USER_PASSWORD)
        person.tenant = tenants[0] if tenants else admin.tenant
        return person

    def seed(
        self,
        person: Person,
        role: str,
        scope: AssignmentScope = AssignmentScope.TENANT,
        tenant: str | None = TENANT,
    ) -> Assignment:
        """Assign without the guards (what a deployment's bootstrap does)."""
        self.seeded += 1
        assignment = Assignment(
            id=f"rol_seed{self.seeded}",
            user_id=person.id,
            role=role,
            scope=scope,
            tenant=None if scope is AssignmentScope.PLATFORM else tenant,
            role_hash=role_content_hash(role, None, ()),
            created_by="seed",
            created_at=DEFAULT_EPOCH,
        )
        self.source.store.add_assignment(assignment)
        return assignment

    def make_role(
        self, who: Person, role: str, permissions: list[str], **query: str
    ) -> dict[str, Any]:
        response = self.post(
            "/rbac/roles",
            who,
            {"id": role, "permissions": permissions},
            params=query or None,
        )
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def assign(self, who: Person, target: Person, role: str, **body: Any) -> dict[str, Any]:
        response = self.post("/rbac/assignments", who, {"user_id": target.id, "role": role, **body})
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def audit_events(self, prefix: str = "rbac.") -> list[Any]:
        return [r.event for r in self.services.audit.records() if r.event.action.startswith(prefix)]


MakeApp = Callable[..., RbacApp]


@pytest.fixture
def make_rbac_app(tmp_path: Any) -> Iterator[MakeApp]:
    made: list[RbacApp] = []

    def factory(**over: Any) -> RbacApp:
        clock = FixedClock(DEFAULT_EPOCH)
        app = create_app(
            over.pop("settings", settings()),
            clock=clock,
            ids=over.pop("ids", None) or SequentialIdFactory(),
            environ=BOOTSTRAP_ENV,
        )
        client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
        built = RbacApp(client, app.state.services, clock)
        built.sign_in(ROOT_LOGIN, ROOT_PASSWORD)
        made.append(built)
        return built

    yield factory
    for built in made:
        built.client.close()
        built.services.close()


@pytest.fixture
def rapp(make_rbac_app: MakeApp) -> RbacApp:
    return make_rbac_app()


@pytest.fixture
def root(rapp: RbacApp) -> Person:
    return rapp.people[ROOT_LOGIN]
