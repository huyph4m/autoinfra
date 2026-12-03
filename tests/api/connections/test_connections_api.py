"""The connection routes (T46 acceptance 1-8 through the API)."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from ..core.test_list_conventions import check_contract
from .conftest import (
    MARKER,
    MARKER_V2,
    REF,
    VAR_V2,
    VCENTER,
    Cast,
)

SIMULATED = {"name": "sim", "connection_type": "simulated"}


def sim(**overrides: Any) -> dict[str, Any]:
    return {**SIMULATED, **overrides}


# --------------------------------------------------------------- 2. validation (API)


def test_create_returns_201_with_location_and_a_view_without_a_secret(cast: Cast) -> None:
    response = cast.create()
    assert response.status_code == 201, response.text
    body = response.json()
    assert response.headers["location"] == f"/api/v1/connections/{body['id']}"
    assert body["credential_ref"] == REF and body["secret_version"] == 1
    assert body["endpoint"] == "vc1.lab.example:443" and body["tls_verify"] is True
    assert body["status"] == "enabled" and body["owner"] == cast.admin.id
    assert body["can_manage"] is True and MARKER not in response.text


@pytest.mark.parametrize(
    "mutation,code,problem",
    [
        ({"connection_type": "mainframe"}, "unknown_connection_type", None),
        ({"settings": {}}, "connection_settings_invalid", ("username", "missing_setting")),
        (
            {"settings": {"username": "svc", "password": "hunter2-MARKER-9f3a"}},
            "connection_settings_invalid",
            ("password", "secret_in_setting"),
        ),
        (
            {"settings": {"username": "svc", "datacenter": "token=hunter2-MARKER-9f3a"}},
            "connection_settings_invalid",
            ("datacenter", "secret_in_setting"),
        ),
        (
            {"endpoint": "https://vc1.lab.example"},
            "connection_settings_invalid",
            ("endpoint", None),
        ),
        ({"credential_ref": None}, "credential_required", None),
        ({"credential_ref": "hunter2-MARKER-9f3a"}, None, None),
    ],
)
def test_creation_is_validated_and_never_echoes_input(
    cast: Cast, mutation: dict[str, Any], code: str | None, problem: tuple[str, str | None] | None
) -> None:
    response = cast.create({**VCENTER, **mutation})
    assert response.status_code in (422,), response.text
    if code is not None:
        assert response.json()["code"] == code
    if problem is not None:
        found = response.json()["details"]["problems"]
        assert any(
            p["path"] == problem[0] and (problem[1] is None or p["code"] == problem[1])
            for p in found
        )
    assert "hunter2" not in response.text


def test_unknown_fields_are_refused_so_a_secret_has_no_field_to_hide_in(cast: Cast) -> None:
    for field in ("password", "credential", "secret", "token"):
        response = cast.create({**VCENTER, field: MARKER})
        assert response.status_code == 422 and MARKER not in response.text


def test_the_type_catalog_lists_settings_and_no_secret_field(cast: Cast) -> None:
    response = cast.app.get("/connection-types", cast.user)
    assert response.status_code == 200
    types = {t["connection_type"]: t for t in response.json()["types"]}
    assert set(types) == {"simulated", "vcenter", "container_host", "vpn_gateway", "git_source"}
    assert types["vcenter"]["requires_credential"] is True
    assert any(s["is_endpoint"] for s in types["vcenter"]["settings"])
    assert cast.app.get("/connection-types", cast.viewer).status_code == 403


def test_an_idempotent_create_returns_the_same_connection(cast: Cast) -> None:
    headers = {"Idempotency-Key": "create-1"}
    first = cast.app.post("/connections", cast.admin, sim(), headers=headers)
    again = cast.app.post("/connections", cast.admin, sim(), headers=headers)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert again.headers["idempotent-replayed"] == "true"
    assert cast.app.get("/connections", cast.admin).json()["total"] == 1


def test_a_duplicate_name_is_a_conflict(cast: Cast) -> None:
    cast.make(sim())
    clash = cast.create(sim(name="SIM"))
    assert clash.status_code == 409 and clash.json()["code"] == "connection_name_taken"


def test_patch_changes_fields_and_detects_a_stale_revision(cast: Cast) -> None:
    cid = cast.make()
    patched = cast.app.patch(
        f"/connections/{cid}", cast.admin, {"description": "lab", "revision": 1}
    )
    assert patched.status_code == 200 and patched.json()["revision"] == 2
    stale = cast.app.patch(f"/connections/{cid}", cast.admin, {"description": "x", "revision": 1})
    assert stale.status_code == 409
    assert stale.json()["details"]["current_revision"] == 2
    bad = cast.app.patch(
        f"/connections/{cid}", cast.admin, {"settings": {"username": "s", "api_token": "x"}}
    )
    assert bad.status_code == 422


# ----------------------------------------------------- 3. test-connection outcomes (API)


@pytest.mark.parametrize(
    "simulate,status,reason",
    [
        ("healthy", "healthy", "ok"),
        ("degraded", "degraded", "degraded"),
        ("down", "down", "unhealthy"),
        ("unreachable", "down", "unreachable"),
        ("timeout", "down", "timeout"),
        ("tls_failure", "down", "tls_verification_failed"),
        ("auth_failure", "down", "auth_failed"),
    ],
)
def test_test_connection_answers_status_latency_and_a_stable_reason(
    cast: Cast, simulate: str, status: str, reason: str
) -> None:
    cid = cast.make(sim(settings={"simulate": simulate}))
    response = cast.app.post(f"/connections/{cid}/test", cast.admin)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["reason"]) == (status, reason)
    assert isinstance(body["latency_ms"], int) and body["latency_ms"] >= 0
    shown = cast.app.get(f"/connections/{cid}", cast.admin).json()
    assert shown["last_probe"]["reason"] == reason


def test_a_tls_failure_with_verification_off_is_still_not_healthy(cast: Cast) -> None:
    cid = cast.make(sim(settings={"simulate": "tls_failure"}, tls_verify=False))
    body = cast.app.post(f"/connections/{cid}/test", cast.admin).json()
    assert body["status"] == "degraded" and body["reason"] == "tls_verification_disabled"


def test_a_request_deadline_bounds_the_probe(cast: Cast) -> None:
    cid = cast.make(sim(settings={"latency_ms": 20000}))
    body = cast.app.post(f"/connections/{cid}/test", cast.admin, {"timeout_seconds": 1}).json()
    assert (body["status"], body["reason"]) == ("down", "timeout")
    refused = cast.app.post(f"/connections/{cid}/test", cast.admin, {"timeout_seconds": 600})
    assert refused.status_code == 422


def test_a_real_type_is_not_probed_without_an_adapter(cast: Cast) -> None:
    cid = cast.make()
    body = cast.app.post(f"/connections/{cid}/test", cast.admin).json()
    assert (body["status"], body["reason"]) == ("down", "not_configured")


# ------------------------------------------------------------- 4. delete and disable


class _Usage:
    pass


def _register_usage(cast: Cast, *items: Any) -> None:
    from cyberrange.api.routers.connections import get_connection_service  # noqa: F401
    from cyberrange.connections import CompositeUsageIndex

    service = cast.app.client.app.state.connection_service
    assert isinstance(service.usage, CompositeUsageIndex)
    service.usage.register(lambda _cid: items)


def test_delete_is_refused_while_referenced_and_lists_the_users(cast: Cast) -> None:
    from cyberrange.connections import ConnectionUsage

    cid = cast.make()
    _register_usage(
        cast,
        ConnectionUsage("scenario", "scn_000001", "Branch office", "acme"),
        ConnectionUsage("instance", "ins_000004", "Branch run", "acme"),
    )
    refused = cast.app.delete(f"/connections/{cid}", cast.admin)
    assert refused.status_code == 409 and refused.json()["code"] == "connection_in_use"
    used = refused.json()["details"]["used_by"]
    assert {(u["kind"], u["id"], u["name"]) for u in used} == {
        ("scenario", "scn_000001", "Branch office"),
        ("instance", "ins_000004", "Branch run"),
    }
    usage = cast.app.get(f"/connections/{cid}/usage", cast.admin).json()
    assert usage["count"] == 2
    assert cast.app.get(f"/connections/{cid}", cast.admin).status_code == 200


def test_an_unreferenced_connection_is_deleted(cast: Cast) -> None:
    cid = cast.make()
    assert cast.app.delete(f"/connections/{cid}", cast.admin).status_code == 204
    assert cast.app.get(f"/connections/{cid}", cast.admin).status_code == 404
    assert cast.app.delete(f"/connections/{cid}", cast.admin).status_code == 404


def test_a_disabled_connection_fails_launch_selection_closed_with_a_reason(cast: Cast) -> None:
    cid = cast.make()
    assert cast.app.post(f"/connections/{cid}/select", cast.user).status_code == 200
    disabled = cast.app.post(f"/connections/{cid}/disable", cast.admin)
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"
    refused = cast.app.post(f"/connections/{cid}/select", cast.user)
    assert refused.status_code == 409 and refused.json()["code"] == "connection_disabled"
    assert "disabled" in refused.json()["detail"]
    probe = cast.app.post(f"/connections/{cid}/test", cast.admin).json()
    assert probe["reason"] == "disabled"
    assert cast.app.post(f"/connections/{cid}/enable", cast.admin).json()["status"] == "enabled"
    assert cast.app.post(f"/connections/{cid}/select", cast.user).status_code == 200
    # existing operations can still resolve it for teardown (service level)
    service = cast.app.client.app.state.connection_service
    ref = service.get(_principal(cast, cast.user), cid)[0].reference()
    cast.app.post(f"/connections/{cid}/disable", cast.admin)
    assert (
        service.target_for(ref, tenant="acme", new_launch=False).endpoint == "vc1.lab.example:443"
    )


def _principal(cast: Cast, person: Any) -> Any:
    from cyberrange.domain import Principal

    roles = {"trainer": "trainer", "tadmin": "tenant_admin"}[person.login]
    return Principal(id=person.login, tenant=person.tenant, roles=(roles,))


# ------------------------------------------------------------ 5. use versus manage


def test_a_use_only_user_selects_a_connection_and_reads_only_name_and_type(cast: Cast) -> None:
    cid = cast.make()
    shown = cast.app.get(f"/connections/{cid}", cast.user)
    assert shown.status_code == 200
    body = shown.json()
    assert (
        body["id"] == cid and body["name"] == "Lab vCenter" and body["connection_type"] == "vcenter"
    )
    assert {k for k, v in body.items() if v not in (None, False)} == {
        "id",
        "name",
        "connection_type",
    }
    listed = cast.app.get("/connections", cast.user).json()
    assert [{k: v for k, v in i.items() if v not in (None, False)} for i in listed["items"]] == [
        {"id": cid, "name": "Lab vCenter", "connection_type": "vcenter"}
    ]
    selected = cast.app.post(f"/connections/{cid}/select", cast.user)
    assert selected.status_code == 200
    assert selected.json() == {
        "connection_id": cid,
        "connection_type": "vcenter",
        "secret_version": 1,
        "name": "Lab vCenter",
    }
    for method, path, body in (
        ("PATCH", "", {"description": "x"}),
        ("DELETE", "", None),
        ("POST", "/test", None),
        ("POST", "/rotate", None),
        ("POST", "/disable", None),
        ("POST", "/enable", None),
        ("GET", "/usage", None),
    ):
        refused = cast.app.call(method, f"/connections/{cid}{path}", cast.user, json=body)
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["code"] == "policy_denied"
    assert cast.app.post("/connections", cast.user, sim()).status_code == 403


def test_a_user_with_neither_right_sees_and_does_nothing(cast: Cast) -> None:
    cid = cast.make()
    assert cast.app.get("/connections", cast.viewer).json()["total"] == 0
    assert cast.app.get(f"/connections/{cid}", cast.viewer).status_code == 403
    assert cast.app.post(f"/connections/{cid}/select", cast.viewer).status_code == 403


# ---------------------------------------------------------------- 6/7. secrets and rotation


def test_rotation_requires_the_new_version_and_moves_new_launches_to_it(cast: Cast) -> None:
    cid = cast.make()
    first = cast.app.post(f"/connections/{cid}/select", cast.user).json()
    assert first["secret_version"] == 1
    cast.env.pop(VAR_V2)  # the operator has not provisioned version 2 yet
    refused = cast.app.post(f"/connections/{cid}/rotate", cast.admin)
    assert refused.status_code == 422 and refused.json()["code"] == "secret_unresolved"
    assert refused.json()["details"]["ref"] == REF
    assert VAR_V2 in refused.json()["details"]["tried"]
    assert MARKER not in refused.text and MARKER_V2 not in refused.text
    assert cast.app.get(f"/connections/{cid}", cast.admin).json()["secret_version"] == 1
    cast.env[VAR_V2] = MARKER_V2
    rotated = cast.app.post(f"/connections/{cid}/rotate", cast.admin)
    assert rotated.status_code == 200 and rotated.json()["secret_version"] == 2
    second = cast.app.post(f"/connections/{cid}/select", cast.user).json()
    assert second["secret_version"] == 2
    # the operation that started with version 1 still resolves version 1
    service = cast.app.client.app.state.connection_service
    from cyberrange.adapters import ConnectionRef

    running = service.target_for(
        ConnectionRef(connection_id=cid, connection_type="vcenter", secret_version=1),
        tenant="acme",
        new_launch=False,
    )
    current = service.target_for(
        ConnectionRef(connection_id=cid, connection_type="vcenter", secret_version=2),
        tenant="acme",
        new_launch=True,
    )
    assert running.credential() == MARKER and current.credential() == MARKER_V2


def test_rotation_may_move_to_a_new_reference(cast: Cast) -> None:
    cid = cast.make()
    cast.env["CR_SECRET_TENANTS_ACME_VCENTER_NEXT_V2_PASSWORD"] = "other-MARKER"
    moved = cast.app.post(
        f"/connections/{cid}/rotate",
        cast.admin,
        {"credential_ref": "secret://tenants/acme/vcenter-next"},
    )
    assert moved.status_code == 200
    assert moved.json()["credential_ref"] == "secret://tenants/acme/vcenter-next"
    bad = cast.app.post(f"/connections/{cid}/rotate", cast.admin, {"credential_ref": "plain"})
    assert bad.status_code == 422


# ----------------------------------------------------------------------- 8. tenancy


def test_connections_are_tenant_scoped_on_every_read_path(cast: Cast) -> None:
    cid = cast.make()
    for person in (cast.admin_b, cast.user_b):
        assert cast.app.get("/connections", person).json()["total"] == 0
        assert cast.app.get("/connections", person, params={"q": "vcenter"}).json()["total"] == 0
    missing = cast.app.get("/connections/con_999999", cast.admin_b)
    for method, path in (
        ("GET", ""),
        ("PATCH", ""),
        ("DELETE", ""),
        ("POST", "/test"),
        ("POST", "/rotate"),
        ("POST", "/disable"),
        ("POST", "/select"),
        ("GET", "/usage"),
    ):
        foreign = cast.app.call(
            method,
            f"/connections/{cid}{path}",
            cast.admin_b,
            json={} if method in ("PATCH",) else None,
        )
        assert foreign.status_code == 404, (method, path, foreign.text)
        expected = missing.json()
        got = foreign.json()
        assert got["code"] == expected["code"] and got["details"] == expected["details"]
        assert got["detail"] == expected["detail"]
    assert cast.app.get(f"/connections/{cid}", cast.admin).status_code == 200


def test_a_platform_connection_is_usable_by_a_tenant_only_when_shared(cast: Cast) -> None:
    refused = cast.create(sim(name="plat", scope="platform"), cast.admin)
    assert refused.status_code == 403
    created = cast.app.post(
        "/connections",
        cast.root,
        sim(name="plat", scope="platform", shared_with=["acme"]),
    )
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    # acme (shared): trainer may select and read name/type; the tenant admin cannot manage
    assert cast.app.post(f"/connections/{cid}/select", cast.user).status_code == 200
    seen = cast.app.get(f"/connections/{cid}", cast.admin).json()
    assert seen["scope"] is None and seen["can_manage"] is False
    assert (
        cast.app.patch(f"/connections/{cid}", cast.admin, {"description": "x"}).status_code == 403
    )
    assert cast.app.delete(f"/connections/{cid}", cast.admin).status_code == 403
    # globex (not shared): a plain 404, and an empty list
    assert cast.app.post(f"/connections/{cid}/select", cast.user_b).status_code == 404
    assert cast.app.get("/connections", cast.user_b).json()["total"] == 0
    # share with globex instead
    moved = cast.app.patch(f"/connections/{cid}", cast.root, {"shared_with": ["globex"]})
    assert moved.status_code == 200 and moved.json()["shared_with"] == ["globex"]
    assert cast.app.post(f"/connections/{cid}/select", cast.user_b).status_code == 200
    assert cast.app.post(f"/connections/{cid}/select", cast.user).status_code == 404


# -------------------------------------------------------------------- list convention


def test_the_list_follows_the_shared_convention(cast: Cast) -> None:
    for n in range(3):
        cast.make(sim(name=f"conn-{n}"))
    cast.make()
    body = check_contract(cast.app, cast.admin, "/connections")  # type: ignore[arg-type]
    assert body["total"] == 4


def test_filters_search_and_sort(cast: Cast) -> None:
    cast.make(sim(name="alpha"))
    cast.make(sim(name="Beta", settings={"simulate": "down"}))
    cid = cast.make()
    cast.app.post(f"/connections/{cid}/disable", cast.admin)
    names = lambda params: [  # noqa: E731
        i["name"] for i in cast.app.get("/connections", cast.admin, params=params).json()["items"]
    ]
    assert names({}) == ["alpha", "Beta", "Lab vCenter"]
    assert names({"sort": "-name"}) == ["Lab vCenter", "Beta", "alpha"]
    assert names({"connection_type": "vcenter"}) == ["Lab vCenter"]
    assert names({"status": "disabled"}) == ["Lab vCenter"]
    assert names({"q": "BET"}) == ["Beta"]
    assert names({"scope": "platform"}) == []
    assert cast.app.get("/connections", cast.admin, params={"status": "nope"}).status_code == 422


# -------------------------------------------------------------- 1. nothing leaks, anywhere


def test_the_marker_secret_appears_in_no_response_audit_event_or_log(
    cast: Cast, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []

    def keep(response: Any) -> Any:
        seen.append(response.text + json.dumps(dict(response.headers)))
        return response

    cid = str(keep(cast.create()).json()["id"])
    sim_id = str(keep(cast.create(sim())).json()["id"])
    for who in (cast.admin, cast.user, cast.viewer, cast.admin_b, cast.root):
        keep(cast.app.get("/connections", who))
        keep(cast.app.get(f"/connections/{cid}", who))
    keep(cast.app.get("/connection-types", cast.admin))
    keep(cast.app.patch(f"/connections/{cid}", cast.admin, {"description": "d"}))
    keep(cast.app.post(f"/connections/{cid}/test", cast.admin))
    keep(cast.app.post(f"/connections/{sim_id}/test", cast.admin))
    keep(cast.app.post(f"/connections/{cid}/rotate", cast.admin))
    keep(cast.app.post(f"/connections/{cid}/select", cast.user))
    keep(cast.app.get(f"/connections/{cid}/usage", cast.admin))
    keep(cast.app.post(f"/connections/{cid}/disable", cast.admin))
    cast.env.pop(VAR_V2)
    keep(cast.app.post(f"/connections/{cid}/rotate", cast.admin))  # unresolved: an error
    keep(cast.create({**VCENTER, "settings": {"username": "u", "password": MARKER}}))
    keep(cast.create({**VCENTER, "credential_ref": MARKER, "name": "raw"}))
    keep(cast.app.delete(f"/connections/{cid}", cast.admin))
    keep(cast.app.get("/audit", cast.root, params={"limit": 500}))
    events = [
        item
        for item in cast.app.get("/audit", cast.root, params={"limit": 500}).json()["items"]
        if "connection." in json.dumps(item)
    ]
    assert events, "the connection calls were audited"
    blob = "\n".join([*seen, *(r.getMessage() for r in caplog.records)])
    assert MARKER not in blob and MARKER_V2 not in blob and "hunter2" not in blob


def test_every_state_change_is_audited_with_actor_and_connection(cast: Cast) -> None:
    cid = cast.make()
    cast.app.patch(f"/connections/{cid}", cast.admin, {"description": "x"})
    cast.app.post(f"/connections/{cid}/test", cast.admin)
    cast.app.post(f"/connections/{cid}/disable", cast.admin)
    cast.app.post(f"/connections/{cid}/enable", cast.admin)
    cast.app.post(f"/connections/{cid}/rotate", cast.admin)
    cast.app.delete(f"/connections/{cid}", cast.admin)
    items = cast.app.get("/audit", cast.root, params={"limit": 500}).json()["items"]
    mine = [i["event"] for i in items if i["event"]["subject_id"] == cid]
    assert [e["action"] for e in mine] == [
        "connection.create",
        "connection.update",
        "connection.test",
        "connection.disable",
        "connection.enable",
        "connection.rotate",
        "connection.delete",
    ]
    assert {e["actor"] for e in mine} == {cast.admin.id}
