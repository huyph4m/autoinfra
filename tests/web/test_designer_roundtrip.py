"""The designer's save/export/diagnostics contract against the real API (T17 + T54).

The server scenario & topology revisions are authoritative; layout hints and sticky notes live
outside the topology content hash (``PUT /scenarios/{id}/layout`` never mutates ``topology_hash``
or ``version``), stale draft saves return ``409 version_conflict`` naming ``current_version``,
and T44 node-definition diagnostics name the exact ``nodes``, ``field`` and ``ports``.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from cyberrange.api import create_app
from cyberrange.api.settings import Settings
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import Topology

HEADERS = {
    "X-Test-Principal": "designer-user",
    "X-Test-Tenant": "acme",
    "X-Test-Roles": "template_owner,tenant_admin",
    "X-Test-Projects": "p1",
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(
        Settings(job_executor="inline"), identity_provider=TestHeaderIdentityProvider()
    )
    with TestClient(app, headers=HEADERS) as c:
        yield c


def instantiate(client: TestClient) -> dict[str, Any]:
    response = client.post(
        "/api/v1/catalog/templates/inline-dut/instantiate", json={"variables": {}, "name": "t"}
    )
    assert response.status_code == 200
    return response.json()["topology"]


def with_layout(doc: dict[str, Any], dx: float) -> dict[str, Any]:
    doc = copy.deepcopy(doc)
    doc["layout"] = {
        "nodes": {n["id"]: {"x": dx + i * 40.0, "y": i * 10.0} for i, n in enumerate(doc["nodes"])},
        "notes": [
            {"id": "note-1", "text": "design intent", "x": dx, "y": -80.0, "color": "yellow"}
        ],
        "view": {"zoom": 0.8},
    }
    return doc


def test_layout_and_notes_are_stored_but_never_hashed(client: TestClient) -> None:
    doc = instantiate(client)
    first = client.post("/api/v1/topologies", json={"topology": with_layout(doc, 0)})
    assert first.status_code == 201
    rev = first.json()
    moved = client.put(
        f"/api/v1/revisions/{rev['id']}", json={"topology": with_layout(doc, 500)}
    ).json()
    assert moved["content_hash"] == rev["content_hash"]
    assert moved["topology"]["layout"]["nodes"] != rev["topology"]["layout"]["nodes"]

    extra_note = with_layout(doc, 500)
    extra_note["layout"]["notes"].append({"id": "note-2", "text": "another", "x": 1, "y": 2})
    noted = client.put(f"/api/v1/revisions/{rev['id']}", json={"topology": extra_note}).json()
    assert noted["content_hash"] == rev["content_hash"]
    assert len(noted["topology"]["layout"]["notes"]) == 2


def test_a_content_change_changes_the_hash_and_the_diff_ignores_layout(client: TestClient) -> None:
    doc = instantiate(client)
    base = client.post("/api/v1/topologies", json={"topology": with_layout(doc, 0)}).json()
    layout_only = client.post(
        f"/api/v1/topologies/{base['topology_id']}/revisions",
        json={"topology": with_layout(doc, 900), "parent_revision_id": base["id"]},
    ).json()
    assert layout_only["content_hash"] == base["content_hash"]
    diff = client.get(f"/api/v1/revisions/{layout_only['id']}/diff", params={"against": base["id"]})
    assert diff.json()["is_empty"] is True

    edited = with_layout(doc, 0)
    edited["nodes"][0]["label"] = "renamed in the designer"
    changed = client.post(
        f"/api/v1/topologies/{base['topology_id']}/revisions",
        json={"topology": edited, "parent_revision_id": base["id"]},
    ).json()
    assert changed["content_hash"] != base["content_hash"]
    diff = client.get(f"/api/v1/revisions/{changed['id']}/diff", params={"against": base["id"]})
    assert diff.json()["is_empty"] is False


def test_exported_yaml_loads_through_the_domain_model_with_the_stored_hash(
    client: TestClient,
) -> None:
    doc = with_layout(instantiate(client), 120)
    rev = client.post("/api/v1/topologies", json={"topology": doc}).json()
    stored = client.get(f"/api/v1/revisions/{rev['id']}").json()
    exported = yaml.safe_dump(stored["topology"], sort_keys=False)
    loaded = Topology.parse(yaml.safe_load(exported))
    assert loaded.compute_hash() == stored["content_hash"]
    assert loaded.without_layout().compute_hash() == stored["content_hash"]


def test_validate_reports_diagnostics_the_designer_badges(client: TestClient) -> None:
    doc = instantiate(client)
    doc["links"][0]["type"] = "tap_mirror"
    result = client.post("/api/v1/topologies/validate", json={"topology": doc}).json()
    assert result["ok"] is False
    flagged = [d for d in result["diagnostics"] if d["code"] == "port_link_incompatible"]
    assert flagged
    for d in result["diagnostics"]:
        assert d["severity"] in {"error", "warning", "info"}
        assert d["nodes"] or d["links"] or d["flow"]


def test_unauthenticated_requests_are_refused_so_the_designer_asks_for_an_identity() -> None:
    app = create_app(
        Settings(job_executor="inline"), identity_provider=TestHeaderIdentityProvider()
    )
    with TestClient(app) as bare:
        response = bare.get("/api/v1/definitions/palette")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_t54_palette_scenario_layout_conflict_and_definition_diagnostics(
    client: TestClient,
) -> None:
    palette_resp = client.get("/api/v1/definitions/palette")
    assert palette_resp.status_code == 200
    items = [item for cat in palette_resp.json()["categories"] for item in cat["items"]]
    by_id = {item["definition_id"]: item for item in items}
    assert {
        "switch",
        "router",
        "firewall",
        "waf",
        "proxy",
        "vm",
        "docker-container",
        "workstation",
    } <= set(by_id)

    sw_pin = by_id["switch"]["pin"]
    ws_pin = by_id["workstation"]["pin"]

    topo = {
        "name": "T54 Roundtrip Scenario",
        "nodes": [
            {
                "id": "sw1",
                "type": "switch",
                "role": "forwarding",
                "plane": "lab_data",
                "definition": sw_pin,
                "ports": [{"id": "eth0", "type": "data"}],
                "config": {"hostname": "sw1", "mtu": 1500, "spanning_tree": True},
            },
            {
                "id": "ws1",
                "type": "endpoint",
                "role": "endpoint",
                "plane": "lab_data",
                "definition": ws_pin,
                "ports": [{"id": "eth0", "type": "data", "address": "10.10.0.10/24"}],
                "config": {"hostname": "ws1", "os_family": "linux", "desktop": True},
            },
        ],
        "links": [
            {
                "id": "l-sw1-ws1",
                "type": "l2_segment",
                "plane": "lab_data",
                "endpoints": ["sw1:eth0", "ws1:eth0"],
            }
        ],
    }

    created = client.post(
        "/api/v1/scenarios",
        json={
            "title": "T54 Roundtrip Scenario",
            "topology": topo,
            "layout": {
                "nodes": {"sw1": {"x": 100, "y": 120}, "ws1": {"x": 420, "y": 120}},
                "notes": [{"id": "n1", "text": "initial", "x": 50, "y": 20, "color": "yellow"}],
                "view": {"zoom": 1.0},
            },
        },
        headers={"Idempotency-Key": "t54-roundtrip-1"},
    )
    assert created.status_code == 201
    scn = created.json()
    assert scn["validation"]["ok"] is True
    hash_before = scn["topology_hash"]
    ver_before = scn["version"]

    # Layout save never changes topology_hash or content version
    moved = client.put(
        f"/api/v1/scenarios/{scn['id']}/layout",
        json={
            "layout": {
                "nodes": {"sw1": {"x": 280, "y": 300}, "ws1": {"x": 620, "y": 300}},
                "notes": [
                    {"id": "n1", "text": "moved", "x": 90, "y": 40, "color": "blue"},
                    {"id": "n2", "text": "second", "x": 190, "y": 40, "color": "green"},
                ],
                "view": {"zoom": 0.9},
            },
            "expected_layout_version": scn["layout_version"],
        },
    )
    assert moved.status_code == 200
    assert moved.json()["topology_hash"] == hash_before
    assert moved.json()["version"] == ver_before
    assert len(moved.json()["layout"]["notes"]) == 2

    # Content save bumps version; stale expected_version yields 409 naming current_version
    topo_v2 = copy.deepcopy(topo)
    topo_v2["nodes"][0]["label"] = "Updated Switch"
    draft_v2 = client.put(
        f"/api/v1/scenarios/{scn['id']}/draft",
        json={"topology": topo_v2, "expected_version": ver_before},
    )
    assert draft_v2.status_code == 200
    assert draft_v2.json()["version"] == ver_before + 1

    stale = client.put(
        f"/api/v1/scenarios/{scn['id']}/draft",
        json={"topology": topo_v2, "expected_version": ver_before},
    )
    assert stale.status_code == 409
    stale_body = stale.json()
    assert stale_body["code"] == "version_conflict"
    assert stale_body["details"]["current_version"] == ver_before + 1

    # T44 diagnostics report exact node, field, and port
    invalid_topo = copy.deepcopy(topo)
    invalid_topo["nodes"][0]["config"]["mtu"] = 100  # below min 576
    invalid_topo["nodes"][0]["ports"].append({"id": "undeclared0", "type": "data"})
    invalid_topo["nodes"].append(
        {
            "id": "ghost1",
            "type": "vm",
            "role": "endpoint",
            "plane": "lab_data",
            "definition": {
                "id": "missing-def",
                "version": "9.9.9",
                "digest": sw_pin["digest"],
            },
            "ports": [],
            "config": {},
        }
    )
    diag_resp = client.post("/api/v1/topologies/validate", json={"topology": invalid_topo})
    assert diag_resp.status_code == 200
    diags = diag_resp.json()["diagnostics"]
    by_code = {d["code"]: d for d in diags}
    assert by_code["definition_parameter_invalid"]["nodes"] == ["sw1"]
    assert by_code["definition_parameter_invalid"]["field"] == "config.mtu"
    assert by_code["definition_port_undeclared"]["nodes"] == ["sw1"]
    assert by_code["definition_port_undeclared"]["ports"] == ["sw1:undeclared0"]
    assert by_code["definition_port_undeclared"]["field"] == "ports.undeclared0"
    assert by_code["definition_unknown"]["nodes"] == ["ghost1"]
    assert by_code["definition_unknown"]["field"] == "definition"
