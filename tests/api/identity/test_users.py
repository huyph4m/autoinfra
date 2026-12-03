"""User administration over the API: invite, update, disable, enable, reset, list, sessions."""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from ..core.harness import (
    OTHER_TENANT,
    ROOT_PASSWORD,
    TENANT,
    USER_PASSWORD,
    Person,
    SessionApp,
)


@pytest.fixture
def admin(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "tadmin", "tenant_admin")


@pytest.fixture
def member(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "member", "viewer")


def test_invite_accept_and_sign_in_end_to_end(sapp: SessionApp, root: Person) -> None:
    created = sapp.post("/users", root, {"login": "Alice", "display_name": "Alice A"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["user"]["login"] == "alice" and body["user"]["status"] == "invited"
    assert body["user"]["tenants"] == [TENANT]
    token = body["invitation"]["token"]
    assert token and body["invitation"]["purpose"] == "invitation"
    assert sapp.sign_in("alice", USER_PASSWORD).status_code == 401  # not yet accepted
    accepted = sapp.post(
        "/auth/accept-invitation", None, {"token": token, "password": USER_PASSWORD}
    )
    assert accepted.status_code == 200 and accepted.json()["status"] == "active"
    again = sapp.post("/auth/accept-invitation", None, {"token": token, "password": USER_PASSWORD})
    assert again.status_code == 401 and again.json()["code"] == "invalid_token"  # single use
    assert sapp.sign_in("alice", USER_PASSWORD).status_code == 200


def test_a_weak_password_is_refused_without_burning_the_token(
    sapp: SessionApp, root: Person
) -> None:
    token = sapp.post("/users", root, {"login": "bob", "display_name": "Bob"}).json()["invitation"][
        "token"
    ]
    weak = sapp.post("/auth/accept-invitation", None, {"token": token, "password": "short"})
    assert weak.status_code == 422, weak.text
    assert (
        sapp.post(
            "/auth/accept-invitation", None, {"token": token, "password": USER_PASSWORD}
        ).status_code
        == 200
    )


def test_administration_needs_an_administrator_role(
    sapp: SessionApp, root: Person, member: Person
) -> None:
    for call in (
        lambda: sapp.get("/users", member),
        lambda: sapp.post("/users", member, {"login": "x1", "display_name": "X"}),
        lambda: sapp.get(f"/users/{root.id}", member),
        lambda: sapp.post(f"/users/{root.id}/disable", member),
    ):
        denied = call()
        assert denied.status_code == 403 and denied.json()["code"] == "user_admin_required"
    denials = [
        r.event
        for r in sapp.services.audit.query(action="identity.user_admin")
        if r.event.actor == member.id
    ]
    assert denials and all(e.outcome.value == "denied" for e in denials)


def test_a_tenant_admin_manages_only_its_own_tenant(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    other = sapp.invite(root, "globexer", "viewer", tenants=[OTHER_TENANT], scope="platform")
    own = sapp.invite(admin, "ours")
    listed = sapp.get("/users", admin).json()
    assert {u["login"] for u in listed["items"]} == {"tadmin", "ours"}  # not globexer, not root
    foreign = sapp.get(f"/users/{other.id}", admin)
    missing = sapp.get("/users/usr_doesnotexist", admin)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "user_not_found"
    assert foreign.json()["detail"] == missing.json()["detail"]
    for action in ("disable", "enable", "reset-credentials"):
        assert sapp.post(f"/users/{other.id}/{action}", admin).status_code == 404
    assert sapp.get(f"/users/{other.id}/sessions", admin).status_code == 404
    assert sapp.patch(f"/users/{other.id}", admin, {"display_name": "x"}).status_code == 404
    assert sapp.get(f"/users/{own.id}", admin).status_code == 200
    invite = sapp.post("/users", admin, {"login": "n1", "display_name": "N", "tenants": ["globex"]})
    assert invite.status_code == 403 and invite.json()["code"] == "tenant_scope_violation"


def test_a_tenant_admin_never_sees_or_touches_a_platform_administrator(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    assert root.id not in {u["id"] for u in sapp.get("/users", admin).json()["items"]}
    assert sapp.get("/users", admin, params={"platform_admin": "true"}).json()["total"] == 0
    hidden = sapp.get(f"/users/{root.id}", admin)
    assert hidden.status_code == 404 and hidden.json()["code"] == "user_not_found"
    for action in ("disable", "reset-credentials"):
        assert sapp.post(f"/users/{root.id}/{action}", admin).status_code == 404
    assert sapp.delete(f"/users/{root.id}/sessions", admin).status_code == 404
    # the platform administrator still reads their own record
    assert sapp.get(f"/users/{root.id}", root).status_code == 200


def test_only_a_platform_admin_grants_platform_rights_or_changes_tenants(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    refused = sapp.post(
        "/users", admin, {"login": "boss", "display_name": "B", "platform_admin": True}
    )
    assert refused.status_code == 403, refused.text
    victim = sapp.invite(admin, "victim")
    for body in ({"platform_admin": True}, {"tenants": ["acme", "globex"]}):
        denied = sapp.patch(f"/users/{victim.id}", admin, body)
        assert denied.status_code == 403 and denied.json()["code"] == "platform_scope_required"
    still = sapp.get(f"/users/{victim.id}", root).json()
    assert still["platform_admin"] is False and still["tenants"] == [TENANT]
    # a tenant admin cannot reach platform scope at all
    scope = sapp.get("/users", admin, params={"scope": "platform"})
    assert scope.status_code == 403 and scope.json()["code"] == "user_admin_required"
    # the platform administrator can
    promoted = sapp.patch(
        f"/users/{victim.id}",
        root,
        {"platform_admin": True, "tenants": ["acme", "globex"]},
        params={"scope": "platform"},
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["platform_admin"] is True


def test_a_tenant_admin_sees_only_its_own_tenant_of_a_shared_user(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    both = sapp.invite(root, "shared", "viewer", tenants=["acme", "globex"], scope="platform")
    seen = sapp.get(f"/users/{both.id}", admin).json()
    assert seen["tenants"] == [TENANT]
    assert sapp.get(f"/users/{both.id}", root, params={"scope": "platform"}).json()["tenants"] == [
        "acme",
        "globex",
    ]
    # but acting on a multi-tenant user needs platform scope
    denied = sapp.post(f"/users/{both.id}/disable", admin)
    assert denied.status_code == 403


def test_update_disable_enable_and_the_status_filter(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    user = sapp.invite(admin, "target")
    edited = sapp.patch(
        f"/users/{user.id}", admin, {"display_name": "Target T", "email": "t@example.org"}
    )
    assert edited.status_code == 200 and edited.json()["display_name"] == "Target T"
    assert sapp.get("/auth/me", user).status_code == 200
    off = sapp.post(f"/users/{user.id}/disable", admin)
    assert off.status_code == 200 and off.json()["status"] == "disabled"
    assert sapp.get("/auth/me", user).status_code == 401  # the session stopped at once
    assert sapp.sign_in("target", USER_PASSWORD).status_code == 401
    disabled = sapp.get("/users", admin, params={"status": "disabled"}).json()
    assert [u["login"] for u in disabled["items"]] == ["target"]
    assert sapp.post(f"/users/{user.id}/enable", admin).json()["status"] == "active"
    assert sapp.sign_in("target", USER_PASSWORD).status_code == 200
    assert sapp.get("/users", admin, params={"status": "bogus"}).status_code == 422


def test_the_last_platform_administrator_cannot_be_disabled_or_demoted(
    sapp: SessionApp, root: Person
) -> None:
    refused = sapp.post(f"/users/{root.id}/disable", root)
    assert refused.status_code == 409 and refused.json()["code"] == "last_platform_admin"
    demote = sapp.patch(
        f"/users/{root.id}", root, {"platform_admin": False}, params={"scope": "platform"}
    )
    assert demote.status_code == 409 and demote.json()["code"] == "last_platform_admin"
    assert sapp.get("/auth/me", root).status_code == 200


def test_reset_credentials_issues_a_one_time_token_that_ends_sessions(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    user = sapp.invite(admin, "forgetful")
    issued = sapp.post(f"/users/{user.id}/reset-credentials", admin)
    assert issued.status_code == 200 and issued.json()["purpose"] == "reset"
    token = issued.json()["token"]
    done = sapp.post("/auth/complete-reset", None, {"token": token, "password": ROOT_PASSWORD})
    assert done.status_code == 200
    assert sapp.get("/auth/me", user).status_code == 401
    assert sapp.sign_in("forgetful", ROOT_PASSWORD).status_code == 200
    replay = sapp.post("/auth/complete-reset", None, {"token": token, "password": USER_PASSWORD})
    assert replay.status_code == 401


def test_sessions_are_listed_without_tokens_and_revoked_singly_or_all(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    user = sapp.invite(admin, "busy")
    second = sapp.person("busy", USER_PASSWORD, TENANT)
    listed = sapp.get(f"/users/{user.id}/sessions", admin).json()
    assert listed["total"] == 2
    text = json.dumps(listed)
    assert user.token not in text and second.token not in text and "token" not in text
    one = listed["items"][0]["id"]
    assert sapp.delete(f"/users/{user.id}/sessions/{one}", admin).status_code == 204
    active = [
        s
        for s in sapp.get(f"/users/{user.id}/sessions", admin).json()["items"]
        if not s["revoked_at"]
    ]
    assert len(active) == 1
    assert sapp.delete(f"/users/{user.id}/sessions/ssn_unknown", admin).status_code == 404
    other = sapp.get(f"/users/{root.id}/sessions", root).json()["items"][0]["id"]
    assert sapp.delete(f"/users/{user.id}/sessions/{other}", admin).status_code == 404
    revoked = sapp.delete(f"/users/{user.id}/sessions", admin)
    assert revoked.status_code == 200 and revoked.json() == {"revoked": 1}
    assert (
        sapp.get("/auth/me", user).status_code == 401
        and sapp.get("/auth/me", second).status_code == 401
    )


def test_an_idempotent_invite_replays_the_user_but_never_the_token(
    sapp: SessionApp, root: Person
) -> None:
    key = {"Idempotency-Key": "invite-frank-1"}
    body = {"login": "frank", "display_name": "Frank"}
    first = sapp.post("/users", root, body, headers=key)
    again = sapp.post("/users", root, body, headers=key)
    assert first.status_code == again.status_code == 201
    assert first.json()["user"]["id"] == again.json()["user"]["id"]
    assert first.json()["invitation"]["token"] and again.json()["invitation"]["token"] is None
    assert again.headers["idempotent-replayed"] == "true"
    clash = sapp.post("/users", root, {**body, "display_name": "Other"}, headers=key)
    assert clash.status_code == 409 and clash.json()["code"] == "idempotency_conflict"
    assert sum(1 for u in sapp.get("/users", root).json()["items"] if u["login"] == "frank") == 1
    # the stored record holds no token either
    stored = str(list(sapp.services.api_store._idem.values()))  # type: ignore[attr-defined]
    assert first.json()["invitation"]["token"] not in stored


def test_a_login_that_exists_is_reported_only_to_an_administrator(
    sapp: SessionApp, root: Person, member: Person
) -> None:
    taken = sapp.post("/users", root, {"login": "member", "display_name": "Again"})
    assert taken.status_code == 409 and taken.json()["code"] == "login_unavailable"
    assert sapp.post("/users", member, {"login": "member", "display_name": "x"}).status_code == 403


def test_user_lists_follow_the_shared_convention(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    for name in ("u1", "u2", "u3"):
        sapp.invite(admin, name)
    page = sapp.get("/users", admin, params={"limit": 2, "sort": "-login"}).json()
    assert [u["login"] for u in page["items"]] == ["u3", "u2"]
    assert page["total"] == 4 and page["count"] == 2 and page["next_offset"] == 2
    rest = sapp.get("/users", admin, params={"limit": 2, "offset": 2, "sort": "-login"}).json()
    assert [u["login"] for u in rest["items"]] == ["u1", "tadmin"] and rest["next_offset"] is None
    assert [u["login"] for u in sapp.get("/users", admin, params={"q": "U2"}).json()["items"]] == [
        "u2"
    ]


def test_no_secret_value_appears_in_any_response_audit_event_or_log(
    sapp: SessionApp, root: Person, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[Any] = []
    marker_password = "Quartz-Zebra-Violet-5"
    created = sapp.post("/users", root, {"login": "marker", "display_name": "Marker"})
    seen.append(created)
    token = created.json()["invitation"]["token"]
    seen.append(
        sapp.post("/auth/accept-invitation", None, {"token": token, "password": marker_password})
    )
    signed = sapp.sign_in("marker", marker_password)
    seen.append(signed)
    session_token = signed.json()["token"]
    user_id = signed.json()["user"]["id"]
    seen.append(sapp.get("/auth/me", None, headers={"Authorization": f"Bearer {session_token}"}))
    seen.append(sapp.get(f"/users/{user_id}", root))
    seen.append(sapp.get(f"/users/{user_id}/sessions", root))
    seen.append(sapp.get("/users", root))
    seen.append(sapp.sign_in("marker", "wrong-password-xx"))
    seen.append(sapp.post("/auth/accept-invitation", None, {"token": token, "password": "x"}))
    audit = json.dumps([r.event.to_data() for r in sapp.services.audit.query()], default=str)
    leaks = (marker_password, ROOT_PASSWORD, "wrong-password-xx")
    # the one place a one-time token may appear is the response that created it
    for response in seen[1:]:
        for secret in (*leaks, token):
            assert secret not in response.text
    assert seen[0].text.count(token) == 1
    for secret in (*leaks, token, session_token):
        assert secret not in audit
        assert secret not in caplog.text
    me_text = json.dumps([r.json() for r in seen[3:7]])
    assert session_token not in me_text


def test_user_and_session_lists_pass_the_shared_list_contract(
    sapp: SessionApp, root: Person, admin: Person
) -> None:
    from ..core.test_list_conventions import check_contract

    for name in ("c1", "c2"):
        sapp.invite(admin, name)
    users = check_contract(sapp, admin, "/users")  # type: ignore[arg-type]
    assert users["total"] == 3
    sessions = check_contract(  # type: ignore[arg-type]
        sapp, admin, f"/users/{admin.id}/sessions", searchable=False
    )
    assert sessions["total"] >= 1
