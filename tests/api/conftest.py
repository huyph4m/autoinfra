"""Harness for the API tests: an app over the real composition root with a fixed clock and
sequential IDs, a header-identity client, and builders for the common prerequisites."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Services, Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, Role, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams

FAST_IDENTITY = IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1))
"""Cheap scrypt for suites that build many apps (production cost is the default)."""

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
BIG_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}
JSON = "application/json"


@dataclass(frozen=True)
class Who:
    """A test identity (sent as the non-production ``X-Test-*`` headers)."""

    id: str
    roles: tuple[Role, ...]
    tenant: str = TENANT
    projects: tuple[str, ...] = ()

    def headers(self) -> dict[str, str]:
        out = {
            "X-Test-Principal": self.id,
            "X-Test-Tenant": self.tenant,
            "X-Test-Roles": ",".join(r.value for r in self.roles),
        }
        if self.projects:
            out["X-Test-Projects"] = ",".join(self.projects)
        return out


AUTHOR = Who("author-1", (Role.TEMPLATE_OWNER, Role.TRAINER))
TRAINER = Who("trainer-1", (Role.TRAINER,))
OPERATOR = Who("operator-1", (Role.RANGE_OPERATOR,))
ADMIN = Who("admin-1", (Role.TENANT_ADMIN,))
AUDITOR = Who("auditor-1", (Role.AUDITOR,))
TRAINEE = Who("trainee-1", (Role.TRAINEE,))
EVALUATOR = Who("evaluator-1", (Role.EVALUATOR,))
SEC_APPROVER = Who("sec-1", (Role.SECURITY_APPROVER,))
OTHER_ADMIN = Who("admin-b", (Role.TENANT_ADMIN, Role.RANGE_OPERATOR, Role.AUDITOR), OTHER_TENANT)
OTHER_TRAINER = Who("trainer-b", (Role.TRAINER, Role.TEMPLATE_OWNER), OTHER_TENANT)


class Api:
    """A ``TestClient`` that sends the identity headers of a :class:`Who`."""

    def __init__(self, client: TestClient, services: Services) -> None:
        self.client = client
        self.services = services

    def call(self, method: str, path: str, who: Who | None = None, **kwargs: Any) -> Any:
        headers = dict(kwargs.pop("headers", {}) or {})
        if who is not None:
            headers.update(who.headers())
        return self.client.request(method, f"/api/v1{path}", headers=headers, **kwargs)

    def get(self, path: str, who: Who | None = None, **kw: Any) -> Any:
        return self.call("GET", path, who, **kw)

    def post(self, path: str, who: Who | None = None, body: Any = None, **kw: Any) -> Any:
        if body is not None:
            kw["json"] = body
        return self.call("POST", path, who, **kw)

    def put(self, path: str, who: Who | None = None, body: Any = None, **kw: Any) -> Any:
        return self.call("PUT", path, who, json=body, **kw)

    def delete(self, path: str, who: Who | None = None, **kw: Any) -> Any:
        return self.call("DELETE", path, who, **kw)

    def wait_job(self, job_id: str, who: Who, timeout: float = 20.0) -> dict[str, Any]:
        """Poll a job until it leaves queued/running."""
        deadline = time.monotonic() + timeout
        while True:
            response = self.get(f"/jobs/{job_id}", who)
            assert response.status_code == 200, response.text
            job = response.json()
            if job["status"] in ("succeeded", "failed"):
                return job
            assert time.monotonic() < deadline, f"job {job_id} did not finish: {job}"
            time.sleep(0.01)

    def job_of(self, response: Any, who: Who) -> dict[str, Any]:
        assert response.status_code == 202, response.text
        assert response.headers["location"] == f"/api/v1/jobs/{response.json()['id']}"
        return self.wait_job(response.json()["id"], who)


@dataclass
class Env:
    api: Api
    services: Services
    clock: FixedClock
    created: list[Any] = field(default_factory=list)


MakeEnv = Callable[..., Env]


@pytest.fixture
def make_env(tmp_path: Any) -> Iterator[MakeEnv]:
    """Factory for isolated apps; every app is closed at teardown."""
    made: list[tuple[TestClient, Services]] = []

    def factory(**overrides: Any) -> Env:
        clock = FixedClock(DEFAULT_EPOCH)
        settings = overrides.pop(
            "settings",
            Settings(
                identity_config=FAST_IDENTITY,
                tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
            ),
        )
        app = create_app(
            settings,
            clock=clock,
            ids=SequentialIdFactory(),
            identity_provider=overrides.pop("identity_provider", TestHeaderIdentityProvider()),
            **overrides,
        )
        client = TestClient(app, raise_server_exceptions=False)
        services: Services = app.state.services
        if overrides.pop("seed_user_ip_ranges", True):
            for inv_site in services.inventory.sites:
                for who in (
                    AUTHOR,
                    TRAINER,
                    OPERATOR,
                    ADMIN,
                    EVALUATOR,
                    SEC_APPROVER,
                    OTHER_ADMIN,
                    OTHER_TRAINER,
                ):
                    services.ipam.assign_user_ranges_from_site(
                        actor="test-bootstrap",
                        tenant=who.tenant,
                        user=who.id,
                        site=inv_site,
                        tags=("seeded",),
                    )
        made.append((client, services))
        return Env(Api(client, services), services, clock)

    yield factory
    for client, services in made:
        client.close()
        services.close()


@pytest.fixture
def env(make_env: MakeEnv) -> Env:
    return make_env()


@pytest.fixture
def api(env: Env) -> Api:
    return env.api


# ------------------------------------------------------------------------------ builders


def window(env: Env | None = None, *, days: int = 1, hours: int = 4) -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(days=days)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=hours)).isoformat()}


def instantiate(api: Api, template: str = "inline-dut", who: Who = AUTHOR, **variables: Any) -> Any:
    response = api.post(f"/catalog/templates/{template}/instantiate", who, {"variables": variables})
    assert response.status_code == 200, response.text
    return response.json()["topology"]


def approved_revision(api: Api, template: str = "inline-dut", who: Who = AUTHOR) -> dict[str, Any]:
    document = instantiate(api, template, who)
    created = api.post("/topologies", who, {"topology": document, "comment": "test"})
    assert created.status_code == 201, created.text
    approved = api.post(f"/revisions/{created.json()['id']}/approve", who, {"comment": "ok"})
    assert approved.status_code == 200, approved.text
    return approved.json()


def reservation(
    api: Api,
    revision_id: str,
    env: Env,
    who: Who = TRAINER,
    approve: bool = True,
    approver: Who = OPERATOR,
    days: int = 1,
) -> dict[str, Any]:
    created = api.post(
        "/reservations", who, {"revision_id": revision_id, "window": window(env, days=days)}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    if approve:
        approved = api.post(f"/reservations/{body['id']}/approve", approver)
        assert approved.status_code == 200, approved.text
        body = approved.json()
    return body


def active_range(
    api: Api,
    env: Env,
    template: str = "inline-dut",
    owner: Who = TRAINER,
    author: Who = AUTHOR,
    approver: Who = OPERATOR,
    days: int = 1,
):
    """revision -> approved reservation -> provisioned (active) range; returns the pieces."""
    revision = approved_revision(api, template, author)
    held = reservation(api, revision["id"], env, owner, approver=approver, days=days)
    submitted = api.post("/ranges", owner, {"reservation_id": held["id"]})
    job = api.job_of(submitted, owner)
    assert job["status"] == "succeeded", job
    assert job["result"]["state"] == "active", job
    return revision, held, job["result"]["range_id"]


@dataclass
class World:
    """One tenant-a world with every kind of resource the routes name."""

    env: Env
    ids: dict[str, str]
    document: dict[str, Any]

    @property
    def api(self) -> Api:
        return self.env.api

    @property
    def services(self) -> Services:
        return self.env.services


def finish_run(api: Api, env: Env, range_id: str, plan_id: str, *, seed: int = 7) -> dict[str, Any]:
    """Request, approve and start a run, polled to completion; returns the final run view."""
    requested = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": plan_id, "range_id": range_id, "seed": seed}
    )
    assert requested.status_code == 201, requested.text
    run = requested.json()
    run = approve_run(api, run)
    job = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert job["status"] == "succeeded", job
    return api.get(f"/runs/{run['id']}", TRAINER).json()


def approve_run(api: Api, run: dict[str, Any]) -> dict[str, Any]:
    for role_name in run["approval_required_roles"]:
        approver = Who(f"approver-{role_name}", (Role(role_name),))
        done = api.post(
            f"/runs/{run['id']}/approve",
            approver,
            {"role": role_name, "manifest_hash": run["manifest_hash"]},
        )
        assert done.status_code == 200, done.text
        run = done.json()
    return run


def resolve(api: Api, reservation_id: str, case: str = "tcs_ipsBaselineHttp") -> dict[str, Any]:
    response = api.post(f"/testcases/{case}/resolve", TRAINER, {"reservation_id": reservation_id})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def world(env: Env) -> World:
    api = env.api
    document = instantiate(api)
    revision, held, range_id = active_range(api, env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))  # the reservation window opens
    run = finish_run(api, env, range_id, plan["plan_id"])
    assert run["state"] == "closed"

    # a second reservation and range on the sandbox template, with the trainer's VPN grant
    sandbox_rev = approved_revision(api, "trainee-sandbox")
    sandbox = api.post(
        "/reservations",
        TRAINER,
        {"revision_id": sandbox_rev["id"], "window": window(env, days=2)},
    ).json()
    assert "id" in sandbox, sandbox
    api.post(f"/reservations/{sandbox['id']}/approve", OPERATOR)
    sandbox_job = api.job_of(
        api.post("/ranges", TRAINER, {"reservation_id": sandbox["id"]}), TRAINER
    )
    env.clock.set(DEFAULT_EPOCH + timedelta(days=2))  # the sandbox window opens
    grant = api.post(
        f"/reservations/{sandbox['id']}/access-grants",
        TRAINER,
        {"protocol": "wireguard", "targets": ["seg-1"]},
    )
    assert grant.status_code == 201, grant.text
    draft = api.post("/topologies", AUTHOR, {"topology": document}).json()
    job = api.post("/ranges", TRAINER, {"reservation_id": sandbox["id"]}).json()
    ids = {
        "revision": revision["id"],
        "topology": revision["topology_id"],
        "draft": draft["id"],
        "reservation": held["id"],
        "range": range_id,
        "plan": plan["plan_id"],
        "run": run["id"],
        "job": job["id"],
        "sandbox_reservation": sandbox["id"],
        "sandbox_range": sandbox_job["result"]["range_id"],
        "grant": grant.json()["id"],
        "component": api.get("/catalog/components", AUTHOR).json()["items"][0]["id"],
    }
    return World(env, ids, document)
