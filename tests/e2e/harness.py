"""Shared harness for the end-to-end scenario tests (task T18).

A *world* is the real API composition root (``create_app`` over ``build_services``) with a
fixed clock, sequential IDs, the non-production header identity provider and the inline job
executor, so every scenario drives the same code paths production does, deterministically.
Everything beneath the adapters is simulated (the mock provider, or the in-memory fake
vCenter); nothing here touches real infrastructure.

``assert_clean_world`` is the end-of-test check every scenario ends with (T18 acceptance 2):
no provider-owned resource, no live allocation, no live access grant or open session, no
held reservation or non-terminal range, and a verifying audit chain.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from cyberrange.api import Services, Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    RangeState,
    Role,
    SequentialIdFactory,
)
from cyberrange.inventory import ReservationState, sample_inventory

TENANT = "tenant-a"
BIG_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}


@dataclass(frozen=True)
class Who:
    """A test identity, sent as the non-production ``X-Test-*`` headers."""

    id: str
    roles: tuple[Role, ...]
    tenant: str = TENANT

    def headers(self) -> dict[str, str]:
        return {
            "X-Test-Principal": self.id,
            "X-Test-Tenant": self.tenant,
            "X-Test-Roles": ",".join(r.value for r in self.roles),
        }


AUTHOR = Who("author-1", (Role.TEMPLATE_OWNER, Role.TRAINER))
TRAINER = Who("trainer-1", (Role.TRAINER,))
OPERATOR = Who("operator-1", (Role.RANGE_OPERATOR,))
ADMIN = Who("admin-1", (Role.TENANT_ADMIN,))
AUDITOR = Who("auditor-1", (Role.AUDITOR,))
TRAINEE = Who("trainee-1", (Role.TRAINEE,))
SEC_APPROVER = Who("sec-1", (Role.SECURITY_APPROVER,))
NET_APPROVER = Who("net-1", (Role.NETWORK_APPROVER,))
OTHER_TENANT_ADMIN = Who("admin-b", (Role.TENANT_ADMIN, Role.AUDITOR), "tenant-b")


class Api:
    """A ``TestClient`` that sends the identity headers of a :class:`Who`."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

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

    def delete(self, path: str, who: Who | None = None, **kw: Any) -> Any:
        return self.call("DELETE", path, who, **kw)

    def job(self, response: Any, who: Who) -> dict[str, Any]:
        """The finished job of a 202 response (the inline executor finishes it in-request)."""
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        fetched = self.get(f"/jobs/{job_id}", who)
        assert fetched.status_code == 200, fetched.text
        job = fetched.json()
        assert job["status"] in ("succeeded", "failed"), job
        return job


@dataclass
class World:
    api: Api
    services: Services
    clock: FixedClock
    site: str
    shared_before: tuple[Any, ...]
    """The site's unowned infrastructure rows when the world was built (the ESXi fake's
    templates and VDS): teardown must leave exactly these."""

    def provider_owned(self) -> list[Any]:
        return [r for r in self.services.provider.inventory() if r.reservation_id is not None]


def esxi_inventory_file(tmp_path: Path) -> Path:
    path = tmp_path / "inventory-esxi.yaml"
    path.write_text(yaml.safe_dump(sample_inventory("esxi").to_data()), encoding="utf-8")
    return path


def esxi_settings(tmp_path: Path) -> Settings:
    return Settings(
        job_executor="inline",
        inventory_file=esxi_inventory_file(tmp_path),
        tenant_quotas={TENANT: BIG_QUOTA},
    )


@contextmanager
def world(tmp_path: Path, *, esxi: bool = False, **overrides: Any) -> Iterator[World]:
    """Build a world, yield it, and close it. ``overrides`` go to ``build_services`` (``keys``,
    ``signer``, ``tick_hook``...). Use as a context manager in each test."""
    clock = FixedClock(DEFAULT_EPOCH)
    settings = (
        esxi_settings(tmp_path)
        if esxi
        else Settings(job_executor="inline", tenant_quotas={TENANT: BIG_QUOTA})
    )
    app = create_app(
        settings,
        clock=clock,
        ids=SequentialIdFactory(),
        identity_provider=TestHeaderIdentityProvider(),
        **overrides,
    )
    services: Services = app.state.services
    for inv_site in services.inventory.sites:
        for who in (AUTHOR, OPERATOR, ADMIN, TRAINER, SEC_APPROVER, NET_APPROVER):
            services.ipam.assign_user_ranges_from_site(
                actor="e2e-bootstrap",
                tenant=who.tenant,
                user=who.id,
                site=inv_site,
                tags=("e2e",),
            )
    site = next(iter(services.sites))
    shared = tuple(services.provider.inventory())
    with TestClient(app, raise_server_exceptions=False) as client:
        try:
            yield World(Api(client), services, clock, site, shared)
        finally:
            services.close()


# ------------------------------------------------------------------------------ builders


def window(*, days: int = 1, hours: int = 4) -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(days=days)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=hours)).isoformat()}


def approved_revision(
    w: World, template: str = "inline-dut", who: Who = AUTHOR, **variables: Any
) -> dict[str, Any]:
    """Instantiate a template, submit it, and approve the revision (all through the API)."""
    inst = w.api.post(f"/catalog/templates/{template}/instantiate", who, {"variables": variables})
    assert inst.status_code == 200, inst.text
    created = w.api.post(
        "/topologies", who, {"topology": inst.json()["topology"], "comment": "e2e"}
    )
    assert created.status_code == 201, created.text
    approved = w.api.post(f"/revisions/{created.json()['id']}/approve", who, {"comment": "ok"})
    assert approved.status_code == 200, approved.text
    return approved.json()


def held_reservation(
    w: World, revision_id: str, *, who: Who = TRAINER, days: int = 1
) -> dict[str, Any]:
    created = w.api.post(
        "/reservations", who, {"revision_id": revision_id, "window": window(days=days)}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    approved = w.api.post(f"/reservations/{body['id']}/approve", OPERATOR)
    assert approved.status_code == 200, approved.text
    return approved.json()


def provision(w: World, reservation_id: str, who: Who = TRAINER) -> dict[str, Any]:
    return w.api.job(w.api.post("/ranges", who, {"reservation_id": reservation_id}), who)


def teardown(w: World, range_id: str, who: Who = TRAINER) -> dict[str, Any]:
    return w.api.job(w.api.post(f"/ranges/{range_id}/teardown", who, {}), who)


def approve_run(w: World, run: dict[str, Any]) -> dict[str, Any]:
    for role_name in run["approval_required_roles"]:
        approver = Who(f"approver-{role_name}", (Role(role_name),))
        done = w.api.post(
            f"/runs/{run['id']}/approve",
            approver,
            {"role": role_name, "manifest_hash": run["manifest_hash"]},
        )
        assert done.status_code == 200, done.text
        run = done.json()
    return run


def run_to_completion(
    w: World, range_id: str, plan_id: str, *, seed: int = 7, who: Who = TRAINER
) -> dict[str, Any]:
    """Request, approve and start a run; returns the final run view."""
    requested = w.api.post(
        "/runs", who, {"stimulus_plan_id": plan_id, "range_id": range_id, "seed": seed}
    )
    assert requested.status_code == 201, requested.text
    run = approve_run(w, requested.json())
    job = w.api.job(w.api.post(f"/runs/{run['id']}/start", who), who)
    assert job["status"] == "succeeded", job
    return w.api.get(f"/runs/{run['id']}", who).json()


def resolve(w: World, reservation_id: str, case: str = "tcs_ipsBaselineHttp") -> dict[str, Any]:
    response = w.api.post(f"/testcases/{case}/resolve", TRAINER, {"reservation_id": reservation_id})
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------------------ the end check


def assert_clean_world(w: World) -> None:
    """T18 acceptance 2: after the scenario nothing is left, and the audit chain verifies."""
    s = w.services
    assert w.provider_owned() == [], "provider inventory still holds range-owned resources"
    assert tuple(s.provider.inventory()) == w.shared_before, "shared infrastructure changed"
    assert s.allocations.list() == (), "live allocations remain"
    assert s.reservations.list(state=ReservationState.HELD) == (), "a reservation is still held"
    for record in s.reservations.list():
        assert s.access.active_grants(record.id) == (), f"live access grant in {record.id}"
        assert s.access.active_sessions(record.id) == (), f"open session in {record.id}"
    for rng in s.workflow_store.list_ranges():
        state = s.lifecycle.range_state(rng.id)
        assert state in (RangeState.ARCHIVED, RangeState.DRAFT), (rng.id, state)
    verification = s.audit.verify_chain()
    assert verification.ok, verification
    assert verification.checked > 0
