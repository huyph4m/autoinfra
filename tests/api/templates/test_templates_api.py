"""Template routes over HTTP (T51): gallery, preview, create-a-scenario-from-a-template."""

from __future__ import annotations

from typing import Any

from ..core.harness import Person, SessionApp
from ..core.test_list_conventions import check_contract

MARKER = "marker-secret-value-5519"
STARTERS = {"single-vm-sandbox", "web-app-waf-proxy", "segmented-network"}


def make(sapp: SessionApp, who: Person, template: str, **body: Any) -> Any:
    return sapp.post(f"/templates/{template}/scenarios", who, body)


# --------------------------------------------------------------------- criterion 6


def test_create_from_template_yields_an_owned_draft_with_origin(
    sapp: SessionApp, alice: Person
) -> None:
    response = make(sapp, alice, "segmented-network", variables={"workstation_count": 4})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "draft" and body["owner"] == alice.id
    assert body["tenant"] == alice.tenant
    assert body["origin"]["kind"] == "template" and body["origin"]["id"] == "segmented-network"
    assert body["origin"]["topology_hash"] == body["topology_hash"]
    assert body["template_id"] == "segmented-network" and body["template_version"] == 1
    assert body["topology"]["variables"]["template"] == "segmented-network"
    assert body["topology"]["variables"]["template_version"] == 1
    assert body["right"] == "edit"
    assert response.headers["location"].endswith(f"/scenarios/{body['id']}")
    workstations = [n for n in body["topology"]["nodes"] if n["definition"]["id"] == "workstation"]
    assert len(workstations) == 4
    assert body["validation"] is not None and body["validation"]["error_count"] == 0
    fetched = sapp.get(f"/scenarios/{body['id']}", alice).json()
    assert fetched["origin"] == body["origin"] and fetched["status"] == "draft"
    assert body["id"] in [i["id"] for i in sapp.get("/scenarios", alice).json()["items"]]


def test_every_starter_creates_a_clean_scenario(sapp: SessionApp, alice: Person) -> None:
    for template in sorted(STARTERS):
        response = make(sapp, alice, template, title=f"Demo {template}", tags=["demo"])
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["title"] == f"Demo {template}" and body["tags"] == ["demo"]
        assert body["validation"]["ok"] and body["validation"]["error_count"] == 0
        diagnostics = sapp.get(f"/scenarios/{body['id']}/diagnostics", alice).json()
        assert diagnostics["ok"] and diagnostics["diagnostics"] == []


def test_the_created_scenario_is_the_previewed_topology(sapp: SessionApp, alice: Person) -> None:
    variables = {"workstation_count": 5, "firewall_default_action": "allow"}
    preview = sapp.post("/templates/segmented-network/preview", alice, {"variables": variables})
    assert preview.status_code == 200, preview.text
    shown = preview.json()
    assert shown["validation"]["error_count"] == 0 and shown["node_count"] == len(
        shown["topology"]["nodes"]
    )
    made = make(sapp, alice, "segmented-network", variables=variables).json()
    assert made["topology_hash"] == shown["topology_hash"]
    again = sapp.post("/templates/segmented-network/preview", alice, {"variables": variables})
    assert again.json()["topology_hash"] == shown["topology_hash"]  # deterministic
    # previewing stores nothing
    assert sapp.get("/scenarios", alice).json()["total"] == 1


def test_create_is_idempotent_by_key(sapp: SessionApp, alice: Person) -> None:
    headers = {"Idempotency-Key": "tpl-1"}
    first = sapp.post("/templates/single-vm-sandbox/scenarios", alice, {}, headers=headers)
    second = sapp.post("/templates/single-vm-sandbox/scenarios", alice, {}, headers=headers)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert sapp.get("/scenarios", alice).json()["total"] == 1


def test_the_scenario_can_be_changed_and_shared_like_any_other(
    sapp: SessionApp, alice: Person, bob: Person
) -> None:
    sid = make(sapp, alice, "single-vm-sandbox").json()["id"]
    assert sapp.get(f"/scenarios/{sid}", bob).status_code == 200  # tenant audience by default
    renamed = sapp.patch(f"/scenarios/{sid}", alice, {"title": "Mine now"})
    assert renamed.status_code == 200 and renamed.json()["origin"]["id"] == "single-vm-sandbox"
    assert sapp.post(f"/scenarios/{sid}/duplicate", bob, {}).status_code == 403  # view only
    shared = sapp.call("PUT", f"/scenarios/{sid}/sharing", alice, json={"right": "use"})
    assert shared.status_code == 200, shared.text
    copy = sapp.post(f"/scenarios/{sid}/duplicate", bob, {})
    assert copy.status_code == 201 and copy.json()["owner"] == bob.id


# --------------------------------------------------------------------- criterion 2


def test_bad_variables_are_refused_without_echoing_them(sapp: SessionApp, alice: Person) -> None:
    cases = [
        ({"workstation_count": 0}, "variable_out_of_range"),
        ({"workstation_count": 51}, "variable_out_of_range"),
        ({"workstation_count": "four"}, "variable_type"),
        ({"firewall_default_action": MARKER}, "variable_not_allowed"),
        ({MARKER: 1}, "variable_unknown"),
    ]
    for variables, code in cases:
        for path in ("scenarios", "preview"):
            body = {"variables": variables}
            response = sapp.post(f"/templates/segmented-network/{path}", alice, body)
            assert response.status_code == 422, (path, response.text)
            assert response.json()["code"] == code
            assert MARKER not in response.text
    assert sapp.get("/scenarios", alice).json()["total"] == 0  # nothing was stored


def test_unknown_request_fields_are_refused(sapp: SessionApp, alice: Person) -> None:
    response = make(sapp, alice, "single-vm-sandbox", definition={"id": "vm"}, owner="someone")
    assert response.status_code == 422
    response = sapp.post("/templates/single-vm-sandbox/preview", alice, {"topology": {}})
    assert response.status_code == 422


# ------------------------------------------------------------ gallery and reads


def test_gallery_follows_the_list_contract(sapp: SessionApp, alice: Person) -> None:
    body = check_contract(sapp, alice, "/templates")  # type: ignore[arg-type]
    ids = {i["id"] for i in body["items"]}
    assert ids >= STARTERS and {"trainee-sandbox", "inline-dut"} <= ids
    starters = sapp.get("/templates", alice, params={"category": "starter"}).json()
    assert {i["id"] for i in starters["items"]} == STARTERS
    assert all(i["definitions"] for i in starters["items"])
    found = sapp.get("/templates", alice, params={"q": "waf"}).json()
    assert [i["id"] for i in found["items"]] == ["web-app-waf-proxy"]
    ordered = sapp.get("/templates", alice, params={"sort": "-id"}).json()["items"]
    assert [i["id"] for i in ordered] == sorted((i["id"] for i in ordered), reverse=True)
    none = sapp.get("/templates", alice, params={"category": "no-such"}).json()
    assert none["total"] == 0


def test_a_template_is_described_with_its_variable_schema(sapp: SessionApp, alice: Person) -> None:
    body = sapp.get("/templates/segmented-network", alice).json()
    spec = body["variables"]["workstation_count"]
    assert spec["type"] == "integer" and spec["min"] == 1 and spec["max"] == 50
    assert body["definitions"] == ["firewall", "router", "switch", "workstation"]


def test_unknown_template_is_the_same_404_everywhere(sapp: SessionApp, alice: Person) -> None:
    responses = [
        sapp.get("/templates/nope", alice),
        sapp.post("/templates/nope/preview", alice, {}),
        make(sapp, alice, "nope"),
    ]
    assert {r.status_code for r in responses} == {404}
    assert {r.json()["code"] for r in responses} == {"template_not_found"}
    assert len({r.text.replace("nope", "") for r in responses}) <= 3


# ------------------------------------------------------------- rights and tenants


def test_a_viewer_reads_the_gallery_but_cannot_create_or_preview(
    sapp: SessionApp, viewer: Person
) -> None:
    assert sapp.get("/templates", viewer).status_code == 200
    assert sapp.get("/templates/single-vm-sandbox", viewer).status_code == 200
    assert make(sapp, viewer, "single-vm-sandbox").status_code == 403
    assert sapp.post("/templates/single-vm-sandbox/preview", viewer, {}).status_code == 403


def test_anonymous_callers_get_nothing(sapp: SessionApp) -> None:
    assert sapp.get("/templates").status_code == 401
    assert sapp.post("/templates/single-vm-sandbox/scenarios", None, {}).status_code == 401


def test_a_template_creates_only_into_the_callers_tenant(
    sapp: SessionApp, alice: Person, zed: Person
) -> None:
    mine = make(sapp, alice, "single-vm-sandbox").json()
    theirs = make(sapp, zed, "single-vm-sandbox").json()
    assert mine["tenant"] == alice.tenant and theirs["tenant"] == zed.tenant != alice.tenant
    assert theirs["topology"]["tenant"] == zed.tenant
    assert sapp.get(f"/scenarios/{theirs['id']}", alice).status_code == 404
    assert sapp.get(f"/scenarios/{mine['id']}", zed).status_code == 404
    assert [i["id"] for i in sapp.get("/scenarios", zed).json()["items"]] == [theirs["id"]]


def test_a_private_template_scenario_is_invisible_to_others(
    sapp: SessionApp, alice: Person, bob: Person
) -> None:
    body = make(
        sapp, alice, "single-vm-sandbox", sharing={"audience": "private", "right": "view"}
    ).json()
    assert body["sharing"]["audience"] == "private"
    missing = sapp.get("/scenarios/scn_999999", bob)
    hidden = sapp.get(f"/scenarios/{body['id']}", bob)
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["code"] == missing.json()["code"]


def test_no_route_echoes_a_planted_variable_name(sapp: SessionApp, alice: Person) -> None:
    planted = {"password-" + MARKER: "x"}
    responses = [
        sapp.post("/scenarios", alice, {"template_id": "inline-dut", "variables": planted}),
        sapp.post("/catalog/templates/inline-dut/instantiate", alice, {"variables": planted}),
        sapp.post("/templates/inline-dut/preview", alice, {"variables": planted}),
        sapp.post("/templates/inline-dut/scenarios", alice, {"variables": planted}),
    ]
    for response in responses:
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "variable_unknown"
        assert MARKER not in response.text and "password-" not in response.text


# ------------------------------------------------------- T51 carry / T63 deprecation


def test_platform_template_deprecation_is_restricted_to_platform_admin_and_audited(
    sapp: SessionApp, root: Person, alice: Person, viewer: Person, carol: Person
) -> None:
    for non_admin in (alice, viewer, carol):
        denied = sapp.post(
            "/templates/single-vm-sandbox/deprecate",
            non_admin,
            {"reason": "should not work"},
        )
        assert denied.status_code == 403, denied.text
        assert denied.json()["code"] == "policy_denied"

    # Secret-like reason is rejected without echoing
    bad_reason = sapp.post(
        "/templates/single-vm-sandbox/deprecate",
        root,
        {"reason": f"password={MARKER}"},
    )
    assert bad_reason.status_code == 422, bad_reason.text
    assert bad_reason.json()["code"] == "secret_value_forbidden"
    assert MARKER not in bad_reason.text

    # Unknown template returns 404
    missing = sapp.post("/templates/nope/deprecate", root, {"reason": "gone"})
    assert missing.status_code == 404
    assert missing.json()["code"] == "template_not_found"

    # Platform admin retires the starter template
    retired = sapp.post(
        "/templates/single-vm-sandbox/deprecate",
        root,
        {"reason": "Superseded by segmented-network"},
    )
    assert retired.status_code == 200, retired.text
    body = retired.json()
    assert body["id"] == "single-vm-sandbox"
    assert body["status"] == "deprecated"
    assert body["deprecated_by"] == root.id
    assert body["deprecation_reason"] == "Superseded by segmented-network"

    # Hidden from default gallery, visible with include_deprecated=true and direct GET
    active_ids = {i["id"] for i in sapp.get("/templates", alice).json()["items"]}
    assert "single-vm-sandbox" not in active_ids
    all_items = sapp.get("/templates", alice, params={"include_deprecated": "true"}).json()["items"]
    assert any(i["id"] == "single-vm-sandbox" and i["status"] == "deprecated" for i in all_items)
    assert sapp.get("/templates/single-vm-sandbox", alice).json()["status"] == "deprecated"

    # Preview, create-from-template, and second deprecate all fail closed with 409
    assert sapp.post("/templates/single-vm-sandbox/preview", alice, {}).status_code == 409
    assert make(sapp, alice, "single-vm-sandbox").status_code == 409
    again = sapp.post("/templates/single-vm-sandbox/deprecate", root, {"reason": "twice"})
    assert again.status_code == 409
    assert again.json()["code"] == "template_deprecated"

    # Audit trail records both the denied attempts and the platform-admin deprecation
    events = [
        item["event"]
        for item in sapp.get("/audit", root, params={"action": "template.deprecate"}).json()[
            "items"
        ]
    ]
    assert any(e["outcome"] == "denied" and e["actor"] == alice.id for e in events)
    assert any(
        e["outcome"] == "success"
        and e["actor"] == root.id
        and e["subject_id"] == "single-vm-sandbox"
        for e in events
    )


def test_platform_starter_definition_deprecation_over_http(
    sapp: SessionApp, root: Person, alice: Person
) -> None:
    defs = sapp.get("/definitions", alice).json()["items"]
    switch = next(d for d in defs if d["definition_id"] == "switch" and d["scope"] == "platform")

    denied = sapp.post(f"/definitions/{switch['id']}/deprecate", alice, {"reason": "nope"})
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "definition_permission_denied"

    retired = sapp.post(
        f"/definitions/{switch['id']}/deprecate",
        root,
        {"reason": "Retired starter switch 1.0.0"},
    )
    assert retired.status_code == 200, retired.text
    assert retired.json()["status"] == "deprecated"
    assert retired.json()["deprecation_reason"] == "Retired starter switch 1.0.0"

    preview = sapp.post("/templates/single-vm-sandbox/preview", alice, {})
    assert preview.status_code == 200, preview.text
    codes = {d["code"] for d in preview.json()["validation"]["diagnostics"]}
    assert "definition_deprecated" in codes
