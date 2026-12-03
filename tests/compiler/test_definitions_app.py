"""T44 through the application: a topology that pins node definitions validates, is approved
and compiles through the real composition root (registry, chained approvals, per-tenant
definition lookup all wired in ``build_services``)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.catalog import starter_packages
from cyberrange.compiler import CompilationError, ExecutionPlan
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    Principal,
    SequentialIdFactory,
    TimeWindow,
    Topology,
)
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.topology import ApprovalState, RevisionStatus

from .topologies import approved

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


# ------------------------------------------------ tenant-private definitions (round 1)


def _private_pin(http: TestClient) -> Any:
    """Register and approve tenant-a's own definition (visibility ``tenant``) in the app's
    registry, as an author and a different approver."""
    registry = http.app.state.services.definitions
    author = Principal(id="author-1", tenant="tenant-a", roles=("template_owner",))
    approver = Principal(id="approver-1", tenant="tenant-a", roles=("security_approver",))
    manifest = {
        "id": "acme-box",
        "version": "1.0.0",
        "display_name": "Acme box",
        "category": "lab",
        "kind": "vm",
        "ports": [{"id": "eth0", "type": "data"}],
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string", "format": "hostname"}},
            "required": ["hostname"],
            "additionalProperties": False,
        },
        "engine": {
            "name": "simulated",
            "entry_point": "iac/main.sim.yaml",
            "inputs": ["hostname"],
            "outputs": ["management_address"],
        },
    }
    files = {
        "iac/main.sim.yaml": b"engine: simulated\nnode_kind: vm\noutputs:\n- management_address\n"
    }
    record = registry.register(author, manifest, files)
    registry.submit(author, record.id)
    return registry.approve(approver, record.id).manifest.pin()


def private_document(
    pin: Any, definition_id: str | None = None, component: bool = False
) -> dict[str, Any]:
    pin_data = pin.to_data()
    if definition_id is not None:
        pin_data["id"] = definition_id
    box_extra = {"component": pin.id} if component else {}
    return {
        "schema_version": 1,
        "name": "private",
        "nodes": [
            {
                "id": "box",
                "type": "vm",
                "role": "endpoint",
                "definition": pin_data,
                **box_extra,
                "config": {"hostname": "box"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
            {
                "id": "sw",
                "type": "switch",
                "role": "forwarding",
                "definition": PINS["switch"].to_data(),
                "config": {"hostname": "sw"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
        ],
        "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["box:eth0", "sw:eth0"]}],
    }


def test_a_tenants_private_approved_definition_validates_approves_and_compiles() -> None:
    with client() as http:
        base = "/api/v1"
        pin = _private_pin(http)
        # the component approval check needs the tenant's view of the registry: the platform
        # scope does not know the tenant's private definition at all
        registry = http.app.state.services.definitions
        assert registry.component_state("acme-box") is ApprovalState.UNKNOWN
        assert (
            registry.lookup(tenant="tenant-a").component_state("acme-box") is ApprovalState.APPROVED
        )
        doc = private_document(pin, component=True)
        ok = http.post(f"{base}/topologies/validate", headers=AUTHOR, json={"topology": doc})
        assert ok.status_code == 200 and ok.json()["diagnostics"] == [], ok.text
        created = http.post(f"{base}/topologies", headers=AUTHOR, json={"topology": doc})
        approved = http.post(
            f"{base}/revisions/{created.json()['id']}/approve", headers=AUTHOR, json={}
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
        plan = http.app.state.services.api_store.get_execution_plan(reserved.json()["id"])
        assert pin in {s.realisation.definition for s in plan.steps if s.realisation}


def test_another_tenant_sees_the_same_pin_exactly_as_a_missing_definition() -> None:
    with client() as http:
        base = "/api/v1"
        pin = _private_pin(http)
        services = http.app.state.services
        other_author = headers("author-b", "template_owner,trainer", "tenant-b")
        mine = http.post(
            f"{base}/topologies/validate",
            headers=other_author,
            json={"topology": private_document(pin)},
        ).json()["diagnostics"]
        ghost = http.post(
            f"{base}/topologies/validate",
            headers=other_author,
            json={"topology": private_document(pin, "ghost")},
        ).json()["diagnostics"]
        assert [d["code"] for d in mine] == ["definition_unknown"]
        assert [(d["code"], d["field"], d["nodes"]) for d in mine] == [
            (d["code"], d["field"], d["nodes"]) for d in ghost
        ]
        assert mine[0]["message"].replace("acme-box", "ghost") == ghost[0]["message"]
        # nothing is approved or reserved for the other tenant
        created = http.post(
            f"{base}/topologies", headers=other_author, json={"topology": private_document(pin)}
        )
        refused = http.post(
            f"{base}/revisions/{created.json()['id']}/approve", headers=other_author, json={}
        )
        assert refused.status_code == 422 and refused.json()["code"] == "revision_has_errors"
        assert services.revisions.list(tenant="tenant-b", status=RevisionStatus.APPROVED) == ()
        # and the compiler refuses the same pin for that tenant before any side effect
        topology = Topology.parse({**private_document(pin), "tenant": "tenant-b"})
        with pytest.raises(CompilationError) as info:
            services.compiler.compile(
                approved(topology),
                window=TimeWindow(
                    start=DEFAULT_EPOCH + timedelta(days=1), end=DEFAULT_EPOCH + timedelta(days=2)
                ),
                actor="author-b",
            )
        assert info.value.code == "definition_unknown"
        assert services.reservations.list(tenant="tenant-b") == ()
