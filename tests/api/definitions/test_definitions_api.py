"""The /definitions routes (T43): lifecycle, palette, export/import, scoping, screening."""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.catalog import starter_packages
from cyberrange.catalog.package import ICON_FILE
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory

from .conftest import (
    APPROVER,
    AUTHOR,
    MARKER,
    OTHER_APPROVER,
    OTHER_AUTHOR,
    READER,
    SIM,
    Api,
    Who,
    register_body,
    sample_manifest,
)


def registered(api: Api, **over) -> dict:
    response = api.post("", AUTHOR, register_body(**over))
    assert response.status_code == 201, response.text
    assert response.headers["location"].endswith(response.json()["id"])
    return response.json()


def approve_flow(api: Api, record: dict) -> dict:
    assert api.post(f"/{record['id']}/submit", AUTHOR).status_code == 200
    response = api.post(f"/{record['id']}/approve", APPROVER)
    assert response.status_code == 200, response.text
    return response.json()


def test_every_route_needs_an_identity(api: Api) -> None:
    for method, path in [
        ("GET", ""),
        ("GET", "/palette"),
        ("GET", "/ndf_000001"),
        ("POST", ""),
        ("POST", "/import"),
        ("POST", "/ndf_000001/submit"),
        ("POST", "/ndf_000001/approve"),
        ("POST", "/ndf_000001/deprecate"),
        ("GET", "/ndf_000001/export"),
        ("GET", "/ndf_000001/icon"),
    ]:
        assert api.call(method, path).status_code == 401, (method, path)


def test_the_lifecycle_over_http(api: Api) -> None:
    record = registered(api)
    assert record["status"] == "draft" and record["author"] == "author-1"
    assert api.post(f"/{record['id']}/approve", APPROVER).status_code == 409  # not in review
    submitted = api.post(f"/{record['id']}/submit", AUTHOR).json()
    assert submitted["status"] == "in_review"
    approved = api.post(f"/{record['id']}/approve", APPROVER).json()
    assert approved["status"] == "approved" and approved["approved_by"] == "approver-1"
    assert approved["digest"] == record["digest"]  # approval never changes the pinned digest
    deprecated = api.post(f"/{record['id']}/deprecate", AUTHOR, {"reason": "old"}).json()
    assert deprecated["status"] == "deprecated" and deprecated["deprecation_reason"] == "old"
    listed = api.get("", READER, params={"status": "deprecated"}).json()
    assert [i["definition_id"] for i in listed["items"]] == ["acme-sensor"]
    actions = [r.event.action for r in api.registry._audit.records()]  # type: ignore[attr-defined]
    assert actions.count("definition.approve") == 9  # eight starters + this one
    assert "definition.deprecate" in actions


def test_an_author_cannot_approve_their_own_definition(api: Api) -> None:
    both = Who("dual", "viewer,acme.definition_author,acme.definition_approver")
    from .conftest import PERMISSIONS

    PERMISSIONS["acme.dual"] = (
        PERMISSIONS["acme.definition_author"] | PERMISSIONS["acme.definition_approver"]
    )
    try:
        both = Who("dual", "viewer,acme.dual")
        record = api.post("", both, register_body()).json()
        api.post(f"/{record['id']}/submit", both)
        response = api.post(f"/{record['id']}/approve", both)
        assert response.status_code == 403
        assert response.json()["code"] == "definition_self_approval"
        assert api.get(f"/{record['id']}", both).json()["status"] == "in_review"
    finally:
        del PERMISSIONS["acme.dual"]


def test_permissions_are_enforced(api: Api) -> None:
    assert api.post("", READER, register_body()).status_code == 403
    record = registered(api)
    api.post(f"/{record['id']}/submit", AUTHOR)
    assert api.post(f"/{record['id']}/approve", AUTHOR).status_code == 403
    assert api.post(f"/{record['id']}/approve", READER).status_code == 403
    assert api.post(f"/{record['id']}/submit", READER).status_code == 403
    assert api.post(f"/{record['id']}/deprecate", READER).status_code == 403
    assert api.get(f"/{record['id']}/export", READER).status_code == 403
    assert api.post("/import", READER, content=b"PK\x03\x04").status_code == 403
    nobody = Who("nobody", "acme.nothing")
    assert api.get("/palette", nobody).status_code == 403  # no catalog.view


def test_the_palette_lists_the_starters_by_category_and_searches(api: Api) -> None:
    body = api.get("/palette", READER).json()
    assert body["count"] == 8
    cats = {c["category"]: [i["definition_id"] for i in c["items"]] for c in body["categories"]}
    assert cats == {
        "compute": ["docker-container", "vm"],
        "endpoints": ["workstation"],
        "network": ["router", "switch"],
        "security": ["firewall", "proxy", "waf"],
    }
    item = body["categories"][0]["items"][0]
    assert item["icon"] == {"path": "icon.png", "media_type": "image/png"}
    assert (
        item["keywords"] and item["parameter_schema"] and item["pin"]["id"] == item["definition_id"]
    )
    found = api.get("/palette", READER, params={"q": "proxy"}).json()
    assert [i["definition_id"] for c in found["categories"] for i in c["items"]] == ["proxy"]
    only = api.get("/palette", READER, params={"category": "network"}).json()
    assert [c["category"] for c in only["categories"]] == ["network"]
    assert api.get("/palette", READER, params={"q": "zzzz"}).json() == {
        "categories": [],
        "count": 0,
    }


def test_iac_content_is_never_returned_without_manage(api: Api) -> None:
    record = registered(api)
    approve_flow(api, record)
    starter = next(i for i in api.get("", READER).json()["items"] if i["definition_id"] == "switch")
    for who in (READER, APPROVER):
        texts = [
            api.get("/palette", who).text,
            api.get("", who).text,
            api.get(f"/{record['id']}", who).text,
            api.get(f"/{starter['id']}", who).text,
        ]
        for text in texts:
            assert "iac/" not in text and "main.sim" not in text and "engine: simulated" not in text
        assert api.get(f"/{record['id']}", who).json()["engine"] == {"name": "simulated"}
        assert api.get(f"/{record['id']}/export", who).status_code == 403
    managed = api.get(f"/{record['id']}", AUTHOR).json()
    assert [f["path"] for f in managed["files"]] == ["iac/main.sim.yaml"]
    assert managed["engine"]["entry_point"] == "iac/main.sim.yaml"


def test_export_then_import_reproduces_the_digest(api: Api) -> None:
    icon = base64.b64encode(starter_packages()[0].files[ICON_FILE]).decode()
    record = registered(api, icon_base64=icon)
    approve_flow(api, record)
    exported = api.get(f"/{record['id']}/export", AUTHOR)
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    assert exported.headers["x-content-type-options"] == "nosniff"
    assert 'filename="acme-sensor-1.0.0.zip"' in exported.headers["content-disposition"]
    imported = api.post(
        "/import",
        OTHER_AUTHOR,
        content=exported.content,
        headers={"Content-Type": "application/zip"},
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["package_digest"] == record["package_digest"]
    assert body["digest"] == record["digest"]
    assert body["status"] == "draft" and body["scope"] == "tenant"
    # export is deterministic, and the other tenant's copy exports to the same bytes
    again = api.get(f"/{body['id']}/export", OTHER_AUTHOR)
    assert again.content == exported.content


def test_hostile_imports_are_rejected(api: Api) -> None:
    def post(data: bytes):
        return api.post("/import", AUTHOR, content=data)

    assert post(b"not a zip").json()["code"] == "package_archive_invalid"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("manifest.yaml", "a: 1\n")
        z.writestr("../escape.txt", "x")
    assert post(buffer.getvalue()).json()["code"] in {
        "package_path_traversal",
        "package_path_invalid",
    }
    limit = api.registry.limits.max_archive_bytes
    big = post(b"PK\x03\x04" + b"0" * (limit + 10))
    assert big.status_code == 422 and big.json()["code"] == "package_too_large"
    assert api.get("", AUTHOR).json()["count"] == 8  # nothing was registered


def test_screening_errors_are_precise_and_never_echo_a_secret(api: Api) -> None:
    bad = register_body(files={"iac/main.sim.yaml": SIM, "iac/main.tf": f'password = "{MARKER}"\n'})
    response = api.post("", AUTHOR, bad)
    assert response.status_code == 422
    assert response.json()["code"] == "package_secret_found"
    assert response.json()["details"]["findings"][0] == {
        "code": "secret_requires_ref",
        "path": "iac/main.tf",
        "line": 1,
    }
    assert MARKER not in response.text
    cases = {
        "package_file_type_forbidden": {"iac/run.sh": "echo"},
        "package_path_traversal": {"iac/../x.txt": "x"},
        "package_content_invalid": {"iac/a.json": "{nope"},
        "package_path_invalid": {"/abs.txt": "x"},
    }
    for code, extra in cases.items():
        r = api.post("", AUTHOR, register_body(files={"iac/main.sim.yaml": SIM, **extra}))
        assert r.status_code == 422 and r.json()["code"] == code, (code, r.text)
    schema = {"type": "object", "properties": {"n": {"type": "integer", "multipleOf": 2}}}
    r = api.post("", AUTHOR, register_body(manifest=sample_manifest(parameter_schema=schema)))
    assert r.json()["code"] == "unsupported_schema_keyword"
    r = api.post("", AUTHOR, register_body(manifest=sample_manifest(kind="spaceship")))
    assert r.json()["code"] == "package_manifest_invalid"
    assert any(e["loc"] == "kind" for e in r.json()["details"]["errors"])
    r = api.post("", AUTHOR, register_body(icon_base64="@@@"))
    assert r.json()["code"] == "package_content_invalid"
    r = api.post("", AUTHOR, register_body(icon_base64=base64.b64encode(b"<svg/>").decode()))
    assert r.json()["code"] == "package_content_invalid"
    assert api.post("", AUTHOR, {"manifest": {}, "surprise": 1}).status_code == 422
    audit_text = json.dumps(
        [e.to_data() for e in [r.event for r in api.registry._audit.records()]], default=str
    )  # type: ignore[attr-defined]
    assert MARKER not in audit_text


def test_changed_content_under_an_existing_version_is_a_conflict(api: Api) -> None:
    registered(api)
    changed = register_body(files={"iac/main.sim.yaml": SIM + "# changed\n"})
    response = api.post("", AUTHOR, changed)
    assert response.status_code == 409 and response.json()["code"] == "definition_version_immutable"
    again = api.post("", AUTHOR, register_body())  # the identical package is idempotent
    assert again.status_code == 201


def test_another_tenant_gets_the_same_404_as_for_a_missing_definition(api: Api) -> None:
    record = registered(api)
    approve_flow(api, record)
    missing = api.get("/ndf_zzzzzz", OTHER_AUTHOR)
    for call in (
        api.get(f"/{record['id']}", OTHER_AUTHOR),
        api.get(f"/{record['id']}/icon", OTHER_AUTHOR),
        api.get(f"/{record['id']}/export", OTHER_AUTHOR),
        api.post(f"/{record['id']}/approve", OTHER_APPROVER),
        api.post(f"/{record['id']}/submit", OTHER_AUTHOR),
        api.post(f"/{record['id']}/deprecate", OTHER_AUTHOR),
    ):
        assert call.status_code == 404, call.text
    assert api.get(f"/{record['id']}", OTHER_AUTHOR).json()["code"] == missing.json()["code"]
    assert api.get("/not-an-id", AUTHOR).status_code == 404
    assert "acme-sensor" not in api.get("", OTHER_AUTHOR).text
    assert "acme-sensor" not in api.get("/palette", OTHER_AUTHOR).text
    assert api.get("/palette", OTHER_AUTHOR).json()["count"] == 8  # the platform starters


def test_the_palette_offers_approved_definitions_only(api: Api) -> None:
    record = registered(api)
    assert "acme-sensor" not in api.get("/palette", AUTHOR).text
    approve_flow(api, record)
    assert "acme-sensor" in api.get("/palette", READER).text
    api.post(f"/{record['id']}/deprecate", AUTHOR)
    assert "acme-sensor" not in api.get("/palette", READER).text


def test_icon_and_readme_are_served_safely(api: Api) -> None:
    switch = next(i for i in api.get("", READER).json()["items"] if i["definition_id"] == "switch")
    icon = api.get(f"/{switch['id']}/icon", READER)
    assert icon.status_code == 200 and icon.headers["content-type"] == "image/png"
    assert icon.headers["x-content-type-options"] == "nosniff"
    assert icon.content.startswith(b"\x89PNG")
    readme = api.get(f"/{switch['id']}/readme", READER)
    assert readme.headers["content-type"].startswith("text/plain")
    assert readme.headers["content-security-policy"] == "sandbox"
    plain = registered(api)  # no icon in this package
    assert api.get(f"/{plain['id']}/icon", AUTHOR).status_code == 404


def test_the_default_registry_is_built_on_demand_with_the_starters(tmp_path: Path) -> None:
    """No injected registry or permissions: the shipped catalog and real roles drive it."""
    app = create_app(
        Settings(job_executor="inline", storage="sqlite", data_dir=tmp_path),
        identity_provider=TestHeaderIdentityProvider(),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    owner = {
        "X-Test-Principal": "o-1",
        "X-Test-Tenant": "tenant-a",
        "X-Test-Roles": "template_owner",
    }
    approver = {**owner, "X-Test-Principal": "s-1", "X-Test-Roles": "security_approver"}
    with TestClient(app) as client:
        base = "/api/v1/definitions"
        palette = client.get(f"{base}/palette", headers=owner)
        assert palette.status_code == 200 and palette.json()["count"] == 8
        record = client.post(base, headers=owner, json=register_body())
        assert record.status_code == 201, record.text
        rid = record.json()["id"]
        assert client.post(f"{base}/{rid}/submit", headers=owner).status_code == 200
        assert client.post(f"{base}/{rid}/approve", headers=owner).status_code == 403
        done = client.post(f"{base}/{rid}/approve", headers=approver)
        assert done.status_code == 200 and done.json()["status"] == "approved"
    assert (tmp_path / "definitions.db").exists()
    assert any((tmp_path / "definition-blobs").rglob("*"))
