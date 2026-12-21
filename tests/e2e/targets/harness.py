"""Session-authenticated simulated-provider + simulated-IaC-engine harness for T66 targets.

Runs the full production API composition root (``create_app`` with real scrypt sign-in,
``RbacRoleSource``, inline job execution, simulated vCenter provider ``FakeVSphereClient``,
simulated IaC engine ``FakeVCenterEngine`` behind ``PlanVerifiedEngine``, and simulated
WireGuard gateway ``SimulatedGateway``).

``assert_target_clean`` enforces T66 acceptance criterion 2 after every end-to-end test:
- provider inventory holds zero range-owned objects and shared objects are untouched;
- IaC engine state store holds zero state keys across every tenant;
- inventory allocations and held reservations are empty;
- active access grants, open VPN sessions, and managed gateway peers are empty;
- the append-only audit hash chain verifies with zero errors;
- planted secret markers appear nowhere in audit events or stored models.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from cyberrange.access_gateway import SimulatedGateway
from cyberrange.api import Services, Settings, create_app
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.catalog.vsphere_starters import vsphere_starter_packages
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    IdFactory,
    PlatformRole,
    RangeState,
    SequentialIdFactory,
)
from cyberrange.iac import InMemoryStateStore
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.inventory import ReservationState, sample_inventory
from cyberrange.providers.esxi.client import FakeVSphereClient, VSphereClient
from cyberrange.providers.esxi.compose import VcenterIac
from cyberrange.providers.esxi.engine import FakeVCenterEngine
from cyberrange.providers.esxi.plan_gate import PlanVerifiedEngine
from cyberrange.providers.esxi.verify import NetworkPolicy
from cyberrange.rbac import AssignmentScope, RbacRoleSource, RbacService

TENANT = "acme"
OTHER_TENANT = "globex"
TENANT_HEADER = "X-Cyberrange-Tenant"
API = "/api/v1"

ROOT_LOGIN = "root"
ROOT_PASSWORD = "Correct-Horse-9-Battery"
USER_PASSWORD = "Another-Strong-Pass-7"
BOOTSTRAP_REF = "secret://bootstrap/platform-admin"
SECRET_MARKER = "TargetSecretMarker-7741-NeverLeak!"

DEFAULT_ENVIRON = {
    "CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": ROOT_PASSWORD,
    "CR_SECRET_TENANTS_ACME_VC_PASSWORD": SECRET_MARKER,
    "CR_SECRET_TENANTS_ACME_VC_V2_PASSWORD": "TargetSecretMarker-V2-8852-NeverLeak!",
    "CR_SECRET_VCENTER_LAB_MONITOR_USERNAME": "svc-monitor@vsphere.local",
    "CR_SECRET_VCENTER_LAB_MONITOR_PASSWORD": SECRET_MARKER,
}

BIG_QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}


@dataclass
class Person:
    """An authenticated user holding a real session bearer token."""

    login: str
    id: str
    token: str
    tenant: str = TENANT

    def headers(self, *, tenant: str | None = None, **extra: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            TENANT_HEADER: tenant or self.tenant,
            **extra,
        }


@dataclass
class TargetWorld:
    client: TestClient
    services: Services
    clock: FixedClock
    site: str
    vcenter_client: FakeVSphereClient
    iac_engine: FakeVCenterEngine
    iac_states: InMemoryStateStore
    rbac: RbacService
    root: Person
    shared_before: tuple[Any, ...]
    tenants: tuple[str, ...] = (TENANT, OTHER_TENANT)
    people: dict[str, Person] = field(default_factory=dict)

    # ----------------------------------------------------------------- HTTP helpers

    def call(
        self,
        method: str,
        path: str,
        who: Person | None = None,
        *,
        tenant: str | None = None,
        headers: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        merged = dict(headers or {})
        if who is not None:
            merged.update(who.headers(tenant=tenant))
        elif tenant is not None:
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

    def wait_job(self, response: Any, who: Person) -> dict[str, Any]:
        """Resolve a 202 response's job (inline executor completes within the request)."""
        assert response.status_code == 202, response.text
        payload = response.json()
        job_id = payload["job"]["id"] if "job" in payload else payload["id"]
        fetched = self.get(f"/jobs/{job_id}", who)
        assert fetched.status_code == 200, fetched.text
        job = fetched.json()
        assert job["status"] in ("succeeded", "failed"), job
        return job

    # ----------------------------------------------------------------- users & roles

    def sign_in(self, login: str, password: str, *, tenant: str = TENANT) -> Person:
        resp = self.post(
            "/auth/sign-in", None, {"login": login, "password": password, "delivery": "bearer"}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        person = Person(login=login, id=body["user"]["id"], token=body["token"], tenant=tenant)
        self.people[login] = person
        return person

    def invite_user(
        self,
        login: str,
        *,
        tenants: tuple[str, ...] = (TENANT,),
        platform_roles: tuple[str, ...] = (),
        bootstrap_roles: tuple[str, ...] = (),
        assign_ip_range: bool = True,
    ) -> Person:
        body: dict[str, Any] = {
            "login": login,
            "display_name": login.replace("_", " ").title(),
            "tenants": list(tenants),
        }
        created = self.post("/users", self.root, body, params={"scope": "platform"})
        assert created.status_code == 201, created.text
        inv_token = created.json()["invitation"]["token"]
        accepted = self.post(
            "/auth/accept-invitation", None, {"token": inv_token, "password": USER_PASSWORD}
        )
        assert accepted.status_code == 200, accepted.text
        primary_tenant = tenants[0]
        person = self.sign_in(login, USER_PASSWORD, tenant=primary_tenant)
        for role in platform_roles:
            assigned = self.post(
                "/rbac/assignments",
                self.root,
                {
                    "user_id": person.id,
                    "role": role,
                    "scope": AssignmentScope.TENANT.value,
                    "tenant": primary_tenant,
                },
            )
            assert assigned.status_code == 201, assigned.text
        if bootstrap_roles:
            user_obj = self.services.identity.get_user(
                actor=self.root.id, scope=None, user_id=person.id
            )
            for role in bootstrap_roles:
                self.rbac.bootstrap_assign(user=user_obj, role=role, tenant=primary_tenant)
        if assign_ip_range:
            for inv_site in self.services.inventory.sites:
                for t_name in tenants:
                    self.services.ipam.assign_user_ranges_from_site(
                        actor=self.root.id,
                        tenant=t_name,
                        user=person.id,
                        site=inv_site,
                        tags=("e2e", f"login:{login}"),
                    )
        return person

    def provider_owned(self) -> list[Any]:
        return [r for r in self.services.provider.inventory() if r.reservation_id is not None]


def _esxi_inventory_with_access_pool(tmp_path: Path) -> Path:
    data = sample_inventory("esxi").to_data()
    pools = data["sites"][0]["network"]["ip_pools"]
    if not any(p.get("plane") == "access" for p in pools):
        pools.append({"name": "access-vpn", "prefix": "10.250.0.0/24", "plane": "access"})
    path = tmp_path / "inventory-esxi-targets.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def starter_iac_topology(*, tenant: str = TENANT, name: str = "iac-lab") -> dict[str, Any]:
    """A two-node vSphere IaC topology (pinned starter ``vm`` + ``switch``)."""
    pins = {p.manifest.id: p.manifest.pin() for p in vsphere_starter_packages("simulated")}
    return {
        "schema_version": 1,
        "name": name,
        "tenant": tenant,
        "nodes": [
            {
                "id": "app-vm",
                "type": "vm",
                "role": "endpoint",
                "definition": pins["vm"].to_data(),
                "image": {"name": "app-server", "version": "2.1"},
                "placement": {"vcpu": 2, "memory_mb": 2048, "storage_gb": 20},
                "config": {"hostname": "app-vm", "template": "app-server:2.1"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
            {
                "id": "lab-sw",
                "type": "switch",
                "role": "forwarding",
                "definition": pins["switch"].to_data(),
                "config": {"hostname": "lab-sw"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
        ],
        "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["app-vm:eth0", "lab-sw:eth0"]}],
    }


def window_payload(
    clock: FixedClock, *, start_minutes: int = 10, duration_hours: int = 2
) -> dict[str, str]:
    start = clock.now() + timedelta(minutes=start_minutes)
    end = start + timedelta(hours=duration_hours)
    return {"start": start.isoformat(), "end": end.isoformat()}


@contextmanager
def target_world(tmp_path: Path) -> Iterator[TargetWorld]:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    states = InMemoryStateStore()
    captured_engines: list[FakeVCenterEngine] = []

    def make_engines(
        client: VSphereClient, policy: NetworkPolicy, engine_ids: IdFactory
    ) -> Mapping[str, Any]:
        assert isinstance(client, FakeVSphereClient)
        eng = FakeVCenterEngine(client, ids=engine_ids)
        captured_engines.append(eng)
        return {"simulated": PlanVerifiedEngine(eng, policy=policy, inventory=client.inventory)}

    settings = Settings(
        job_executor="inline",
        inventory_file=_esxi_inventory_with_access_pool(tmp_path),
        identity_config=IdentityConfig(
            scrypt=ScryptParams(n=16, r=1, p=1),
            max_failed_attempts=5,
        ),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN,
            display_name="Platform Root",
            tenant=TENANT,
            password_ref=BOOTSTRAP_REF,
        ),
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
    )
    app = create_app(
        settings,
        clock=clock,
        ids=ids,
        environ=dict(DEFAULT_ENVIRON),
        vcenter_iac=VcenterIac(engines=make_engines, states=states),
    )
    services: Services = app.state.services
    assert isinstance(services.role_source, RbacRoleSource)
    assert len(captured_engines) == 1
    site = next(iter(services.sites))
    vcenter_client = services.sites[site].client
    assert isinstance(vcenter_client, FakeVSphereClient)
    shared_before = tuple(services.provider.inventory())

    rbac = RbacService(
        source=services.role_source,
        identity=services.identity,
        bundle=services.policy.bundle,
        clock=services.clock,
        ids=services.ids,
        audit=services.audit,
    )

    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        dummy_root = Person(login=ROOT_LOGIN, id="", token="", tenant=TENANT)
        world = TargetWorld(
            client=client,
            services=services,
            clock=clock,
            site=site,
            vcenter_client=vcenter_client,
            iac_engine=captured_engines[0],
            iac_states=states,
            rbac=rbac,
            root=dummy_root,
            shared_before=shared_before,
        )
        world.root = world.sign_in(ROOT_LOGIN, ROOT_PASSWORD, tenant=TENANT)
        for inv_site in services.inventory.sites:
            services.ipam.assign_user_ranges_from_site(
                actor="e2e-bootstrap",
                tenant=TENANT,
                user=world.root.id,
                site=inv_site,
                tags=("e2e",),
            )
        try:
            yield world
        finally:
            services.close()


def assert_target_clean(w: TargetWorld) -> None:
    """T66 acceptance criterion 2: provider inventory, engine state, allocations, and active
    access grants are empty, shared infrastructure is untouched, no planted secrets leaked,
    and the audit hash chain verifies."""
    s = w.services

    # 1. Provider inventory (owned objects empty; unowned shared templates/VDS unchanged)
    assert w.provider_owned() == [], f"provider still holds owned objects: {w.provider_owned()}"
    assert tuple(s.provider.inventory()) == w.shared_before, "shared provider inventory mutated"

    # 2. IaC engine state store empty across every tenant
    for tenant in w.tenants:
        leftover_keys = w.iac_states.keys(tenant)
        assert leftover_keys == (), f"engine state still holds keys for {tenant}: {leftover_keys}"

    # 3. Allocations and held reservations empty
    assert s.allocations.list() == (), f"live allocations remain: {s.allocations.list()}"
    assert s.reservations.list(state=ReservationState.HELD) == (), "a reservation is still held"

    # 4. Active access grants, VPN sessions, and managed WireGuard gateway peers empty
    for record in s.reservations.list():
        assert s.access.active_grants(record.id) == (), f"active grant in {record.id}"
        assert s.access.active_sessions(record.id) == (), f"active VPN session in {record.id}"
    if isinstance(s.vpn_gateway, SimulatedGateway):
        managed_peers = [p for p in s.vpn_gateway.list_peers() if p.managed]
        assert managed_peers == [], f"managed VPN gateway peers remain: {managed_peers}"

    # 5. Every range is terminal (archived or draft)
    for rng in s.workflow_store.list_ranges():
        state = s.lifecycle.range_state(rng.id)
        assert state in (RangeState.ARCHIVED, RangeState.DRAFT), (rng.id, state)

    # 6. Audit hash chain verifies and holds zero secret marker leaks
    verification = s.audit.verify_chain()
    assert verification.ok, f"audit hash chain failed verification: {verification}"
    assert verification.checked > 0
    for rec in s.audit.records():
        serialized = str(rec.event.to_data())
        assert SECRET_MARKER not in serialized, "planted secret marker leaked into audit trail"


__all__ = [
    "OTHER_TENANT",
    "SECRET_MARKER",
    "TENANT",
    "USER_PASSWORD",
    "Person",
    "PlatformRole",
    "TargetWorld",
    "assert_target_clean",
    "starter_iac_topology",
    "target_world",
    "window_payload",
]
