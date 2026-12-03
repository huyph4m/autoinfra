"""A session-authenticated app for the T45 suites (real sign-in, no test-header identity)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Services, Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams

TENANT = "acme"
OTHER_TENANT = "globex"
ROOT_LOGIN = "root"
ROOT_PASSWORD = "Correct-Horse-9-Battery"
USER_PASSWORD = "Another-Strong-Pass-7"
BOOTSTRAP_REF = "secret://bootstrap/platform-admin"
BOOTSTRAP_ENV = {"CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": ROOT_PASSWORD}
BIG_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}
API = "/api/v1"


@dataclass
class Person:
    """A user the harness created through the API and signed in with a bearer token."""

    login: str
    id: str
    token: str
    tenant: str

    def headers(self, **extra: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", **extra}


@dataclass
class SessionApp:
    client: TestClient
    services: Services
    clock: FixedClock
    roles: StaticRoleSource
    people: dict[str, Person] = field(default_factory=dict)

    # ------------------------------------------------------------------ raw calls

    def call(
        self,
        method: str,
        path: str,
        who: Person | None = None,
        *,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged = dict(headers or {})
        if who is not None:
            merged.update(who.headers())
        return self.client.request(method, f"{API}{path}", headers=merged, **kwargs)

    def get(self, path: str, who: Person | None = None, **kw: Any) -> Any:
        return self.call("GET", path, who, **kw)

    def post(self, path: str, who: Person | None = None, body: Any = None, **kw: Any) -> Any:
        if body is not None:
            kw["json"] = body
        return self.call("POST", path, who, **kw)

    def patch(self, path: str, who: Person | None = None, body: Any = None, **kw: Any) -> Any:
        return self.call("PATCH", path, who, json=body, **kw)

    def delete(self, path: str, who: Person | None = None, **kw: Any) -> Any:
        return self.call("DELETE", path, who, **kw)

    # -------------------------------------------------------------------- people

    def sign_in(self, login: str, password: str, delivery: str = "bearer") -> Any:
        return self.post(
            "/auth/sign-in", None, {"login": login, "password": password, "delivery": delivery}
        )

    def person(self, login: str, password: str, tenant: str) -> Person:
        response = self.sign_in(login, password)
        assert response.status_code == 200, response.text
        body = response.json()
        person = Person(login, body["user"]["id"], body["token"], tenant)
        self.people[login] = person
        return person

    def invite(
        self,
        admin: Person,
        login: str,
        *roles: str,
        tenants: list[str] | None = None,
        scope: str | None = None,
        platform_admin: bool = False,
    ) -> Person:
        """Invite ``login`` through the API, accept the invitation, assign ``roles`` and sign in."""
        body: dict[str, Any] = {"login": login, "display_name": login.title()}
        if tenants is not None:
            body["tenants"] = tenants
        if platform_admin:
            body["platform_admin"] = True
        params = {"scope": scope} if scope else None
        created = self.post("/users", admin, body, params=params)
        assert created.status_code == 201, created.text
        token = created.json()["invitation"]["token"]
        accepted = self.post(
            "/auth/accept-invitation", None, {"token": token, "password": USER_PASSWORD}
        )
        assert accepted.status_code == 200, accepted.text
        if roles:
            self.roles.assign(login, *roles)
        tenant = (tenants or [admin.tenant])[0]
        return self.person(login, USER_PASSWORD, tenant)


MakeApp = Callable[..., SessionApp]


@pytest.fixture
def make_session_app(tmp_path: Any) -> Iterator[MakeApp]:
    made: list[SessionApp] = []

    def factory(*, base_url: str = "https://testserver", **overrides: Any) -> SessionApp:
        clock = FixedClock(DEFAULT_EPOCH)
        roles = StaticRoleSource()
        settings = overrides.pop(
            "settings",
            Settings(
                identity_config=IdentityConfig(
                    scrypt=ScryptParams(n=16, r=1, p=1), max_failed_attempts=3
                ),
                bootstrap_admin=BootstrapAdminSettings(
                    login=ROOT_LOGIN, tenant=TENANT, password_ref=BOOTSTRAP_REF
                ),
                tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
                job_executor="inline",
            ),
        )
        app = create_app(
            settings,
            clock=clock,
            ids=SequentialIdFactory(),
            role_source=roles,
            environ=BOOTSTRAP_ENV,
            **overrides,
        )
        client = TestClient(app, base_url=base_url, raise_server_exceptions=False)
        built = SessionApp(client, app.state.services, clock, roles)
        built.person(ROOT_LOGIN, ROOT_PASSWORD, TENANT)
        made.append(built)
        return built

    yield factory
    for built in made:
        built.client.close()
        built.services.close()


@pytest.fixture
def sapp(make_session_app: MakeApp) -> SessionApp:
    return make_session_app()


@pytest.fixture
def root(sapp: SessionApp) -> Person:
    return sapp.people[ROOT_LOGIN]
