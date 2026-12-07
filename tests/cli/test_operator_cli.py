"""T66 acceptance criterion 4: operator CLI commands for scenarios, node definitions,
instances, connections and health, each with success (exit 0) and failure (exit 1) tests,
and strict secret-hiding guarantees (invariants 8, 13)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from cyberrange.api import Settings, build_services
from cyberrange.cli import EXIT_FAILED, EXIT_OK
from cyberrange.connections import ConnectionScope, secret_variable
from cyberrange.connections.secrets import tenant_segment
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    PlatformRole,
    Principal,
    Role,
    SecretRef,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.instances import LaunchRequest
from cyberrange.scenarios import Caller

from .conftest import QUOTA, TENANT, Cli, Deployment

ADMIN = Principal(
    id="usr_admin",
    tenant=TENANT,
    roles=(
        PlatformRole.PLATFORM_ADMIN,
        PlatformRole.SCENARIO_AUTHOR,
        Role.TENANT_ADMIN,
        Role.RANGE_OPERATOR,
        Role.TRAINER,
    ),
)
AUTHOR = Principal(
    id="usr_author",
    tenant=TENANT,
    roles=(PlatformRole.SCENARIO_AUTHOR, Role.TENANT_ADMIN),
)
CALLER = Caller(id="usr_admin", tenant=TENANT, administrator=True)
SECRET_V1 = "CliSecretMarker-V1-8812!"
SECRET_V2 = "CliSecretMarker-V2-9934!"


def _sim_manifest(def_id: str) -> dict[str, Any]:
    return {
        "id": def_id,
        "version": "1.0.0",
        "display_name": f"Box {def_id}",
        "category": "compute",
        "kind": "vm",
        "description": "Simulated appliance for CLI acceptance tests.",
        "ports": [{"id": "mgmt", "type": "management"}],
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string"}},
            "additionalProperties": False,
        },
        "engine": {"name": "simulated", "entry_point": "iac/main.sim.yaml"},
    }


_SIM_FILES = {"iac/main.sim.yaml": b"engine: simulated\noutputs:\n- management_address\n"}


def test_cli_scenarios_list_get_validate_success_and_failure(
    cli: Cli, deployment: Deployment
) -> None:
    s = deployment.services
    scn = s.scenarios.create_from_template(CALLER, template_id="inline-dut", title="CLI Scenario")

    # Register + approve a definition, pin it in a second scenario draft, then deprecate the
    # definition so `cyberrange scenarios validate` detects stale/deprecated pin (exit 1).
    rec = s.definitions.register(AUTHOR, _sim_manifest("legacy-box"), _SIM_FILES)
    s.definitions.submit(AUTHOR, rec.id)
    approved = s.definitions.approve(ADMIN, rec.id)

    stale = s.scenarios.create_blank(CALLER, title="Deprecated Pin Scenario")
    stale = s.scenarios.save_draft(
        CALLER,
        stale.id,
        {
            "schema_version": 1,
            "name": "stale-pin-topo",
            "tenant": TENANT,
            "nodes": [
                {
                    "id": "box-1",
                    "type": "vm",
                    "role": "endpoint",
                    "definition": {
                        "id": approved.definition_id,
                        "version": approved.version,
                        "digest": approved.manifest.digest,
                    },
                    "ports": [{"id": "mgmt", "type": "management"}],
                    "config": {"hostname": "box1"},
                }
            ],
            "links": [],
        },
        expected_version=stale.version,
    )
    s.definitions.deprecate(ADMIN, approved.id, reason="superseded")

    listed = cli("scenarios", "list", "--tenant", TENANT, services_factory=deployment.factory)
    assert listed.code == EXIT_OK
    assert listed.json()["count"] == 2

    got = cli("scenarios", "get", scn.id, "--tenant", TENANT, services_factory=deployment.factory)
    assert got.code == EXIT_OK
    assert got.json()["title"] == "CLI Scenario"

    valid = cli(
        "scenarios", "validate", scn.id, "--tenant", TENANT, services_factory=deployment.factory
    )
    assert valid.code == EXIT_OK and valid.json()["ok"] is True

    # Failure cases -> exit 1
    invalid = cli(
        "scenarios", "validate", stale.id, "--tenant", TENANT, services_factory=deployment.factory
    )
    assert invalid.code == EXIT_FAILED and invalid.json()["ok"] is False

    missing = cli(
        "scenarios",
        "get",
        "scn_999999",
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert missing.code == EXIT_FAILED and missing.json()["error"]["code"] == "scenario_not_found"

    bad_status = cli("scenarios", "list", "--status", "bogus", services_factory=deployment.factory)
    assert bad_status.code == EXIT_FAILED


def test_cli_definitions_list_get_verify_success_and_failure(
    cli: Cli, deployment: Deployment
) -> None:
    s = deployment.services
    listed = cli("definitions", "list", services_factory=deployment.factory)
    assert listed.code == EXIT_OK
    defs = listed.json()["definitions"]
    assert len(defs) >= 8
    assert {d["definition_id"] for d in defs} >= {"vm", "switch", "firewall"}

    got = cli("definitions", "get", "vm", services_factory=deployment.factory)
    assert got.code == EXIT_OK
    assert got.json()["status"] == "approved"

    verified = cli("definitions", "verify", "vm", services_factory=deployment.factory)
    assert verified.code == EXIT_OK and verified.json()["ok"] is True

    # Register an in-review definition -> `verify` exits 1; unknown definition -> exits 1
    draft_rec = s.definitions.register(AUTHOR, _sim_manifest("custom-box"), _SIM_FILES)
    in_review = s.definitions.submit(AUTHOR, draft_rec.id)
    unapproved = cli(
        "definitions",
        "verify",
        in_review.id,
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert unapproved.code == EXIT_FAILED
    assert "status:in_review" in unapproved.json()["problems"]

    unknown = cli("definitions", "get", "no-such-def", services_factory=deployment.factory)
    assert unknown.code == EXIT_FAILED and unknown.json()["error"]["code"] == "definition_not_found"

    bad_status = cli(
        "definitions", "list", "--status", "not_a_status", services_factory=deployment.factory
    )
    assert bad_status.code == EXIT_FAILED


def test_cli_instances_list_get_sweep_teardown_success_and_failure(
    cli: Cli, deployment: Deployment
) -> None:
    s = deployment.services
    scn = s.scenarios.create_from_template(CALLER, template_id="inline-dut", title="Live Lab")
    s.scenarios.submit(CALLER, scn.id)
    s.scenarios.approve(CALLER, scn.id)

    start = deployment.clock.now() + timedelta(minutes=10)
    ticket = s.instances.launch(
        ADMIN,
        LaunchRequest(
            scenario_id=scn.id,
            window=TimeWindow(start=start, end=start + timedelta(hours=2)),
        ),
    )
    s.instances.run_launch(TENANT, ticket.instance.id, actor=ADMIN.id)

    listed = cli("instances", "list", "--state", "active", services_factory=deployment.factory)
    assert listed.code == EXIT_OK
    assert [i["id"] for i in listed.json()["instances"]] == [ticket.instance.id]

    got = cli(
        "instances",
        "get",
        ticket.instance.id,
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert got.code == EXIT_OK
    assert got.json()["state"] == "active" and got.json()["nodes"]

    swept = cli("instances", "sweep", services_factory=deployment.factory)
    assert swept.code == EXIT_OK and swept.json()["ok"] is True

    torn = cli(
        "instances",
        "teardown",
        ticket.instance.id,
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert torn.code == EXIT_OK and torn.json()["state"] == "archived"

    # Failure exit codes (unknown instance -> exit 1; invalid state filter -> exit 1)
    missing = cli(
        "instances",
        "get",
        "ins_999999",
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert missing.code == EXIT_FAILED

    missing_td = cli(
        "instances",
        "teardown",
        "ins_999999",
        "--tenant",
        TENANT,
        services_factory=deployment.factory,
    )
    assert missing_td.code == EXIT_FAILED

    bad_state = cli(
        "instances", "list", "--state", "nonexistent", services_factory=deployment.factory
    )
    assert bad_state.code == EXIT_FAILED


def test_cli_connections_list_get_test_rotate_disable_enable_and_no_secret_leak(
    cli: Cli, tmp_path: Path
) -> None:
    seg = tenant_segment(TENANT)
    cred_ref = SecretRef(ref=f"secret://tenants/{seg}/sim")
    env = {
        secret_variable(cred_ref, 1): SECRET_V1,
        secret_variable(cred_ref, 2): SECRET_V2,
    }
    clock = FixedClock(DEFAULT_EPOCH)
    services = build_services(
        Settings(job_executor="inline", tenant_quotas={TENANT: QUOTA}),
        clock=clock,
        ids=SequentialIdFactory(),
        environ=env,
    )
    dep = Deployment(services, clock)
    try:
        healthy_conn = services.connections.create(
            ADMIN,
            name="sim-healthy",
            connection_type="simulated",
            scope=ConnectionScope.TENANT,
            endpoint="sim.lab.internal",
            settings={"simulate": "healthy"},
        )
        down_conn = services.connections.create(
            ADMIN,
            name="sim-down",
            connection_type="simulated",
            scope=ConnectionScope.TENANT,
            endpoint="down.lab.internal",
            settings={"simulate": "down"},
        )
        vc_conn = services.connections.create(
            ADMIN,
            name="vc-cred",
            connection_type="vcenter",
            scope=ConnectionScope.TENANT,
            endpoint="vc.lab.internal:443",
            settings={"username": "svc-vc"},
            credential=str(cred_ref),
        )

        listed = cli("connections", "list", "--tenant", TENANT, services_factory=dep.factory)
        assert listed.code == EXIT_OK and listed.json()["count"] == 3
        assert SECRET_V1 not in listed.out + listed.err
        assert SECRET_V2 not in listed.out + listed.err

        got = cli("connections", "get", vc_conn.id, services_factory=dep.factory)
        assert got.code == EXIT_OK
        assert got.json()["credential_ref"] == str(cred_ref)
        assert SECRET_V1 not in got.out + got.err

        probe_ok = cli("connections", "test", healthy_conn.id, services_factory=dep.factory)
        assert probe_ok.code == EXIT_OK and probe_ok.json()["status"] == "healthy"

        # Failure: down connection exits 1
        probe_fail = cli("connections", "test", down_conn.id, services_factory=dep.factory)
        assert probe_fail.code == EXIT_FAILED and probe_fail.json()["status"] == "down"

        # Rotate v1 -> v2 succeeds (exit 0); rotating again to unresolved v3 fails (exit 1)
        rot_ok = cli("connections", "rotate", vc_conn.id, services_factory=dep.factory)
        assert rot_ok.code == EXIT_OK and rot_ok.json()["secret_version"] == 2
        assert SECRET_V1 not in rot_ok.out + rot_ok.err
        assert SECRET_V2 not in rot_ok.out + rot_ok.err

        rot_fail = cli("connections", "rotate", vc_conn.id, services_factory=dep.factory)
        assert rot_fail.code == EXIT_FAILED
        assert rot_fail.json()["error"]["code"] == "secret_unresolved"

        # Disable and re-enable
        dis = cli("connections", "disable", healthy_conn.id, services_factory=dep.factory)
        assert dis.code == EXIT_OK and dis.json()["status"] == "disabled"
        en = cli("connections", "enable", healthy_conn.id, services_factory=dep.factory)
        assert en.code == EXIT_OK and en.json()["status"] == "enabled"

        # Unknown connection -> exit 1
        missing = cli("connections", "get", "con_999999", services_factory=dep.factory)
        assert missing.code == EXIT_FAILED
    finally:
        services.close()


def test_cli_health_success_and_failure_exit_codes(cli: Cli, deployment: Deployment) -> None:
    ok = cli("health", services_factory=deployment.factory)
    assert ok.code == EXIT_OK and ok.json()["healthy"] is True

    deployment.services.sites["mock-1"].backend.add(  # type: ignore[attr-defined]
        kind="vm", name="orphan-vm", reservation_id="res_999999", tenant=TENANT
    )
    fail = cli("health", services_factory=deployment.factory)
    assert fail.code == EXIT_FAILED and "orphans" in fail.json()["failed"]
