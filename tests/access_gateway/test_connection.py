"""Criterion 6: the gateway is reached only through its T46 connection; nothing leaks."""

from __future__ import annotations

from cyberrange.access_gateway import HttpGatewayClient
from cyberrange.adapters import ConnectionRef, ReceiptStatus
from cyberrange.connections import (
    ConnectionStatus,
    EnvSecretStore,
    build_connection_service,
    secret_variable,
)
from cyberrange.connections.secrets import tenant_segment
from cyberrange.domain import Principal, RecordingAuditSink, Role, SecretRef

from .harness import MARKER, build, grant_request, req
from .test_live_client import FakeAgent

TENANT = "tenant-a"
SECRET = f"secret://tenants/{tenant_segment(TENANT)}/vpn1"
VAR = secret_variable(SecretRef.parse({"ref": SECRET}))
ADMIN = Principal(id="admin-a", tenant=TENANT, roles=(Role.TENANT_ADMIN.value,))


def wired():
    rig = build()
    audit = RecordingAuditSink()
    connections = build_connection_service(
        clock=rig.clock, ids=rig.ids, audit=audit, environ={VAR: MARKER}
    )
    connections.secrets = EnvSecretStore({VAR: MARKER})
    connection = connections.create(
        ADMIN,
        name="lab-gateway",
        connection_type="vpn_gateway",
        endpoint="gw.lab.invalid:8443",
        settings={"interface": "wg0", "client_pool": "10.250.0.0/28"},
        credential=SECRET,
    )
    agent = FakeAgent()
    agent.gateway = rig.gateway
    seen: list[str] = []

    def clients(target):  # type: ignore[no-untyped-def]
        seen.append(target.ref.connection_id)
        return HttpGatewayClient(target, transport=agent)

    rig.adapter._targets = lambda ref, tenant, new: connections.target_for(
        ref, tenant=tenant, new_launch=new
    )
    rig.adapter._clients = clients
    ref = ConnectionRef(
        connection_id=connection.id,
        connection_type="vpn_gateway",
        secret_version=connection.secret_version,
    )
    return rig, connections, connection, agent, seen, ref, audit


def test_a_grant_reaches_the_gateway_through_the_saved_connection_and_its_secret() -> None:
    rig, _connections, connection, agent, seen, ref, _audit = wired()
    ctx = rig.ctx(tenant=TENANT, connections={"vpn_gateway": ref})
    receipt = rig.adapter.execute(ctx, grant_request("alice"))
    assert receipt.ok, receipt.error
    assert seen and set(seen) == {connection.id}
    assert len(rig.gateway.snapshot()) == 1
    # the token the agent saw is the secret the connection's reference resolves to
    assert agent.requests and all(
        h["Authorization"] == f"Bearer {MARKER}" for _m, _p, h, _b in agent.requests
    )
    blob = "\n".join(
        [repr(receipt), *map(repr, rig.audit.events), *map(repr, rig.provider.inventory())]
    )
    assert MARKER not in blob and "gw.lab.invalid" not in blob


def test_another_tenants_or_a_missing_connection_cannot_be_used() -> None:
    rig, _connections, connection, _agent, seen, ref, _audit = wired()
    foreign = rig.ctx(tenant="globex", connections={"vpn_gateway": ref})
    receipt = rig.adapter.execute(foreign, grant_request("alice"))
    assert (
        receipt.status is ReceiptStatus.REJECTED and receipt.error_code == "connection_ref_missing"
    )
    ghost = ConnectionRef(connection_id="con_999999", connection_type="vpn_gateway")
    receipt = rig.adapter.execute(
        rig.ctx(tenant=TENANT, connections={"vpn_gateway": ghost}), grant_request("alice")
    )
    assert receipt.error_code == "connection_ref_missing"
    assert seen == [] and rig.gateway.snapshot() == ()
    assert connection.id not in repr(receipt)  # no hint about what exists


def test_a_disabled_connection_refuses_new_grants_but_still_serves_teardown() -> None:
    rig, connections, connection, _agent, _seen, ref, _audit = wired()
    ctx = rig.ctx(tenant=TENANT, connections={"vpn_gateway": ref})
    assert rig.adapter.execute(ctx, grant_request("alice")).ok
    connections.set_status(ADMIN, connection.id, ConnectionStatus.DISABLED)
    refused = rig.adapter.execute(ctx, grant_request("bob", ("10.20.1.10/32",)))
    assert refused.error_code == "connection_ref_missing"
    assert len(rig.gateway.snapshot()) == 1
    assert rig.adapter.execute(ctx, req("access.grant.revoke", "r", "alice")).ok
    assert rig.gateway.snapshot() == ()
