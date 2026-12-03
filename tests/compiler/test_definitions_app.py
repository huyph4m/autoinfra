"""T44 through the application: a topology that pins node definitions validates, is approved
and compiles through the real composition root (registry, chained approvals, per-tenant
definition lookup all wired in ``build_services``)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.catalog import starter_packages
from cyberrange.compiler import ExecutionPlan
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams

QUOTA = {
    "vcpu": 1000,
    "memory_mb": 10_000_000,
    "storage_gb": 1_000_000,
    "physical_duts": 20,
    "generator_ports": 20,
    "licenses": 20,
    "access_grants": 20,
}


def headers(identity: str, roles: str, tenant: str = "tenant-a") -> dict[str, str]:
    return {"X-Test-Principal": identity, "X-Test-Tenant": tenant, "X-Test-Roles": roles}


AUTHOR = headers("author-1", "template_owner,trainer")
TRAINER = headers("trainer-1", "trainer")
OPERATOR = headers("operator-1", "range_operator")


def client() -> TestClient:
    app = create_app(
        Settings(
            identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1)),
            tenant_quotas={"tenant-a": QUOTA, "tenant-b": QUOTA},
        ),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        identity_provider=TestHeaderIdentityProvider(),
    )
    return TestClient(app, raise_server_exceptions=False)


def document(pins: dict[str, Any], **vm: Any) -> dict[str, Any]:
    box: dict[str, Any] = {
        "id": "box",
        "type": "vm",
        "role": "endpoint",
        "definition": pins["vm"].to_data(),
        "config": {"hostname": "box", "template": "base-image"},
        "ports": [{"id": "eth0", "type": "data"}],
    }
    box.update(vm)
    return {
        "schema_version": 1,
        "name": "pinned",
        "nodes": [
            box,
            {
                "id": "sw",
                "type": "switch",
                "role": "forwarding",
                "definition": pins["switch"].to_data(),
                "config": {"hostname": "sw"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
        ],
        "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["box:eth0", "sw:eth0"]}],
    }


PINS = {p.manifest.id: p.manifest.pin() for p in starter_packages()}


def test_pinned_topology_validates_approves_and_compiles_through_the_app() -> None:
    with client() as http:
        base = "/api/v1"
        ok = http.post(
            f"{base}/topologies/validate", headers=AUTHOR, json={"topology": document(PINS)}
        )
        assert ok.status_code == 200 and ok.json()["diagnostics"] == [], ok.text

        created = http.post(f"{base}/topologies", headers=AUTHOR, json={"topology": document(PINS)})
        assert created.status_code == 201, created.text
        approved = http.post(
            f"{base}/revisions/{created.json()['id']}/approve",
            headers=AUTHOR,
            json={"comment": "ok"},
        )
        assert approved.status_code == 200, approved.text

        start = DEFAULT_EPOCH + timedelta(days=1)
        window = {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}
        reserved = http.post(
            f"{base}/reservations",
            headers=TRAINER,
            json={"revision_id": approved.json()["id"], "window": window},
        )
        assert reserved.status_code == 201, reserved.text
        reservation_id = reserved.json()["id"]
        services = http.app.state.services
        record = services.reservations.get(reservation_id)
        assert record.reservation.expiry.max_extensions > 0  # criterion 6 through the app

        plan = http.get(f"{base}/reservations/{reservation_id}/plan", headers=TRAINER)
        assert plan.status_code == 200, plan.text
        stored = services.api_store.get_execution_plan(reservation_id)
        assert stored is not None
        pinned = {s.realisation.definition for s in stored.steps if s.realisation}
        assert pinned == {PINS["vm"], PINS["switch"]}
        assert {e.node for e in stored.expected_results} == {"box", "sw"}
        assert ExecutionPlan.parse(stored.to_data()) == stored  # survives serialisation


def test_bad_pins_are_refused_through_the_app_before_anything_is_stored() -> None:
    with client() as http:
        base = "/api/v1"
        bad = document(PINS, config={"hostname": "box"})  # required `template` missing
        report = http.post(f"{base}/topologies/validate", headers=AUTHOR, json={"topology": bad})
        codes = {d["code"]: d for d in report.json()["diagnostics"]}
        assert codes["definition_parameter_invalid"]["field"] == "config.template"
        assert codes["definition_parameter_invalid"]["nodes"] == ["box"]
        created = http.post(f"{base}/topologies", headers=AUTHOR, json={"topology": bad})
        revision_id = created.json()["id"]
        refused = http.post(
            f"{base}/revisions/{revision_id}/approve", headers=AUTHOR, json={"comment": "x"}
        )
        assert refused.status_code == 422
        assert refused.json()["code"] == "revision_has_errors"
        unknown = document(PINS)
        unknown["nodes"][0]["definition"]["version"] = "9.9.9"
        listed = http.post(
            f"{base}/topologies/validate", headers=AUTHOR, json={"topology": unknown}
        )
        assert "definition_unknown" in {d["code"] for d in listed.json()["diagnostics"]}
