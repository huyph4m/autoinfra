"""T56 criteria 1 and 4 through the API: tenant-scoped, audited, handshake-driven."""

from __future__ import annotations

from datetime import timedelta

from ..core.test_list_conventions import check_contract
from .conftest import Cast


def test_list_follows_the_shared_contract_and_shows_connection_state(cast: Cast) -> None:
    alice, bob = cast.grant("alice"), cast.grant("bob", "res_000002")
    start = cast.app.clock.now()
    cast.app.clock.advance(300)
    cast.gateway.handshake(alice.public_key, since=start)
    body = check_contract(cast.app, cast.trainer, "/vpn/sessions")  # type: ignore[arg-type]
    assert body["total"] == 2 and [i["user"] for i in body["items"]] == ["alice", "bob"]
    a, b = body["items"]
    assert a["instance_id"] == "res_000001" and b["instance_id"] == "res_000002"
    assert a["connected"] is True and a["connected_since"] is not None and a["last_seen"]
    assert b["connected"] is False and b["last_seen"] is None and b["connected_since"] is None
    assert a["id"] == alice.id and bob.id == b["id"]
    # a handshake older than the interval is not connected
    cast.app.clock.advance(timedelta(minutes=10).total_seconds())
    stale = cast.app.get("/vpn/sessions", cast.trainer).json()["items"][0]
    assert stale["connected"] is False and stale["last_seen"] is not None
    only = cast.app.get("/vpn/sessions", cast.trainer, params={"instance_id": "res_000002"}).json()
    assert [i["user"] for i in only["items"]] == ["bob"]
    assert (
        cast.app.get("/vpn/sessions", cast.trainer, params={"connected": "true"}).json()["total"]
        == 0
    )
    assert cast.app.get("/vpn/sessions", cast.trainer, params={"bogus": "1"}).status_code == 422


def test_responses_never_carry_keys_addresses_or_references(cast: Cast) -> None:
    alice = cast.grant("alice")
    cast.gateway.handshake(alice.public_key)
    texts = [
        cast.app.get("/vpn/sessions", cast.admin).text,
        cast.app.get(f"/vpn/sessions/{alice.id}", cast.admin).text,
        cast.revoke(cast.admin, alice.id).text,
    ]
    blob = "\n".join(texts)
    for secret in (alice.public_key, alice.client_address, alice.private_key_ref, "secret://"):
        assert secret not in blob


def test_remote_endpoint_is_shown_to_revokers_only(cast: Cast) -> None:
    alice = cast.grant("alice")
    cast.gateway.handshake(alice.public_key, remote_endpoint="203.0.113.9:4000")
    assert cast.app.get("/vpn/sessions", cast.trainer).json()["items"][0]["remote_endpoint"] is None
    admin_view = cast.app.get(f"/vpn/sessions/{alice.id}", cast.admin).json()
    assert admin_view["remote_endpoint"] == "203.0.113.9:4000"


def test_another_tenant_sees_nothing_and_cannot_tell_the_session_exists(cast: Cast) -> None:
    alice = cast.grant("alice")
    assert cast.app.get("/vpn/sessions", cast.admin_b).json()["items"] == []
    for method, path in (
        ("GET", f"/vpn/sessions/{alice.id}"),
        ("POST", f"/vpn/sessions/{alice.id}/revoke"),
    ):
        foreign = cast.app.call(method, path, cast.admin_b, json={"reason": "x"})
        missing = cast.app.call(
            method, path.replace(alice.id, "grt_999999"), cast.admin_b, json={"reason": "x"}
        )
        assert foreign.status_code == missing.status_code == 404
        assert foreign.json()["code"] == missing.json()["code"] == "vpn_session_not_found"
        assert foreign.json()["detail"] == missing.json()["detail"]
    assert len(cast.gateway.snapshot()) == 1  # the foreign attempt touched nothing
    audited = cast.app.services.audit.query(tenant=cast.admin.tenant, action="vpn.session.revoke")
    assert not audited


def test_rights_are_checked_without_leaking(cast: Cast) -> None:
    alice = cast.grant("alice")
    assert cast.app.get("/vpn/sessions", cast.viewer).json()["items"] == []
    assert cast.app.get(f"/vpn/sessions/{alice.id}", cast.viewer).status_code == 403
    for who in (cast.viewer, cast.trainer):
        denied = cast.revoke(who, alice.id)
        assert denied.status_code == 403 and denied.json()["code"] == "policy_denied"
    assert len(cast.gateway.snapshot()) == 1
    assert cast.app.get("/vpn/sessions", cast.trainer).status_code == 200
    denials = cast.app.services.audit.query(tenant=cast.admin.tenant, action="vpn.session.denied")
    assert denials and denials[-1].event.outcome.value == "denied"


def test_revoking_one_session_is_audited_and_leaves_the_others(cast: Cast) -> None:
    alice, bob = cast.grant("alice"), cast.grant("bob")
    cast.gateway.handshake(alice.public_key)
    response = cast.revoke(cast.admin, alice.id)
    assert response.status_code == 200, response.text
    assert response.json()["connected"] is False
    assert [p.public_key for p in cast.gateway.snapshot()] == [bob.public_key]
    listed = cast.app.get("/vpn/sessions", cast.admin).json()
    assert [i["user"] for i in listed["items"]] == ["bob"]
    events = cast.app.services.audit.query(tenant=cast.admin.tenant, action="vpn.session.revoke")
    event = events[-1].event
    assert event.actor == cast.admin.id and event.outcome.value == "success"
    assert event.correlation_id == alice.correlation_id
    assert event.details["identity"] == "alice" and event.details["reason"] == "left the course"
    assert cast.revoke(cast.admin, alice.id).status_code == 404  # already gone


def test_revoke_validates_the_reason_and_survives_a_gateway_outage(cast: Cast) -> None:
    alice = cast.grant("alice")
    assert cast.app.post(f"/vpn/sessions/{alice.id}/revoke", cast.admin, {}).status_code == 422
    assert cast.revoke(cast.admin, alice.id, reason="bad$(reboot)").status_code == 422
    cast.gateway.fail_next("remove_peer")
    failed = cast.revoke(cast.admin, alice.id)
    assert failed.status_code == 502 and failed.json()["code"] == "vpn_session_revocation_failed"
    assert len(cast.gateway.snapshot()) == 1
    assert cast.app.get(f"/vpn/sessions/{alice.id}", cast.admin).status_code == 200
    assert cast.revoke(cast.admin, alice.id).status_code == 200
