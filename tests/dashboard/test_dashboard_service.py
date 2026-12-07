"""DashboardService acceptance criteria (1-7), caching, stream coalescing, and safety (T59)."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from cyberrange.access import AccessGrant
from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import SimulatedGateway
from cyberrange.api import Services, Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.connections import ConnectionScope
from cyberrange.dashboard import (
    DashboardConfig,
    DashboardPermissionError,
    DashboardScopeError,
    DashboardService,
)
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AuditEvent,
    AuditOutcome,
    FixedClock,
    HealthStatus,
    PlatformRole,
    Principal,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.identity import IdentityConfig, ScryptParams, UserStatus
from cyberrange.instances import ARCHIVED, LaunchRequest
from cyberrange.integrations.models import Observation
from cyberrange.inventory import ReservationState, peak_usage, sample_inventory
from cyberrange.scenarios import Caller
from cyberrange.workflow import ReconcileFinding, ReconciliationReport

ACME = "acme"
GLOBEX = "globex"
ROOT_LOGIN = "root"
ROOT_PASS = "Correct-Horse-9-Battery"
USER_PASS = "Another-Strong-Pass-7"
BOOT_REF = "secret://bootstrap/platform-admin"
BOOT_ENV = {"CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": ROOT_PASS}

ACME_QUOTA = {
    "vcpu": 5000,
    "memory_mb": 20_000_000,
    "storage_gb": 5_000_000,
    "physical_duts": 200,
    "generator_ports": 200,
    "licenses": 200,
    "access_grants": 500,
}
GLOBEX_QUOTA = {
    "vcpu": 300,
    "memory_mb": 1_000_000,
    "storage_gb": 200_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 25,
}


def make_principal(
    login: str,
    *roles: Role | PlatformRole | str,
    tenant: str = ACME,
    projects: tuple[str, ...] = (),
) -> Principal:
    return Principal(
        id=login,
        tenant=tenant,
        roles=tuple(r.value if hasattr(r, "value") else str(r) for r in roles),
        projects=projects,
    )


PLATFORM_ADMIN = make_principal(
    "usr_000001", PlatformRole.PLATFORM_ADMIN, Role.TENANT_ADMIN, tenant=ACME
)
ACME_ADMIN = make_principal(
    "usr_000002", Role.TENANT_ADMIN, Role.RANGE_OPERATOR, Role.AUDITOR, tenant=ACME
)
ACME_BOB = make_principal("usr_000003", Role.TEMPLATE_OWNER, Role.TRAINER, tenant=ACME)
ACME_AUDITOR = make_principal("auditor-a", Role.AUDITOR, tenant=ACME)
ACME_VIEWER = make_principal("viewer-a", PlatformRole.VIEWER, tenant=ACME)
ACME_TRAINEE = make_principal("trainee-a", Role.TRAINEE, tenant=ACME)
GLOBEX_ADMIN = make_principal(
    "usr_000004", Role.TENANT_ADMIN, Role.TEMPLATE_OWNER, Role.TRAINER, Role.AUDITOR, tenant=GLOBEX
)


def make_window(clock: FixedClock, *, start_hours: int = 1, hours: int = 4) -> TimeWindow:
    start = clock.now() + timedelta(hours=start_hours)
    return TimeWindow(start=start, end=start + timedelta(hours=hours))


@dataclass
class Harness:
    services: Services
    clock: FixedClock
    roles: StaticRoleSource

    @property
    def dashboard(self) -> DashboardService:
        return self.services.dashboard

    @property
    def gateway(self) -> SimulatedGateway:
        gw = self.services.vpn_gateway
        assert isinstance(gw, SimulatedGateway)
        return gw

    def create_user(
        self,
        login: str,
        *,
        tenant: str = ACME,
        sign_in: bool = True,
        password: str = USER_PASS,
    ) -> tuple[str, str | None]:
        existing = next(
            (u for u in self.services.identity._users.list_users() if u.login == login),
            None,
        )
        if existing is None:
            user, invited = self.services.identity.invite(
                actor=PLATFORM_ADMIN.id,
                scope=None,
                login=login,
                display_name=login.title(),
                email=f"{login}@example.test",
                tenants=(tenant,),
            )
            self.services.identity.accept_invitation(invited.token, password)
        else:
            user = existing
            if password != USER_PASS:
                reset = self.services.identity.reset_credentials(
                    actor=PLATFORM_ADMIN.id, scope=None, user_id=user.id
                )
                self.services.identity.complete_reset(reset.token, password)
        token: str | None = None
        if sign_in:
            outcome = self.services.identity.sign_in(login=login, password=password)
            token = outcome.token
        return user.id, token

    def approved_scenario(self, owner: Principal, *, title: str | None = None) -> str:
        caller = Caller.of(owner)
        made = self.services.scenarios.create_from_template(
            caller, template_id="inline-dut", title=title
        )
        self.services.scenarios.submit(caller, made.id)
        self.services.scenarios.approve(caller, made.id)
        return made.id

    def launch_instance(
        self,
        owner: Principal,
        scenario_id: str,
        *,
        win: TimeWindow | None = None,
        provision: bool = True,
    ) -> str:
        ticket = self.services.instances.launch(
            owner,
            LaunchRequest(scenario_id=scenario_id, window=win or make_window(self.clock)),
        )
        iid = ticket.instance.id
        if provision:
            res = self.services.instances.run_launch(owner.tenant, iid, actor=owner.id)
            assert res.state.value == "active", res.state
        return iid

    def issue_vpn(
        self,
        *,
        tenant: str,
        reservation_id: str,
        identity: str,
        pool: str,
        handshake: bool = True,
        expires_in_seconds: int = 3600,
    ) -> AccessGrant:
        now = self.clock.now()
        scope = sample_scope(reservation_id, tenant=tenant, identities=(identity,))
        scope = scope.evolve(
            tenant_prefixes={tenant: ("10.20.0.0/16",)},
            client_pool=pool,
            window=TimeWindow(start=now, end=now + timedelta(days=7)),
        )
        spec = scope.requested_grants[0]
        grant = self.services.access.issue_grant(
            scope, spec, actor=ROOT_LOGIN, ttl_seconds=expires_in_seconds
        )
        if handshake:
            self.gateway.handshake(grant.public_key, since=self.clock.now())
        return grant


HarnessFactory = Callable[..., Harness]


@pytest.fixture
def make_harness(tmp_path: Path) -> Iterator[HarnessFactory]:
    created: list[Services] = []
    inv_data = sample_inventory("mock").to_data()
    site0 = inv_data["sites"][0]
    site0["mock"]["capacity"] = {"vcpu": 4096, "memory_mb": 16_000_000, "storage_gb": 1_000_000}
    site0["mock"]["range_vlans"] = [{"first": 100, "last": 3999}]
    site0["network"]["vrf_limit"] = 512
    site0["network"]["ip_pools"] = [
        {
            "name": "evidence",
            "prefix": "10.30.0.0/16",
            "plane": "evidence",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 28,
        },
        {
            "name": "lab",
            "prefix": "10.10.0.0/16",
            "plane": "lab_data",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 30,
        },
        {
            "name": "mgmt",
            "prefix": "10.20.0.0/16",
            "plane": "management",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 28,
        },
        {
            "name": "access",
            "prefix": "10.82.0.0/16",
            "plane": "access",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 29,
        },
    ]
    inv_file = tmp_path / "large_inventory.json"
    inv_file.write_text(json.dumps(inv_data), encoding="utf-8")

    def factory(
        *,
        storage: str = "memory",
        dashboard_config: DashboardConfig | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> Harness:
        clock = FixedClock(DEFAULT_EPOCH)
        roles = StaticRoleSource()
        sub_dir = tmp_path / f"db-{len(created)}"
        settings = Settings(
            storage="sqlite" if storage == "sqlite" else "memory",
            data_dir=sub_dir if storage == "sqlite" else None,
            inventory_file=inv_file,
            identity_config=IdentityConfig(
                scrypt=ScryptParams(n=16, r=1, p=1),
                activity_interval_seconds=60,
            ),
            bootstrap_admin=BootstrapAdminSettings(
                login=ROOT_LOGIN, tenant=ACME, password_ref=BOOT_REF
            ),
            tenant_quotas={ACME: ACME_QUOTA, GLOBEX: GLOBEX_QUOTA},
        )
        env_vars = {**BOOT_ENV, **(extra_env or {})}
        app = create_app(
            settings,
            clock=clock,
            ids=SequentialIdFactory(),
            role_source=roles,
            environ=env_vars,
        )
        services: Services = app.state.services
        if dashboard_config is not None:
            services.dashboard._config = dashboard_config
        created.append(services)
        built = Harness(services=services, clock=clock, roles=roles)
        # Pre-register core principals without signing them in (last_activity_at stays None).
        built.create_user("alice", tenant=ACME, sign_in=False)
        built.create_user("bob", tenant=ACME, sign_in=False)
        built.create_user("gina", tenant=GLOBEX, sign_in=False)
        return built

    yield factory
    for svc in created:
        svc.close()


# ======================================================================== Criterion 1


@pytest.mark.parametrize("storage", ["memory", "sqlite"])
def test_seeded_multi_tenant_figures_match_owning_services(
    make_harness: HarnessFactory, storage: str
) -> None:
    h = make_harness(storage=storage)

    # Create an old archived scenario in ACME (> 24h ago), then advance 30h for recent activity.
    acme_admin_caller = Caller.of(ACME_ADMIN)
    old_scn = h.services.scenarios.create_from_template(
        acme_admin_caller, template_id="inline-dut", title="Legacy Lab"
    )
    h.services.scenarios.archive(acme_admin_caller, old_scn.id)

    # Create an idle user in ACME who signed in 30h ago (outside active_users window).
    h.create_user("idleuser", tenant=ACME, sign_in=True)

    h.clock.advance(int(timedelta(hours=30).total_seconds()))

    # Recent scenarios in ACME (approved, in_review, draft) and GLOBEX (approved, draft).
    acme_approved = h.approved_scenario(ACME_BOB, title="ACME Approved")
    acme_review = h.services.scenarios.create_from_template(
        Caller.of(ACME_BOB), template_id="inline-dut", title="ACME In Review"
    )
    h.services.scenarios.submit(Caller.of(ACME_BOB), acme_review.id)
    h.services.scenarios.create_from_template(
        Caller.of(ACME_ADMIN), template_id="inline-dut", title="ACME Draft"
    )

    globex_approved = h.approved_scenario(GLOBEX_ADMIN, title="Globex Approved")
    h.services.scenarios.create_from_template(
        Caller.of(GLOBEX_ADMIN), template_id="inline-dut", title="Globex Draft"
    )

    # Instances in ACME (non-overlapping windows on mock-ips-01):
    # 1) suspended, expiring within 24h (alice)
    ins_susp = h.launch_instance(
        ACME_ADMIN, acme_approved, win=make_window(h.clock, start_hours=0, hours=4)
    )
    h.clock.advance(60)  # inside window so suspend is allowed
    h.services.instances.suspend(ACME, ins_susp, actor=ACME_ADMIN.id)
    # 2) active expiring within 24h (alice)
    ins_soon = h.launch_instance(
        ACME_ADMIN, acme_approved, win=make_window(h.clock, start_hours=5, hours=4)
    )
    # 3) launching / not yet provisioned, expiring within 24h (alice)
    ins_launching = h.launch_instance(
        ACME_ADMIN,
        acme_approved,
        win=make_window(h.clock, start_hours=10, hours=4),
        provision=False,
    )
    # 4) archived / torn down (alice)
    ins_arch = h.launch_instance(
        ACME_ADMIN, acme_approved, win=make_window(h.clock, start_hours=15, hours=4)
    )
    h.services.instances.teardown(ACME, ins_arch, actor=ACME_ADMIN.id)
    # 5) active expiring > 24h away (bob)
    ins_far = h.launch_instance(
        ACME_BOB, acme_approved, win=make_window(h.clock, start_hours=30, hours=6)
    )

    # Instance in GLOBEX: 1 active (gina)
    ins_globex = h.launch_instance(
        GLOBEX_ADMIN, globex_approved, win=make_window(h.clock, start_hours=20, hours=3)
    )

    # VPN sessions: 2 in ACME (1 connected, 1 disconnected), 1 in GLOBEX (connected).
    res_soon = h.services.instances.record(ACME, ins_soon).reservation_id
    res_far = h.services.instances.record(ACME, ins_far).reservation_id
    res_globex = h.services.instances.record(GLOBEX, ins_globex).reservation_id
    h.issue_vpn(
        tenant=ACME,
        reservation_id=res_soon,
        identity="alice",
        pool="10.250.0.0/28",
        handshake=True,
    )
    h.issue_vpn(
        tenant=ACME,
        reservation_id=res_far,
        identity="bob",
        pool="10.250.1.0/28",
        handshake=False,
    )
    h.issue_vpn(
        tenant=GLOBEX,
        reservation_id=res_globex,
        identity="gina",
        pool="10.250.2.0/28",
        handshake=True,
    )

    # Active users within the 900s window: alice, bob (active in ACME), disuser (disabled in ACME),
    # gina (active in GLOBEX).
    h.create_user("alice", tenant=ACME, sign_in=True)
    h.create_user("bob", tenant=ACME, sign_in=True)
    dis_id, _ = h.create_user("disuser", tenant=ACME, sign_in=True)
    h.services.identity.disable_user(actor=PLATFORM_ADMIN.id, scope=None, user_id=dis_id)
    h.create_user("gina", tenant=GLOBEX, sign_in=True)

    # Integrations: 2 ACME connections (healthy + degraded in maintenance), 1 shared platform
    # connection, 1 GLOBEX connection (down).
    con_acme_ok = h.services.connections.create(
        ACME_ADMIN, name="acme-sim-ok", connection_type="simulated"
    )
    con_acme_deg = h.services.connections.create(
        ACME_ADMIN, name="acme-sim-deg", connection_type="simulated"
    )
    con_shared = h.services.connections.create(
        PLATFORM_ADMIN,
        name="shared-sim",
        connection_type="simulated",
        scope=ConnectionScope.PLATFORM,
        shared_with=(ACME,),
    )
    con_globex_down = h.services.connections.create(
        GLOBEX_ADMIN, name="globex-sim-down", connection_type="simulated"
    )

    ihs = h.services.integration_health
    by_sid = {s.id: s for s in ihs.subjects()}
    ihs._record(
        by_sid[con_acme_ok.id],
        Observation(
            status=HealthStatus.HEALTHY, reason="ok", latency_ms=4, observed_at=h.clock.now()
        ),
        ROOT_LOGIN,
    )
    ihs._record(
        by_sid[con_acme_deg.id],
        Observation(
            status=HealthStatus.DEGRADED,
            reason="capacity_low",
            latency_ms=250,
            observed_at=h.clock.now(),
        ),
        ROOT_LOGIN,
    )
    ihs.set_maintenance(ACME_ADMIN, con_acme_deg.id, enabled=True, reason="patching")
    ihs._record(
        by_sid[con_shared.id],
        Observation(
            status=HealthStatus.HEALTHY, reason="ok", latency_ms=2, observed_at=h.clock.now()
        ),
        ROOT_LOGIN,
    )
    ihs._record(
        by_sid[con_globex_down.id],
        Observation(
            status=HealthStatus.DOWN,
            reason="unreachable",
            latency_ms=0,
            observed_at=h.clock.now(),
        ),
        ROOT_LOGIN,
    )

    # Orphaned resources from site reconciliation across ACME and GLOBEX reservations.
    h.dashboard.record_reconciliation(
        ReconciliationReport(
            site=h.services.inventory.sites[0].name,
            orphans=(
                ReconcileFinding(
                    resource_id="vm-orphan-acme",
                    kind="vm",
                    name="vm-orphan-acme",
                    reservation_id=res_soon,
                    status="orphan",
                ),
                ReconcileFinding(
                    resource_id="vm-orphan-globex",
                    kind="vm",
                    name="vm-orphan-globex",
                    reservation_id=res_globex,
                    status="orphan",
                ),
            ),
        )
    )

    # --- Verify ACME tenant summary against owning services ---
    acme_sum = h.dashboard.summary(ACME_ADMIN)
    assert acme_sum.scope.mode == "tenant" and acme_sum.scope.tenant == ACME

    owned_acme_scenarios = h.services.scenarios.list(
        Caller(id=ACME_ADMIN.id, tenant=ACME, administrator=True), include_archived=True
    )
    assert acme_sum.scenarios.total == len(owned_acme_scenarios) == 4
    assert dict(acme_sum.scenarios.by_status) == {
        "approved": 1,
        "archived": 1,
        "draft": 1,
        "in_review": 1,
    }
    assert acme_sum.scenarios.recently_changed_count == 3  # old archived > 24h excluded

    owned_acme_instances = h.services.instances.list_visible(
        ACME_ADMIN, h.services.policy, tenant=ACME
    )
    live_acme = [i for i in owned_acme_instances if i.state != ARCHIVED]
    assert acme_sum.instances.total == len(live_acme) == 4
    assert acme_sum.instances.archived == 1
    assert acme_sum.instances.running == 2
    assert acme_sum.instances.launching == 1
    assert acme_sum.instances.suspended == 1
    assert acme_sum.instances.failed == 0
    assert acme_sum.instances.expiring_within_24h == 3  # ins_far (> 24h) is excluded
    assert dict(acme_sum.instances.by_owner) == {ACME_ADMIN.id: 3, ACME_BOB.id: 1}
    assert ins_launching in {i.instance.id for i in live_acme}

    owned_acme_vpn = h.services.vpn_sessions.list_for(ACME_ADMIN)
    assert acme_sum.vpn.total == len(owned_acme_vpn) == 2
    assert acme_sum.vpn.connected == sum(1 for v in owned_acme_vpn if v.connected) == 1
    assert {i.instance_id for i in acme_sum.vpn.items} == {ins_soon, ins_far}

    owned_acme_users = [
        u
        for u in h.services.identity.active_users(
            actor=PLATFORM_ADMIN.id,
            scope=ACME,
            within_seconds=h.dashboard.config.active_users_window_seconds,
        )
        if u.status is UserStatus.ACTIVE and not u.platform_admin
    ]
    assert acme_sum.active_users.total == len(owned_acme_users) == 2
    assert {u.login for u in acme_sum.active_users.items} == {"alice", "bob"}

    owned_acme_integrations = h.services.integration_health.list_for(ACME_ADMIN)
    assert acme_sum.integrations.total == len(owned_acme_integrations) == 3
    assert acme_sum.integrations.healthy == 2
    assert acme_sum.integrations.degraded == 1
    assert acme_sum.integrations.down == 0
    assert acme_sum.integrations.in_maintenance == 1

    held_acme = h.services.reservations.list(tenant=ACME, state=ReservationState.HELD)
    assert len(acme_sum.capacity_and_quota.tenants) == 1
    tq = acme_sum.capacity_and_quota.tenants[0]
    assert tq.tenant == ACME and tq.held_reservations == len(held_acme) == 4
    span = TimeWindow(
        start=min(r.occupancy.start for r in held_acme),
        end=max(r.occupancy.end for r in held_acme),
    )
    expected_peak = peak_usage(span, [(r.occupancy, r.reservation.quota) for r in held_acme])
    assert tq.used.vcpu == expected_peak.vcpu
    assert tq.limit is not None and tq.limit.vcpu == ACME_QUOTA["vcpu"]
    assert tq.remaining is not None and tq.remaining.vcpu == ACME_QUOTA["vcpu"] - expected_peak.vcpu
    assert acme_sum.capacity_and_quota.sites == ()

    acme_audit = [
        r
        for r in h.services.audit.query(tenant=ACME)
        if not r.event.action.startswith("dashboard.")
    ]
    assert acme_sum.recent_activity.may_view is True
    assert acme_sum.recent_activity.total == len(acme_audit)
    assert acme_sum.recent_activity.items[0].sequence == acme_audit[-1].sequence

    assert acme_sum.orphaned_resources.total == 1
    assert [o.resource_id for o in acme_sum.orphaned_resources.items] == ["vm-orphan-acme"]

    # --- Verify platform administrator summary equals the cross-tenant union ---
    plat_sum = h.dashboard.summary(PLATFORM_ADMIN)
    assert plat_sum.scope.mode == "platform"
    assert set(plat_sum.scope.available_tenants) == {ACME, GLOBEX}
    assert plat_sum.scenarios.total == 6
    assert plat_sum.instances.total == 5 and plat_sum.instances.archived == 1
    assert plat_sum.vpn.total == 3 and plat_sum.vpn.connected == 2
    assert {u.login for u in plat_sum.active_users.items} == {"alice", "bob", "gina"}
    assert plat_sum.integrations.down == 1
    assert {t.tenant for t in plat_sum.capacity_and_quota.tenants} == {ACME, GLOBEX}
    assert len(plat_sum.capacity_and_quota.sites) == len(h.services.inventory.sites)
    assert {o.resource_id for o in plat_sum.orphaned_resources.items} == {
        "vm-orphan-acme",
        "vm-orphan-globex",
    }


# ======================================================================== Criterion 2


def test_tenant_scoping_platform_filter_and_zero_cross_tenant_leakage(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()
    acme_scn = h.approved_scenario(ACME_BOB, title="ACME Scenario")
    h.launch_instance(ACME_ADMIN, acme_scn)
    h.create_user("alice", tenant=ACME, sign_in=True)

    before_acme = h.dashboard.summary(ACME_ADMIN).model_dump(exclude={"generated_at", "last_seq"})

    # Heavily populate GLOBEX and platform resources: ACME's figures must not move by 1.
    globex_scn = h.approved_scenario(GLOBEX_ADMIN, title="Globex Scenario")
    ins_g = h.launch_instance(
        GLOBEX_ADMIN, globex_scn, win=make_window(h.clock, start_hours=6, hours=4)
    )
    res_g = h.services.instances.record(GLOBEX, ins_g).reservation_id
    h.issue_vpn(tenant=GLOBEX, reservation_id=res_g, identity="gina", pool="10.250.9.0/28")
    h.create_user("gina", tenant=GLOBEX, sign_in=True)
    con_g = h.services.connections.create(
        GLOBEX_ADMIN, name="globex-conn", connection_type="simulated"
    )
    subj_g = next(s for s in h.services.integration_health.subjects() if s.id == con_g.id)
    h.services.integration_health._record(
        subj_g,
        Observation(
            status=HealthStatus.DOWN,
            reason="unreachable",
            latency_ms=0,
            observed_at=h.clock.now(),
        ),
        ROOT_LOGIN,
    )
    h.dashboard.record_reconciliation(
        ReconciliationReport(
            site=h.services.inventory.sites[0].name,
            orphans=(
                ReconcileFinding(
                    resource_id="vm-globex-only",
                    kind="vm",
                    name="vm-globex-only",
                    reservation_id=res_g,
                    status="orphan",
                ),
            ),
        )
    )

    after_acme = h.dashboard.summary(ACME_ADMIN).model_dump(exclude={"generated_at", "last_seq"})
    assert after_acme == before_acme
    assert after_acme["scope"]["available_tenants"] == (ACME,)
    assert after_acme["capacity_and_quota"]["sites"] == ()

    # Platform admin filtering by tenant matches that tenant's isolated slice.
    filtered_globex = h.dashboard.summary(PLATFORM_ADMIN, tenant=GLOBEX)
    assert filtered_globex.scope.mode == "tenant" and filtered_globex.scope.tenant == GLOBEX
    assert filtered_globex.scenarios.total == 1
    assert filtered_globex.instances.total == 1
    assert filtered_globex.vpn.total == 1
    assert [u.login for u in filtered_globex.active_users.items] == ["gina"]
    assert [i.id for i in filtered_globex.integrations.items] == [con_g.id]
    assert [t.tenant for t in filtered_globex.capacity_and_quota.tenants] == [GLOBEX]
    assert filtered_globex.capacity_and_quota.sites == ()
    assert [o.resource_id for o in filtered_globex.orphaned_resources.items] == ["vm-globex-only"]

    # Non-admin passing another tenant is refused with 403 tenant_scope_violation and audited.
    with pytest.raises(DashboardScopeError) as scope_err:
        h.dashboard.summary(ACME_ADMIN, tenant=GLOBEX)
    assert scope_err.value.code == "tenant_scope_violation"
    with pytest.raises(DashboardScopeError):
        h.dashboard.events(ACME_ADMIN, tenant=GLOBEX)

    denials = h.services.audit.query(tenant=ACME, action="dashboard.access_denied")
    assert len(denials) == 2
    assert all(d.event.details["reason"] == "tenant_scope_violation" for d in denials)

    # Caller without dashboard.view (e.g. trainee) is refused with 403 policy_denied.
    with pytest.raises(DashboardPermissionError) as perm_err:
        h.dashboard.summary(ACME_TRAINEE)
    assert perm_err.value.code == "policy_denied"


# ======================================================================== Criterion 3


def test_instance_lifecycle_updates_figures_immediately_and_pushes_one_stream_event_each(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness(dashboard_config=DashboardConfig(cache_ttl_seconds=60.0))
    scn = h.approved_scenario(ACME_BOB, title="Stream Lab")

    initial = h.dashboard.summary(ACME_ADMIN)
    assert initial.instances.total == 0 and initial.instances.running == 0
    cursor = initial.last_seq

    # 1. Launch + provision (within cache TTL): next read updates figures, 1 stream event.
    iid = h.launch_instance(
        ACME_BOB, scn, win=make_window(h.clock, start_hours=0, hours=4), provision=True
    )
    after_launch = h.dashboard.summary(ACME_ADMIN)
    assert after_launch.instances.total == 1
    assert after_launch.instances.running == 1
    assert after_launch.instances.suspended == 0

    launch_events = h.dashboard.events(ACME_ADMIN, after=cursor)
    assert len(launch_events) == 1
    assert launch_events[0].kind == "instance"
    assert launch_events[0].action == "instance.provision"
    assert launch_events[0].subject_id == iid
    # Foreign tenant receives zero stream events for ACME's launch.
    assert h.dashboard.events(GLOBEX_ADMIN, after=cursor) == ()
    cursor = launch_events[0].seq

    # 2. Suspend: next read updates figures immediately, 1 stream event.
    h.clock.advance(120)  # inside reservation window
    _ = h.dashboard.summary(ACME_ADMIN)  # prime cache right before suspend
    h.services.instances.suspend(ACME, iid, actor=ACME_BOB.id)

    after_suspend = h.dashboard.summary(ACME_ADMIN)
    assert after_suspend.instances.running == 0
    assert after_suspend.instances.suspended == 1

    suspend_events = h.dashboard.events(ACME_ADMIN, after=cursor)
    assert len(suspend_events) == 1
    assert suspend_events[0].kind == "instance"
    assert suspend_events[0].action == "instance.suspend"
    assert suspend_events[0].subject_id == iid
    cursor = suspend_events[0].seq

    # 3. Teardown: next read updates figures immediately, 1 stream event.
    h.services.instances.teardown(ACME, iid, actor=ACME_BOB.id)

    after_teardown = h.dashboard.summary(ACME_ADMIN)
    assert after_teardown.instances.total == 0
    assert after_teardown.instances.suspended == 0
    assert after_teardown.instances.archived == 1

    teardown_events = h.dashboard.events(ACME_ADMIN, after=cursor)
    assert len(teardown_events) == 1
    assert teardown_events[0].kind == "instance"
    assert teardown_events[0].action == "instance.teardown"
    assert teardown_events[0].subject_id == iid


# ======================================================================== Criterion 4


def test_vpn_sessions_show_required_fields_and_drop_on_revoke_or_expiry(
    make_harness: HarnessFactory,
) -> None:
    # Use a long cache_ttl_seconds to prove deadline clamping drops expired sessions on time.
    h = make_harness(dashboard_config=DashboardConfig(cache_ttl_seconds=300.0))
    scn = h.approved_scenario(ACME_BOB)
    iid_1 = h.launch_instance(ACME_ADMIN, scn, win=make_window(h.clock, start_hours=0, hours=4))
    iid_2 = h.launch_instance(ACME_BOB, scn, win=make_window(h.clock, start_hours=5, hours=4))
    res_1 = h.services.instances.record(ACME, iid_1).reservation_id
    res_2 = h.services.instances.record(ACME, iid_2).reservation_id

    connected_at = h.clock.now()
    h.clock.advance(30)
    g_alice = h.issue_vpn(
        tenant=ACME,
        reservation_id=res_1,
        identity="alice",
        pool="10.250.10.0/28",
        handshake=False,
        expires_in_seconds=600,
    )
    g_bob = h.issue_vpn(
        tenant=ACME,
        reservation_id=res_2,
        identity="bob",
        pool="10.250.11.0/28",
        handshake=False,
        expires_in_seconds=60,
    )
    seen_at = h.clock.now()
    h.gateway.handshake(g_alice.public_key, since=connected_at)
    h.gateway.handshake(g_bob.public_key, since=connected_at)

    summary = h.dashboard.summary(ACME_ADMIN)
    assert summary.vpn.total == 2 and summary.vpn.connected == 2
    by_user = {item.user: item for item in summary.vpn.items}
    assert by_user["alice"].instance_id == iid_1
    assert by_user["alice"].connected_since == connected_at
    assert by_user["alice"].last_seen == seen_at
    assert by_user["bob"].instance_id == iid_2
    assert by_user["bob"].connected_since == connected_at
    assert by_user["bob"].last_seen == seen_at

    # Revoke alice's session: dropped on the very next read and pushes 1 vpn stream update.
    seq_before = summary.last_seq
    h.services.vpn_sessions.revoke(ACME_ADMIN, g_alice.id, reason="completed lab")
    after_revoke = h.dashboard.summary(ACME_ADMIN)
    assert [i.user for i in after_revoke.vpn.items] == ["bob"]
    vpn_events = h.dashboard.events(ACME_ADMIN, after=seq_before)
    assert len(vpn_events) == 1 and vpn_events[0].action == "vpn.session.revoke"

    # Advance past bob's grant expiry (65s < 300s TTL): deadline clamping drops bob immediately.
    h.clock.advance(65)
    after_expiry = h.dashboard.summary(ACME_ADMIN)
    assert after_expiry.vpn.total == 0 and after_expiry.vpn.items == ()


# ======================================================================== Criterion 5


def test_active_users_follows_configured_window_t40_activity_and_excludes_disabled(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness(
        dashboard_config=DashboardConfig(active_users_window_seconds=600, cache_ttl_seconds=300.0)
    )
    _, tok_alice = h.create_user("alice", tenant=ACME, sign_in=True)
    _, _ = h.create_user("bob", tenant=ACME, sign_in=True)
    carol_id, tok_carol = h.create_user("carol", tenant=ACME, sign_in=True)
    assert tok_alice is not None and tok_carol is not None

    assert {u.login for u in h.dashboard.summary(ACME_ADMIN).active_users.items} == {
        "alice",
        "bob",
        "carol",
    }

    # At t + 400s, alice sends an authenticated request (T40 updates last_activity_at).
    h.clock.advance(400)
    h.services.identity.validate_session(tok_alice)

    # At t + 650s, bob and carol are 650s idle (> 600s window); alice is 250s idle (<= 600s).
    h.clock.advance(250)
    mid = h.dashboard.summary(ACME_ADMIN)
    assert mid.active_users.window_seconds == 600
    assert [u.login for u in mid.active_users.items] == ["alice"]

    # Carol becomes active again via T40 session validation.
    h.services.identity.validate_session(tok_carol)
    h.dashboard.invalidate()
    assert {u.login for u in h.dashboard.summary(ACME_ADMIN).active_users.items} == {
        "alice",
        "carol",
    }

    # Disabling carol immediately excludes her even though her last_activity_at is fresh.
    h.services.identity.disable_user(actor=PLATFORM_ADMIN.id, scope=None, user_id=carol_id)
    after_disable = h.dashboard.summary(ACME_ADMIN)
    assert [u.login for u in after_disable.active_users.items] == ["alice"]


# ======================================================================== Criterion 6


def test_summary_answers_within_fixed_store_call_budget_independent_of_instance_count(
    make_harness: HarnessFactory,
) -> None:
    def measure_store_calls(instance_count: int) -> tuple[int, int, int, int]:
        h = make_harness(dashboard_config=DashboardConfig(cache_ttl_seconds=30.0))
        scn = h.approved_scenario(ACME_BOB)
        for idx in range(instance_count):
            win = make_window(h.clock, start_hours=1 + idx * 5, hours=4)
            provision = idx % 5 != 0  # mix of launching and active instances
            h.launch_instance(ACME_BOB, scn, win=win, provision=provision)

        # Poll every virtualization platform so virtualization_capacity and provisioned_vms are
        # populated over the full set of active instances as well (T77 c4).
        for platform in h.services.virtualization.list_platforms(PLATFORM_ADMIN):
            h.services.virtualization.poll_platform(PLATFORM_ADMIN, platform.id)

        calls: list[str] = []
        virt_calls: list[str] = []

        class StoreProxy:
            def __init__(self, label: str, target: Any, bucket: list[str] = calls) -> None:
                self._label = label
                self._target = target
                self._bucket = bucket

            def __getattr__(self, name: str) -> Any:
                attr = getattr(self._target, name)
                if not callable(attr):
                    return attr

                def counted(*args: Any, **kwargs: Any) -> Any:
                    entry = f"{self._label}.{name}"
                    calls.append(entry)
                    if self._bucket is not calls:
                        self._bucket.append(entry)
                    return attr(*args, **kwargs)

                return counted

        svc = h.services
        svc.instances._store = StoreProxy("instances", svc.instances._store)
        svc.reservations._store = StoreProxy("reservations", svc.reservations._store)
        svc.workflow_store._inner = StoreProxy("workflow", svc.workflow_store._inner)
        svc.scenarios._store = StoreProxy("scenarios", svc.scenarios._store)
        svc.vpn_sessions._store = StoreProxy("access", svc.vpn_sessions._store)
        svc.identity._users = StoreProxy("users", svc.identity._users)
        svc.integration_health.store = StoreProxy("health", svc.integration_health.store)
        svc.connections.store = StoreProxy("connections", svc.connections.store)
        svc.dashboard._audit = StoreProxy("audit", svc.dashboard._audit)
        svc.dashboard._store = StoreProxy("dashboard", svc.dashboard._store)
        svc.virtualization.store = StoreProxy(  # type: ignore[assignment]
            "virt_platforms", svc.virtualization.store, virt_calls
        )
        svc.virtualization.snapshots = StoreProxy(  # type: ignore[assignment]
            "virt_snapshots", svc.virtualization.snapshots, virt_calls
        )

        expected_active_instances = sum(1 for idx in range(instance_count) if idx % 5 != 0)

        h.dashboard.invalidate()
        calls.clear()
        virt_calls.clear()
        tenant_summary = h.dashboard.summary(ACME_ADMIN)
        assert tenant_summary.instances.total == instance_count
        assert tenant_summary.virtualization_capacity is None
        assert tenant_summary.provisioned_vms.has_data is True
        assert (
            tenant_summary.provisioned_vms.running is not None
            and tenant_summary.provisioned_vms.running >= expected_active_instances
        )
        cold_tenant_calls = len(calls)
        cold_base_tenant_calls = len(calls) - len(virt_calls)

        # Immediate second read within TTL is served from cache with 0 store calls.
        calls.clear()
        virt_calls.clear()
        cached_summary = h.dashboard.summary(ACME_ADMIN)
        assert cached_summary is tenant_summary
        cached_calls = len(calls)

        calls.clear()
        virt_calls.clear()
        plat_summary = h.dashboard.summary(PLATFORM_ADMIN)
        assert plat_summary.instances.total == instance_count
        assert plat_summary.virtualization_capacity is not None
        assert plat_summary.virtualization_capacity.has_data is True
        assert plat_summary.provisioned_vms.total == tenant_summary.provisioned_vms.total
        cold_platform_calls = len(calls)

        return cold_tenant_calls, cold_base_tenant_calls, cached_calls, cold_platform_calls

    small_tenant, small_base_tenant, small_cached, small_plat = measure_store_calls(5)
    large_tenant, large_base_tenant, large_cached, large_plat = measure_store_calls(60)

    assert small_cached == large_cached == 0
    assert small_tenant == large_tenant
    assert small_base_tenant == large_base_tenant
    assert small_plat == large_plat
    assert large_base_tenant <= 15
    assert large_tenant <= 21
    assert large_plat <= 35


# ======================================================================== Criterion 7


def test_recent_activity_never_shows_audit_events_the_viewer_may_not_read(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()
    # Emit one ACME event, one GLOBEX event, and one platform-level (tenant=None) event.
    h.approved_scenario(ACME_BOB, title="ACME Work")
    h.approved_scenario(GLOBEX_ADMIN, title="Globex Secret Work")
    h.services.audit.emit(
        AuditEvent.new(
            clock=h.clock,
            ids=SequentialIdFactory(),
            actor=ROOT_LOGIN,
            action="platform.bootstrap",
            subject_type="platform",
            subject_id="core",
            tenant=None,
            correlation_id="cor_999999",
            outcome=AuditOutcome.SUCCESS,
        )
    )

    # Viewers without audit.view get may_view=False and zero events.
    for non_auditor in (ACME_BOB, ACME_VIEWER):
        act = h.dashboard.summary(non_auditor).recent_activity
        assert act.may_view is False and act.total == 0 and act.items == ()

    # Tenant auditor and tenant admin see ONLY their own tenant's events (never GLOBEX or None).
    for tenant_reader in (ACME_AUDITOR, ACME_ADMIN):
        act = h.dashboard.summary(tenant_reader).recent_activity
        assert act.may_view is True and act.total >= 1
        assert all(item.tenant == ACME for item in act.items)
        assert all(item.action != "platform.bootstrap" for item in act.items)

    # Platform admin sees ACME, GLOBEX, and platform (tenant=None) events; filtering scopes it.
    plat_act = h.dashboard.summary(PLATFORM_ADMIN).recent_activity
    assert plat_act.may_view is True
    seen_tenants = {item.tenant for item in plat_act.items}
    assert ACME in seen_tenants and GLOBEX in seen_tenants and None in seen_tenants

    filtered_act = h.dashboard.summary(PLATFORM_ADMIN, tenant=GLOBEX).recent_activity
    assert filtered_act.may_view is True and filtered_act.total >= 1
    assert all(item.tenant == GLOBEX for item in filtered_act.items)


# ======================================================================== Safety Invariants


def test_models_are_frozen_and_never_leak_secrets_or_keys(make_harness: HarnessFactory) -> None:
    canary_pw = "Canary-Super-Secret-99!"
    canary_secret_val = "s3cr3t-api-token-canary-777"
    h = make_harness(
        extra_env={"CR_SECRET_TENANTS_ACME_DOCKERTOKEN_PASSWORD": canary_secret_val},
    )
    h.create_user("alice", tenant=ACME, sign_in=True, password=canary_pw)
    scn = h.approved_scenario(ACME_BOB)
    iid = h.launch_instance(ACME_ADMIN, scn)
    res_id = h.services.instances.record(ACME, iid).reservation_id
    grant = h.issue_vpn(
        tenant=ACME,
        reservation_id=res_id,
        identity="alice",
        pool="10.250.20.0/28",
        handshake=True,
    )
    h.services.connections.create(
        ACME_ADMIN,
        name="docker-prod",
        connection_type="container_host",
        endpoint="docker.acme.example:2376",
        credential="secret://tenants/acme/dockertoken",
    )

    summary = h.dashboard.summary(PLATFORM_ADMIN)
    events = h.dashboard.events(PLATFORM_ADMIN, after=0)
    serialized = summary.to_json() + "\n" + "\n".join(e.to_json() for e in events)

    for forbidden in (
        canary_pw,
        canary_secret_val,
        grant.public_key,
        grant.private_key_ref,
        grant.client_address,
        "docker.acme.example:2376",
        "secret://",
        ROOT_PASS,
    ):
        assert forbidden not in serialized

    with pytest.raises(ValidationError):
        summary.last_seq = 999  # type: ignore[misc]
    with pytest.raises(TypeError):
        summary.scenarios.by_status["draft"] = 999  # type: ignore[index]


def test_midflight_launch_failed_state_and_orphan_clearance(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()
    scn = h.approved_scenario(ACME_BOB)

    # Mid-flight launch (accepted, before provisioning) shows launching=1 and 1 launch event.
    seq0 = h.dashboard.summary(ACME_ADMIN).last_seq
    iid = h.launch_instance(
        ACME_BOB, scn, win=make_window(h.clock, start_hours=1, hours=4), provision=False
    )
    mid = h.dashboard.summary(ACME_ADMIN)
    assert mid.instances.launching == 1 and mid.instances.running == 0
    mid_events = h.dashboard.events(ACME_ADMIN, after=seq0)
    assert len(mid_events) == 1 and mid_events[0].action == "instance.launch"

    # Provision to create the backing RangeRecord, then transition range_state to failed.
    prov = h.services.instances.run_launch(ACME, iid, actor=ACME_BOB.id)
    rng_id = prov.range.id
    stored = h.services.instances.record(ACME, iid)
    h.services.instances._store.update(stored.evolve(range_state="failed"))
    h.dashboard.invalidate()
    failed_view = h.dashboard.summary(ACME_ADMIN)
    assert failed_view.instances.failed == 1 and failed_view.instances.launching == 0

    # Emit range.reconcile audit event with leftover orphan, then clear it on a clean pass.
    site_name = h.services.inventory.sites[0].name
    h.services.audit.emit(
        AuditEvent.new(
            clock=h.clock,
            ids=SequentialIdFactory(),
            actor="system.reconcile",
            action="range.reconcile",
            subject_type="range",
            subject_id=rng_id,
            tenant=ACME,
            correlation_id="cor_900001",
            outcome=AuditOutcome.FAILURE,
            details={
                "site": site_name,
                "reservation_id": stored.reservation_id,
                "orphans": ["vm-leftover-1"],
            },
        )
    )
    with_orphan = h.dashboard.summary(ACME_ADMIN).orphaned_resources
    assert with_orphan.total == 1
    assert with_orphan.items[0].resource_id == "vm-leftover-1"

    # Non-owner without tenant-wide range.view (viewer-a) does not see bob's unshared range orphan.
    assert h.dashboard.summary(ACME_VIEWER).orphaned_resources.total == 0

    # Clean reconciliation pass clears the orphan from the snapshot.
    h.clock.advance(10)
    h.dashboard.record_reconciliation(
        ReconciliationReport(site=site_name, orphans=()),
        range_id=rng_id,
        tenant=ACME,
    )
    assert h.dashboard.summary(ACME_ADMIN).orphaned_resources.total == 0
