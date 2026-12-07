"""T57 carries B and C (from the T56 review), through the real composition root: the WireGuard
gateway adapter is registered in the workflow registry where it can serve access steps, a
``vpn_gateway`` connection is tested through the adapter's ``probe()``, and an issued grant is
a peer on the (simulated) gateway. Nothing reaches a network."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from cyberrange.access.testing import sample_scope
from cyberrange.api import Services, Settings, build_services
from cyberrange.connections.secrets import secret_variable, tenant_segment
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AdapterFamily,
    FixedClock,
    Principal,
    Role,
    SecretRef,
    SequentialIdFactory,
)
from cyberrange.inventory import sample_inventory

TENANT = "tenant-a"
SECRET = f"secret://tenants/{tenant_segment(TENANT)}/vpn1"
VAR = secret_variable(SecretRef.parse({"ref": SECRET}))
ADMIN = Principal(id="admin-a", tenant=TENANT, roles=(Role.TENANT_ADMIN.value,))
MARKER = "gw-secret-MARKER-77"


def build(tmp_path: Path, *, access_site: bool = False) -> Services:
    settings = Settings(job_executor="inline")
    if access_site:
        data: dict[str, Any] = sample_inventory("esxi").to_data()
        for site in data["sites"]:
            families = set(site["adapter_families"]) | {"access"}
            site["adapter_families"] = sorted(families)
        path = tmp_path / "inventory.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        settings = Settings(job_executor="inline", inventory_file=path)
    return build_services(
        settings,
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        environ={VAR: MARKER},
    )


def gateway_connection(services: Services) -> Any:
    return services.connections.create(
        ADMIN,
        name="lab-gateway",
        connection_type="vpn_gateway",
        endpoint="gw.lab.invalid:8443",
        settings={"interface": "wg0", "client_pool": "10.250.0.0/28"},
        credential=SECRET,
    )


def test_a_vpn_gateway_connection_is_tested_through_the_adapter_probe(tmp_path: Path) -> None:
    services = build(tmp_path)
    try:
        connection = gateway_connection(services)
        assert "vpn_gateway" in services.connections.adapters
        result = services.connections.test(ADMIN, connection.id)
        # the simulated gateway answers: nothing was dialled, and the answer is the adapter's
        assert result.status.value in ("healthy", "degraded")
        assert result.reason in ("ok", "tls_verification_disabled")
        assert MARKER not in result.model_dump_json()
        gateway: Any = services.vpn_gateway
        assert gateway.calls == ["health"]
    finally:
        services.close()


def test_a_gateway_that_is_down_probes_as_down_with_a_stable_reason(tmp_path: Path) -> None:
    services = build(tmp_path)
    try:
        connection = gateway_connection(services)
        services.vpn_gateway.set_healthy(False)  # type: ignore[attr-defined]
        result = services.connections.test(ADMIN, connection.id)
        assert result.status.value == "down" and result.reason == "unhealthy"
    finally:
        services.close()


def test_the_gateway_adapter_is_registered_where_the_access_family_is_declared(
    tmp_path: Path,
) -> None:
    services = build(tmp_path, access_site=True)
    try:
        registry: Any = services.compiler._registry  # the workflow registry
        found = registry.find(family=AdapterFamily.ACCESS, site=next(iter(services.sites)))
        assert [e.name for e in found] == ["wireguard-gateway"]
    finally:
        services.close()


def test_no_second_access_adapter_is_registered_beside_an_existing_one(tmp_path: Path) -> None:
    services = build(tmp_path)  # the default mock site; whatever access adapter it has stays alone
    try:
        registry: Any = services.compiler._registry
        for site in services.sites:
            assert len(registry.find(family=AdapterFamily.ACCESS, site=site)) <= 1
    finally:
        services.close()


def test_an_issued_grant_is_a_peer_on_the_composed_gateway(tmp_path: Path) -> None:
    services = build(tmp_path)
    try:
        scope = sample_scope()
        spec = next(s for s in scope.requested_grants if s.principal == "alice")
        grant = services.access.issue_grant(scope, spec, actor="issuer")
        keys = {p.public_key for p in services.vpn_gateway.list_peers()}
        assert keys == {grant.public_key}
        sessions = services.vpn_sessions.list_for(ADMIN)
        assert [s.peer_present for s in sessions] == [True]
    finally:
        services.close()


def test_access_service_and_gateway_adapter_share_the_default_key_provider(tmp_path: Path) -> None:
    services = build(tmp_path, access_site=True)
    try:
        probe_adapter: Any = services.connections.adapters["vpn_gateway"]
        site = next(iter(services.sites))
        registry: Any = services.compiler._registry
        (entry,) = registry.find(family=AdapterFamily.ACCESS, site=site)
        site_adapter: Any = registry.get(entry.name, site=site).adapter
        assert probe_adapter._keys is services.access._keys
        assert site_adapter._keys is services.access._keys
    finally:
        services.close()
