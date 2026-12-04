"""The integration health routes (T50 acceptance 1-7 through the API)."""

from __future__ import annotations

import json
import logging
from typing import Any

from ..core.test_list_conventions import check_contract
from .conftest import MARKER, REF, VAR, Cast


def put(cast: Cast, path: str, who: Any, body: Any) -> Any:
    return cast.app.call("PUT", path, who, json=body)


def test_simulated_integration_moves_down_and_back_over_the_api(cast: Cast) -> None:
    cid = cast.connection(latency_ms=12)
    cast.tick()
    view = cast.app.get(f"/integrations/{cid}", cast.admin).json()
    assert view["status"] == "healthy" and view["reason"] == "ok" and view["latency_ms"] == 12
    assert view["kind"] == "connection" and view["can_manage"] is True
    cast.set_mode(cid, "down")
    cast.tick()  # one failed probe does not flip the status
    one = cast.app.get(f"/integrations/{cid}", cast.admin).json()
    assert one["status"] == "healthy" and one["observed_status"] == "down"
    cast.tick(2)
    down = cast.app.get(f"/integrations/{cid}", cast.admin).json()
    assert down["status"] == "down" and down["reason"] == "unhealthy"
    cast.set_mode(cid, "healthy")
    cast.tick(2)
    assert cast.app.get(f"/integrations/{cid}", cast.admin).json()["status"] == "healthy"
    history = cast.app.get(f"/integrations/{cid}/history", cast.admin).json()
    assert history["count"] == 6 and history["items"][0]["seq"] == 6
    statuses = [i["status"] for i in reversed(history["items"])]
    assert statuses == ["healthy", "healthy", "degraded", "down", "down", "healthy"]
    limited = cast.app.get(f"/integrations/{cid}/history", cast.admin, params={"limit": 2}).json()
    assert limited["count"] == 2


def test_list_follows_the_shared_contract_and_filters(cast: Cast) -> None:
    cast.connection("b-one")
    cast.connection("a-two", latency_ms=5)
    cast.tick()
    body = check_contract(cast.app, cast.admin, "/integrations")  # type: ignore[arg-type]
    assert body["total"] == 2
    assert [i["name"] for i in body["items"]] == ["a-two", "b-one"]
    healthy = cast.app.get("/integrations", cast.admin, params={"status": "healthy"}).json()
    assert healthy["total"] == 2
    none = cast.app.get("/integrations", cast.admin, params={"status": "down"}).json()
    assert none["total"] == 0
    assert cast.app.get("/integrations", cast.admin, params={"bogus": "1"}).status_code == 422


def test_platform_parts_are_listed_for_platform_administrators_only(cast: Cast) -> None:
    cast.tick()
    mine = cast.app.get("/integrations", cast.root).json()
    parts = {i["id"]: i for i in mine["items"] if i["kind"] == "platform"}
    assert set(parts) == {
        "plt_blob_store",
        "plt_database",
        "plt_secret_store",
        "plt_workflow_engine",
    }
    assert all(p["status"] == "healthy" for p in parts.values())
    for who in (cast.admin, cast.user, cast.admin_b):
        listed = cast.app.get("/integrations", who).json()
        assert all(i["kind"] == "connection" for i in listed["items"])
        assert cast.app.get("/integrations/plt_database", who).status_code == 404
    assert cast.app.get("/integrations/plt_database", cast.root).status_code == 200


def test_tenant_scope_and_rights_give_identical_404_and_403(cast: Cast) -> None:
    cid = cast.connection()
    cast.tick()
    missing = cast.app.get("/integrations/con_nonexistent", cast.admin)
    foreign = cast.app.get(f"/integrations/{cid}", cast.admin_b)
    assert missing.status_code == foreign.status_code == 404
    assert missing.json()["code"] == foreign.json()["code"] == "integration_not_found"
    assert missing.json()["detail"] == foreign.json()["detail"]
    for method, path, body in (
        ("GET", f"/integrations/{cid}/history", None),
        ("POST", f"/integrations/{cid}/check", None),
        ("PUT", f"/integrations/{cid}/maintenance", {"enabled": True}),
    ):
        response = cast.app.call(method, path, cast.admin_b, json=body)
        assert response.status_code == 404, (path, response.text)
    assert cast.app.get("/integrations", cast.admin_b).json()["total"] == 0
    # a caller without any integration right lists nothing and is refused on a read
    assert cast.app.get("/integrations", cast.viewer).json()["items"] == []
    assert cast.app.get(f"/integrations/{cid}", cast.viewer).status_code == 403
    # a trainer reads but cannot check or set maintenance
    assert cast.app.get(f"/integrations/{cid}", cast.user).json()["can_manage"] is False
    assert cast.app.post(f"/integrations/{cid}/check", cast.user).status_code == 403
    assert (
        put(cast, f"/integrations/{cid}/maintenance", cast.user, {"enabled": True}).status_code
        == 403
    )


def test_check_now_and_maintenance_are_audited_and_visible(cast: Cast) -> None:
    cid = cast.connection()
    checked = cast.app.post(f"/integrations/{cid}/check", cast.admin)
    assert checked.status_code == 200 and checked.json()["status"] == "healthy"
    on = put(cast, f"/integrations/{cid}/maintenance", cast.admin, {"enabled": True, "reason": "x"})
    assert on.status_code == 200
    body = on.json()
    assert body["availability"] == "maintenance" and body["maintenance"]["enabled"] is True
    assert body["maintenance"]["by"] == cast.admin.id
    seen_by_trainer = cast.app.get(f"/integrations/{cid}", cast.user).json()
    assert seen_by_trainer["availability"] == "maintenance"
    assert seen_by_trainer["maintenance"]["by"] is None  # who is only for managers
    maint = cast.app.get("/integrations", cast.admin, params={"maintenance": "true"}).json()
    assert maint["total"] == 1
    off = put(cast, f"/integrations/{cid}/maintenance", cast.admin, {"enabled": False})
    assert off.json()["availability"] == "healthy"
    items = cast.app.get("/audit", cast.root, params={"limit": 500}).json()["items"]
    events = [i["event"] for i in items]
    actions = [(e["action"], e["actor"]) for e in events if e["action"].startswith("integration.")]
    assert actions.count(("integration.maintenance", cast.admin.id)) == 2
    assert ("integration.check", cast.admin.id) in actions
    bad = put(cast, f"/integrations/{cid}/maintenance", cast.admin, {"enabled": "maybe"})
    assert bad.status_code == 422


def test_the_launch_gate_follows_the_api_state(cast: Cast) -> None:
    from cyberrange.integrations import IntegrationUnavailableError

    cid = cast.connection()
    gate = cast.app.services.integration_health
    assert gate.require_launch("acme", cid).decision.value == "allow"
    put(cast, f"/integrations/{cid}/maintenance", cast.admin, {"enabled": True})
    try:
        gate.require_launch("acme", cid)
    except IntegrationUnavailableError as exc:
        assert exc.details["status"] == "maintenance"
    else:  # pragma: no cover
        raise AssertionError("maintenance must refuse a launch")


def test_the_marker_secret_appears_in_no_response_audit_event_or_log(
    cast: Cast, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []

    def keep(response: Any) -> Any:
        seen.append(response.text + json.dumps(dict(response.headers)))
        return response

    created = cast.app.post(
        "/connections",
        cast.admin,
        {
            "name": "Lab vCenter",
            "connection_type": "vcenter",
            "endpoint": "vc1.lab.example:443",
            "settings": {"username": "svc-cyberrange"},
            "credential_ref": REF,
        },
    )
    cid = str(created.json()["id"])
    sim = cast.connection("sim", simulate="auth_failure")
    cast.tick(4)
    for who in (cast.admin, cast.user, cast.viewer, cast.admin_b, cast.root):
        keep(cast.app.get("/integrations", who))
        for target in (cid, sim):
            keep(cast.app.get(f"/integrations/{target}", who))
            keep(cast.app.get(f"/integrations/{target}/history", who))
    keep(cast.app.post(f"/integrations/{cid}/check", cast.admin))
    keep(put(cast, f"/integrations/{cid}/maintenance", cast.admin, {"enabled": True}))
    keep(cast.app.get("/audit", cast.root, params={"limit": 500}))
    state = (cast.app.services.integration_health.store.list_states(),)
    blob = "\n".join([*seen, repr(state), *(r.getMessage() for r in caplog.records)])
    assert MARKER not in blob and VAR not in blob and "vc1.lab.example" not in blob
    assert "secret://" not in "\n".join(seen[:-1])  # views never show a reference either


def test_no_integration_state_is_returned_for_a_deleted_connection(cast: Cast) -> None:
    cid = cast.connection()
    cast.tick()
    assert cast.app.delete(f"/connections/{cid}", cast.admin).status_code == 204
    assert cast.app.get(f"/integrations/{cid}", cast.admin).status_code == 404
    cast.scheduler.tick()
    assert cast.app.services.integration_health.store.find(cid) is None
