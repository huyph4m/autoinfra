"""Playwright E2E server for the unified web shell and designer (tasks T17, T49).

Supports two explicit modes:
- ``--mode session`` (default for ``e2e/shell/`` and Wave 3 feature suites): real production
  ``SessionIdentityProvider`` (HttpOnly/Secure/SameSite=Strict cookies + ``X-CSRF-Token``),
  seeded via the domain identity and RBAC services with:
    * ``admin`` / ``Correct-Horse-9-Battery`` (platform administrator in ``acme``)
    * ``author`` / ``Another-Strong-Pass-7`` (``scenario_author`` in ``acme``,
      ``viewer`` in ``globex``)
    * ``restricted`` / ``Another-Strong-Pass-7`` (custom role ``audit_only``
      holding only ``audit.view``)
    * ``operator`` / ``Another-Strong-Pass-7`` (``range_operator`` + ``trainer`` in ``acme``,
      ``viewer`` in ``globex`` — approves scenarios, launches & operates instances, VPN grants)
    * ``curator`` / ``Another-Strong-Pass-7`` (``knowledge_curator`` + ``viewer`` in ``acme``)
    * ``outsider`` / ``Another-Strong-Pass-7`` (``scenario_author`` + ``knowledge_curator`` in
      ``globex`` only — cross-tenant isolation tests)
    * ``evaluator`` / ``Another-Strong-Pass-7`` (``evaluator`` + ``security_approver`` in
      ``acme`` — two-person definition approvals, evaluation runs, and POC charters)
    * ``approver`` / ``Another-Strong-Pass-7`` (``network_approver`` + ``test_owner`` +
      ``template_owner`` in ``acme`` — multi-role run and POC charter approvals)
    * ``vendor`` / ``Another-Strong-Pass-7`` (``vendor_operator`` in ``acme`` — POC vendor JIT)
- ``--mode test-headers``: ``TestHeaderIdentityProvider`` on ``127.0.0.1:8765`` so the existing T17
  ``e2e/designer.spec.ts`` suite continues passing unchanged until T54 migrates it.

In-memory stores and simulated providers only; nothing here talks to real infrastructure.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import uvicorn
from fastapi import FastAPI

from cyberrange.api import create_app
from cyberrange.api.settings import BootstrapAdminSettings, Settings
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.connections import ConnectionScope
from cyberrange.domain import (
    DomainValidationError,
    PlatformRole,
    Principal,
    PrincipalKind,
    Role,
    SystemClock,
    TimeWindow,
)
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.instances import LaunchRequest
from cyberrange.providers.esxi import (
    AlarmSeverity,
    EventLevel,
    FakeVSphereMonitorReader,
    HostConnectionState,
    HostPowerState,
    MonitorAlarm,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    VmPowerState,
    VmToolsStatus,
)
from cyberrange.rbac import AssignmentScope, RbacRoleSource, RbacService
from cyberrange.scenarios import Audience, Caller, Right, Sharing
from cyberrange.virtualization import PlatformVisibility

ADMIN_LOGIN = "admin"
ADMIN_PASS = "Correct-Horse-9-Battery"
USER_PASS = "Another-Strong-Pass-7"
BOOTSTRAP_REF = "secret://bootstrap/e2e-platform-admin"


class _FastWallClock(SystemClock):
    """Real wall-clock time for browser sessions, with capped sleep for inline E2E runs."""

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise DomainValidationError("cannot sleep a negative duration", code="negative_sleep")
        time.sleep(min(seconds, 0.002))


QUOTA = {
    "vcpu": 500,
    "memory_mb": 1_000_000,
    "storage_gb": 100_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 10,
}


def build_session_e2e_app(*, seed_virtualization_instances: bool = False) -> FastAPI:
    settings = Settings(
        identity_config=IdentityConfig(
            scrypt=ScryptParams(n=16, r=1, p=1),
            max_failed_attempts=8,
        ),
        bootstrap_admin=BootstrapAdminSettings(
            login=ADMIN_LOGIN,
            display_name="Platform Admin",
            tenant="acme",
            password_ref=BOOTSTRAP_REF,
        ),
        tenant_quotas={"acme": QUOTA, "globex": QUOTA},
        job_executor="inline",
    )
    app = create_app(
        settings,
        clock=_FastWallClock(),
        environ={
            "CR_SECRET_BOOTSTRAP_E2E_PLATFORM_ADMIN_PASSWORD": ADMIN_PASS,
            "CR_SECRET_TENANTS_ACME_VCENTER_PASSWORD": "e2e-fake-vcenter-v1-marker",
            "CR_SECRET_TENANTS_ACME_VCENTER_V2_PASSWORD": "e2e-fake-vcenter-v2-marker",
            "CR_SECRET_VCENTER_LAB_EAST_USERNAME": "svc-monitor@vsphere.local",
            "CR_SECRET_VCENTER_LAB_EAST_PASSWORD": "e2e-platform-vcenter-east-marker",
            "CR_SECRET_VCENTER_LAB_WEST_USERNAME": "svc-wizard@vsphere.local",
            "CR_SECRET_VCENTER_LAB_WEST_PASSWORD": "e2e-platform-vcenter-west-marker",
        },
    )
    services = app.state.services
    assert isinstance(services.role_source, RbacRoleSource)

    rbac = RbacService(
        source=services.role_source,
        identity=services.identity,
        bundle=services.policy.bundle,
        clock=services.clock,
        ids=services.ids,
        audit=services.audit,
    )

    boot_session = services.identity.sign_in(ADMIN_LOGIN, ADMIN_PASS)
    admin_user = boot_session.user
    services.identity.sign_out(boot_session.token)
    admin_principal = Principal(
        id=admin_user.id,
        tenant="acme",
        kind=PrincipalKind.USER,
        roles=(PlatformRole.PLATFORM_ADMIN.value,),
        display_name=admin_user.display_name,
    )

    # 1. Seed `author` belonging to both `acme` and `globex`
    author_user, author_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="author",
        display_name="Alice Author",
        email="author@acme.invalid",
        tenants=("acme", "globex"),
        platform_admin=False,
    )
    assert author_tok.token is not None
    services.identity.accept_invitation(author_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=author_user.id,
        role=PlatformRole.SCENARIO_AUTHOR.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )
    rbac.assign(
        admin_principal,
        user_id=author_user.id,
        role=PlatformRole.VIEWER.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )

    # 2. Seed `restricted` holding only `audit.view` (lacks `topology.view` for `/designer`)
    restricted_user, restricted_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="restricted",
        display_name="Bob Restricted",
        email="restricted@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert restricted_tok.token is not None
    services.identity.accept_invitation(restricted_tok.token, USER_PASS)
    rbac.create_role(
        admin_principal,
        role="audit_only",
        description="May read audit logs only",
        permissions=["audit.view"],
        platform=False,
    )
    rbac.assign(
        admin_principal,
        user_id=restricted_user.id,
        role="audit_only",
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )

    # 3. Seed `operator` (range_operator + trainer in `acme`, viewer in `globex`) via D17 bootstrap
    operator_user, operator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="operator",
        display_name="Owen Operator",
        email="operator@acme.invalid",
        tenants=("acme", "globex"),
        platform_admin=False,
    )
    assert operator_tok.token is not None
    services.identity.accept_invitation(operator_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=operator_user, role="range_operator", tenant="acme")
    rbac.bootstrap_assign(user=operator_user, role="trainer", tenant="acme")
    rbac.bootstrap_assign(user=operator_user, role=PlatformRole.VIEWER.value, tenant="globex")

    # 4. Seed `curator` (knowledge_curator + viewer in `acme`)
    curator_user, curator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="curator",
        display_name="Clara Curator",
        email="curator@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert curator_tok.token is not None
    services.identity.accept_invitation(curator_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=curator_user.id,
        role=PlatformRole.KNOWLEDGE_CURATOR.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )
    rbac.assign(
        admin_principal,
        user_id=curator_user.id,
        role=PlatformRole.VIEWER.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )

    # 5. Seed `outsider` (scenario_author + knowledge_curator in `globex` only)
    outsider_user, outsider_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="outsider",
        display_name="Olivia Outsider",
        email="outsider@globex.invalid",
        tenants=("globex",),
        platform_admin=False,
    )
    assert outsider_tok.token is not None
    services.identity.accept_invitation(outsider_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=outsider_user.id,
        role=PlatformRole.SCENARIO_AUTHOR.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )
    rbac.assign(
        admin_principal,
        user_id=outsider_user.id,
        role=PlatformRole.KNOWLEDGE_CURATOR.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )

    # 6. Seed `evaluator` (evaluator + security_approver in `acme`) via D17 bootstrap
    evaluator_user, evaluator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="evaluator",
        display_name="Evan Evaluator",
        email="evaluator@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert evaluator_tok.token is not None
    services.identity.accept_invitation(evaluator_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=evaluator_user, role="evaluator", tenant="acme")
    rbac.bootstrap_assign(user=evaluator_user, role="security_approver", tenant="acme")

    # 7. Seed `approver` (network_approver + test_owner + template_owner in `acme`)
    approver_user, approver_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="approver",
        display_name="Aria Approver",
        email="approver@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert approver_tok.token is not None
    services.identity.accept_invitation(approver_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=approver_user, role="network_approver", tenant="acme")
    rbac.bootstrap_assign(user=approver_user, role="test_owner", tenant="acme")
    rbac.bootstrap_assign(user=approver_user, role="template_owner", tenant="acme")

    # 8. Seed `vendor` (vendor_operator in `acme`) for POC vendor JIT access
    vendor_user, vendor_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="vendor",
        display_name="Victor Vendor",
        email="vendor@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert vendor_tok.token is not None
    services.identity.accept_invitation(vendor_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=vendor_user, role="vendor_operator", tenant="acme")

    # 8b. Seed tagged per-user IP ranges for provisioning (strict IPAM enforcement)
    for inv_site in services.inventory.sites:
        for user_obj, tenant_name, team_tag in (
            (admin_user, "acme", "team:platform"),
            (operator_user, "acme", "team:ops"),
            (author_user, "acme", "team:authoring"),
            (author_user, "globex", "team:authoring"),
            (outsider_user, "globex", "team:globex"),
            (evaluator_user, "acme", "team:eval"),
            (approver_user, "acme", "team:approvals"),
        ):
            services.ipam.assign_user_ranges_from_site(
                actor=admin_user.id,
                tenant=tenant_name,
                user=user_obj.id,
                site=inv_site,
                tags=(team_tag, f"login:{user_obj.login}"),
            )

    # 9. Seed realistic fake virtualization platform (`lab-east vCenter`) + initial polls (T75)
    #    Keep startup scenarios/instances/knowledge at 0 so existing T64/T60/T62 suites stay intact;
    #    any instance launched during E2E runs on the simulated inventory site automatically maps
    #    its VMs to the owning instance, tenant, owner, and scenario.
    now = services.clock.now()
    east_endpoint = "vcenter-east.lab.internal"
    east_reader = FakeVSphereMonitorReader(
        endpoint=east_endpoint,
        clock=services.clock,
        product_version="8.0.2",
        product_name="VMware vCenter Server (simulated)",
        instance_uuid="e2e-vc-lab-east",
        datacenters=("dc-east",),
        resource_pool_count=3,
        clusters=(
            MonitorCluster(
                name="range-cluster-a",
                datacenter="dc-east",
                host_count=2,
                physical_cores=64,
                cpu_capacity_mhz=153_600,
                cpu_used_mhz=64_512,
                cpu_usage_percent=42.0,
                memory_capacity_mb=524_288,
                memory_used_mb=283_115,
                memory_usage_percent=54.0,
            ),
            MonitorCluster(
                name="mgmt-cluster-b",
                datacenter="dc-east",
                host_count=1,
                physical_cores=32,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=13_824,
                cpu_usage_percent=18.0,
                memory_capacity_mb=262_144,
                memory_used_mb=65_536,
                memory_usage_percent=25.0,
            ),
        ),
        hosts=(
            MonitorHost(
                name="esx-01.lab.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                power_state=HostPowerState.POWERED_ON,
                maintenance_mode=False,
                esxi_version="8.0.2",
                cpu_model="Intel Xeon Gold 6338",
                cpu_sockets=2,
                physical_cores=32,
                logical_threads=64,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=32_256,
                cpu_usage_percent=42.0,
                memory_total_mb=262_144,
                memory_used_mb=152_043,
                memory_usage_percent=58.0,
                uptime_seconds=5_270_400,
                running_vms=1,
                total_vms=1,
            ),
            MonitorHost(
                name="esx-02.lab.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                power_state=HostPowerState.POWERED_ON,
                maintenance_mode=False,
                esxi_version="8.0.2",
                cpu_model="Intel Xeon Gold 6338",
                cpu_sockets=2,
                physical_cores=32,
                logical_threads=64,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=32_256,
                cpu_usage_percent=42.0,
                memory_total_mb=262_144,
                memory_used_mb=131_072,
                memory_usage_percent=50.0,
                uptime_seconds=5_270_400,
                running_vms=1,
                total_vms=1,
            ),
            MonitorHost(
                name="esx-03.lab.internal",
                datacenter="dc-east",
                cluster="mgmt-cluster-b",
                connection_state=HostConnectionState.CONNECTED,
                power_state=HostPowerState.POWERED_ON,
                maintenance_mode=True,
                esxi_version="8.0.2",
                cpu_model="Intel Xeon Gold 6338",
                cpu_sockets=2,
                physical_cores=32,
                logical_threads=64,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=0,
                cpu_usage_percent=0.0,
                memory_total_mb=262_144,
                memory_used_mb=7_864,
                memory_usage_percent=3.0,
                uptime_seconds=1_728_000,
                running_vms=0,
                total_vms=0,
            ),
        ),
        datastores=(
            MonitorDatastore(
                name="vsan-east-01",
                datacenter="dc-east",
                datastore_type="vsan",
                capacity_bytes=20 * 1024**4,
                free_bytes=12 * 1024**4,
                used_bytes=8 * 1024**4,
                used_percent=40.0,
                accessible=True,
                clusters=("range-cluster-a",),
            ),
            MonitorDatastore(
                name="vmfs-mgmt-02",
                datacenter="dc-east",
                datastore_type="VMFS",
                capacity_bytes=8 * 1024**4,
                free_bytes=6 * 1024**4,
                used_bytes=2 * 1024**4,
                used_percent=25.0,
                accessible=True,
                clusters=("mgmt-cluster-b",),
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-infra-01",
                name="vcenter-appliance",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/infrastructure",
                datacenter="dc-east",
                cluster="mgmt-cluster-b",
                host="esx-01.lab.internal",
                resource_pool="Mgmt-Pool",
                vcpu=8,
                memory_mb=24_576,
                storage_provisioned_bytes=500 * 1024**3,
                storage_used_bytes=220 * 1024**3,
                powered_on_since=now - timedelta(days=30),
                running_seconds=30 * 86_400,
                guest_os_family="linuxGuest",
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=None,
            ),
            MonitorVm(
                moid="vm-infra-02",
                name="nsx-manager-01",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/infrastructure",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-02.lab.internal",
                resource_pool="Mgmt-Pool",
                vcpu=6,
                memory_mb=16_384,
                storage_provisioned_bytes=300 * 1024**3,
                storage_used_bytes=140 * 1024**3,
                powered_on_since=now - timedelta(days=14),
                running_seconds=14 * 86_400,
                guest_os_family="linuxGuest",
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=None,
            ),
        ),
        alarms=(
            MonitorAlarm(
                alarm_key="alarm-maint-03",
                entity_kind="host",
                entity_name="esx-03.lab.internal",
                name="Host maintenance schedule active",
                severity=AlarmSeverity.WARNING,
                triggered_at=now - timedelta(minutes=20),
            ),
        ),
    )
    east_reader.plant_event(
        occurred_at=now - timedelta(minutes=15),
        level=EventLevel.INFO,
        entity_kind="host",
        entity_name="esx-03.lab.internal",
        event_id="evt-1001",
        message="Host esx-03.lab.internal entered maintenance mode",
    )
    east_reader.plant_event(
        occurred_at=now - timedelta(minutes=5),
        level=EventLevel.INFO,
        entity_kind="cluster",
        entity_name="range-cluster-a",
        event_id="evt-1002",
        message="DRS load check completed on range-cluster-a",
    )

    if seed_virtualization_instances:
        for tenant_name, op_uid, scn_title, inst_title, vm_moid, vm_name, host_name in (
            (
                "acme",
                operator_user.id,
                "ACME Segmented Range",
                "ACME Active Lab 01",
                "vm-prov-acme-01",
                "acme-waf-01",
                "esx-01.lab.internal",
            ),
            (
                "globex",
                outsider_user.id,
                "Globex Detection Range",
                "Globex Active Lab 01",
                "vm-prov-globex-01",
                "globex-sensor-01",
                "esx-02.lab.internal",
            ),
        ):
            op_principal = Principal(
                id=op_uid,
                tenant=tenant_name,
                kind=PrincipalKind.USER,
                roles=(Role.RANGE_OPERATOR.value, Role.TRAINER.value, Role.TEMPLATE_OWNER.value),
            )
            caller = Caller.of(op_principal)
            seeded_scn = services.scenarios.create_from_template(
                caller,
                template_id="single-vm-sandbox",
                title=scn_title,
                sharing=Sharing(audience=Audience.TENANT, right=Right.USE),
            )
            services.scenarios.submit(caller, seeded_scn.id)
            services.scenarios.approve(caller, seeded_scn.id)
            t0 = services.clock.now() + timedelta(seconds=2)
            ticket = services.instances.launch(
                op_principal,
                LaunchRequest(
                    scenario_id=seeded_scn.id,
                    window=TimeWindow(start=t0, end=t0 + timedelta(hours=8)),
                    title=inst_title,
                ),
            )
            services.instances.run_launch(tenant_name, ticket.instance.id, actor=op_uid)
            east_reader.plant_vm(
                MonitorVm(
                    moid=vm_moid,
                    name=vm_name,
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-east/vm/cyber-range/{ticket.instance.reservation_id}",
                    datacenter="dc-east",
                    cluster="range-cluster-a",
                    host=host_name,
                    resource_pool=f"rp-{ticket.instance.reservation_id}",
                    vcpu=4,
                    memory_mb=8192,
                    storage_provisioned_bytes=40 * 1024**3,
                    storage_used_bytes=18 * 1024**3,
                    powered_on_since=t0 - timedelta(minutes=45),
                    running_seconds=2700,
                    guest_os_family="linuxGuest",
                    tools_status=VmToolsStatus.RUNNING,
                    reservation_id=ticket.instance.reservation_id,
                )
            )

    services.virtualization.readers.register_fake_reader(east_endpoint, east_reader)

    east_conn = services.connections.create(
        admin_principal,
        name="lab-east-vcenter-conn",
        connection_type="vcenter",
        scope=ConnectionScope.PLATFORM,
        endpoint=east_endpoint,
        settings={"username": "svc-monitor@vsphere.local", "datacenter": "dc-east"},
        credential="secret://vcenter/lab/east",
        tls_verify=True,
        description="Read-only monitoring connection for lab-east vCenter",
    )
    services.virtualization.create_platform(
        admin_principal,
        name="lab-east vCenter",
        connection_id=east_conn.id,
        visibility=PlatformVisibility.ALL_TENANTS,
        real_vcenter_opted_in=True,
        confirm_endpoint=east_endpoint,
    )
    for platform in services.virtualization.list_platforms(admin_principal):
        services.virtualization.poll_platform(admin_principal, platform.id)

    return app


def build_header_e2e_app() -> FastAPI:
    return create_app(
        Settings(job_executor="inline", tenant_quotas={"acme": QUOTA}),
        identity_provider=TestHeaderIdentityProvider(),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("session", "test-headers"), default="session")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument(
        "--seed-virtualization-instances",
        action="store_true",
        help="Also pre-seed active instances in acme and globex linked to lab-east vCenter VMs.",
    )
    args = parser.parse_args()

    target_app = (
        build_session_e2e_app(seed_virtualization_instances=args.seed_virtualization_instances)
        if args.mode == "session"
        else build_header_e2e_app()
    )
    uvicorn.run(target_app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
