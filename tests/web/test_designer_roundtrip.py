"""The designer's save/export contract against the real API (T17, acceptance 2).

The server topology is authoritative; layout hints and sticky notes ride along in ``layout``
and never change the content hash. An exported YAML document loads through the domain model
with the hash of the stored draft.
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
    exported = yaml.safe_dump(stored["topology"], sort_keys=False)  # what the designer exports
    loaded = Topology.parse(yaml.safe_load(exported))
    assert loaded.compute_hash() == stored["content_hash"]
    # without hints the content hash is the same
    assert loaded.without_layout().compute_hash() == stored["content_hash"]


def test_validate_reports_diagnostics_the_designer_badges(client: TestClient) -> None:
    doc = instantiate(client)
    doc["links"][0]["type"] = "tap_mirror"  # an incompatible port/link combination
    result = client.post("/api/v1/topologies/validate", json={"topology": doc}).json()
    assert result["ok"] is False
    flagged = [d for d in result["diagnostics"] if d["code"] == "port_link_incompatible"]
    assert flagged
    for d in result["diagnostics"]:
        assert d["severity"] in {"error", "warning", "info"}
        assert d["nodes"] or d["links"] or d["flow"]  # something the canvas can focus


def test_unauthenticated_requests_are_refused_so_the_designer_asks_for_an_identity() -> None:
    app = create_app(
        Settings(job_executor="inline"), identity_provider=TestHeaderIdentityProvider()
    )
    with TestClient(app) as bare:
        response = bare.get("/api/v1/catalog/components")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"
