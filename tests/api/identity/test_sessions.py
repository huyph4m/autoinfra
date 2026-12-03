"""Sign-in, cookie and bearer delivery, CSRF, sign-out (T45 acceptance 1, 6, 7)."""

from __future__ import annotations

import pytest

from cyberrange.api.identity import CSRF_HEADER, SESSION_COOKIE

from ..core.harness import API, ROOT_LOGIN, ROOT_PASSWORD, USER_PASSWORD, Person, SessionApp


def _cookie_sign_in(sapp: SessionApp) -> dict:
    response = sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD, delivery="cookie")
    assert response.status_code == 200, response.text
    return response.json()


def test_bearer_sign_in_returns_the_token_once_and_sets_no_cookie(sapp: SessionApp) -> None:
    response = sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD, delivery="bearer")
    body = response.json()
    assert response.status_code == 200 and body["token"] and body["csrf_token"] is None
    assert "set-cookie" not in response.headers
    assert response.headers["cache-control"] == "no-store"
    me = sapp.client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200 and me.json()["csrf_token"] is None  # no browser session


def test_the_session_cookie_is_httponly_secure_and_samesite_strict(sapp: SessionApp) -> None:
    response = sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD, delivery="cookie")
    header = response.headers["set-cookie"]
    flags = {part.strip().lower() for part in header.split(";")}
    assert header.startswith(f"{SESSION_COOKIE}=")
    assert {"httponly", "secure", "samesite=strict", "path=/"} <= flags
    assert any(f.startswith("max-age=") for f in flags)
    body = response.json()
    assert body["token"] is None and body["csrf_token"]  # the token never reaches script
    assert header.split(";")[0].split("=", 1)[1] not in response.text


def test_a_browser_session_reads_without_csrf_and_needs_it_to_change_state(
    sapp: SessionApp,
) -> None:
    csrf = _cookie_sign_in(sapp)["csrf_token"]
    assert sapp.client.get(f"{API}/auth/me").status_code == 200  # safe method
    invite = {"login": "carol", "display_name": "Carol"}
    for headers in ({}, {CSRF_HEADER: "wrong"}, {CSRF_HEADER: csrf[:-1] + "x"}):
        refused = sapp.client.post(f"{API}/users", json=invite, headers=headers)
        assert refused.status_code == 403, refused.text
        assert refused.json()["code"] == "csrf_invalid"
    assert sapp.services.identity is not None
    assert sapp.get("/users", None, headers={}).status_code == 200  # cookie still valid
    ok = sapp.client.post(f"{API}/users", json=invite, headers={CSRF_HEADER: csrf})
    assert ok.status_code == 201, ok.text


def test_me_gives_a_reloaded_browser_its_csrf_token(sapp: SessionApp) -> None:
    first = _cookie_sign_in(sapp)["csrf_token"]
    assert sapp.client.get(f"{API}/auth/me").json()["csrf_token"] == first


def test_a_cross_origin_browser_request_is_refused_even_with_the_token(sapp: SessionApp) -> None:
    csrf = _cookie_sign_in(sapp)["csrf_token"]
    response = sapp.client.post(
        f"{API}/users",
        json={"login": "mallory", "display_name": "M"},
        headers={CSRF_HEADER: csrf, "Origin": "https://evil.example"},
    )
    assert response.status_code == 403 and response.json()["code"] == "csrf_origin"
    same = sapp.client.post(
        f"{API}/users",
        json={"login": "mallory", "display_name": "M"},
        headers={CSRF_HEADER: csrf, "Origin": "https://testserver"},
    )
    assert same.status_code == 201


def test_a_csrf_token_of_another_session_is_refused(sapp: SessionApp) -> None:
    first = _cookie_sign_in(sapp)["csrf_token"]
    sapp.client.cookies.clear()
    _cookie_sign_in(sapp)  # a second, different session
    response = sapp.client.post(
        f"{API}/users",
        json={"login": "dave", "display_name": "Dave"},
        headers={CSRF_HEADER: first},
    )
    assert response.status_code == 403 and response.json()["code"] == "csrf_invalid"


def test_bearer_requests_need_no_csrf_and_the_header_wins_over_a_cookie(
    sapp: SessionApp, root: Person
) -> None:
    _cookie_sign_in(sapp)  # the client now also holds a valid cookie
    ok = sapp.post("/users", root, {"login": "erin", "display_name": "Erin"})
    assert ok.status_code == 201
    # a bad bearer is a 401 even though a valid cookie is present: no fallback
    bad = sapp.client.get(f"{API}/auth/me", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    basic = sapp.client.get(f"{API}/auth/me", headers={"Authorization": "Basic Zm9vOmJhcg=="})
    assert basic.status_code == 401


def test_sign_out_ends_the_session_and_clears_the_cookie(sapp: SessionApp) -> None:
    csrf = _cookie_sign_in(sapp)["csrf_token"]
    assert sapp.client.post(f"{API}/auth/sign-out").status_code == 403  # CSRF applies
    out = sapp.client.post(f"{API}/auth/sign-out", headers={CSRF_HEADER: csrf})
    assert out.status_code == 204
    assert f"{SESSION_COOKIE}=" in out.headers["set-cookie"]
    assert "max-age=0" in out.headers["set-cookie"].lower()
    sapp.client.cookies.clear()
    assert sapp.client.get(f"{API}/auth/me").status_code == 401


def test_a_signed_out_bearer_token_stops_working(sapp: SessionApp, root: Person) -> None:
    assert sapp.post("/auth/sign-out", root).status_code == 204
    assert sapp.get("/auth/me", root).status_code == 401


def test_every_sign_in_failure_is_the_same_401(sapp: SessionApp) -> None:
    unknown = sapp.sign_in("nobody", ROOT_PASSWORD)
    wrong = sapp.sign_in(ROOT_LOGIN, "not-the-password")
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json() == wrong.json() | {"instance": unknown.json()["instance"]}
    assert unknown.json()["code"] == "invalid_credentials"
    assert "invalid" in unknown.json()["detail"] and ROOT_LOGIN not in unknown.text


def test_the_account_locks_after_repeated_failures_and_unlocks_on_the_clock(
    sapp: SessionApp,
) -> None:
    for _ in range(3):
        assert sapp.sign_in(ROOT_LOGIN, "bad-password-1").status_code == 401
    assert sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD).status_code == 401  # locked, same answer
    sapp.clock.advance(901)
    assert sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD).status_code == 200


def test_sessions_expire_on_the_clock(sapp: SessionApp, root: Person) -> None:
    assert sapp.get("/auth/me", root).status_code == 200
    sapp.clock.advance(13 * 3600)  # past the 12 h absolute limit
    assert sapp.get("/auth/me", root).status_code == 401


def test_change_password_needs_the_current_one_and_ends_every_session(
    sapp: SessionApp, root: Person
) -> None:
    refused = sapp.post(
        "/auth/change-password", root, {"current": "wrong-wrong-1", "new": USER_PASSWORD}
    )
    assert refused.status_code == 401
    ok = sapp.post("/auth/change-password", root, {"current": ROOT_PASSWORD, "new": USER_PASSWORD})
    assert ok.status_code == 204
    assert sapp.get("/auth/me", root).status_code == 401
    assert sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD).status_code == 401
    assert sapp.sign_in(ROOT_LOGIN, USER_PASSWORD).status_code == 200


@pytest.mark.parametrize("path", ["/policy", "/users", "/auth/me", "/catalog/components"])
def test_no_credential_is_401_with_a_bearer_challenge(sapp: SessionApp, path: str) -> None:
    response = sapp.get(path)
    assert response.status_code == 401
    assert response.json()["code"] in {"unauthenticated"}
    assert response.headers["www-authenticate"].startswith("Bearer")
    assert response.headers["content-type"].startswith("application/problem+json")


def test_an_authenticated_user_with_no_role_is_authorised_for_nothing(
    sapp: SessionApp, root: Person
) -> None:
    plain = sapp.invite(root, "plain")  # no role assigned
    assert sapp.get("/auth/me", plain).status_code == 200  # a session is not a permission
    denied = sapp.get("/catalog/components", plain)
    assert denied.status_code == 403 and denied.json()["code"] == "no_role_assigned"
    assert sapp.get("/users", plain).status_code == 403


def test_a_multi_tenant_user_must_name_its_tenant_and_only_one_it_belongs_to(
    sapp: SessionApp, root: Person
) -> None:
    both = sapp.invite(root, "both", "viewer", tenants=["acme", "globex"], scope="platform")
    unnamed = sapp.get("/catalog/components", both)
    assert unnamed.status_code == 422 and unnamed.json()["code"] == "tenant_required"
    ok = sapp.get("/catalog/components", both, headers={"X-Cyberrange-Tenant": "globex"})
    assert ok.status_code == 200
    foreign = sapp.get("/catalog/components", both, headers={"X-Cyberrange-Tenant": "initech"})
    assert foreign.status_code == 403 and foreign.json()["code"] == "tenant_not_permitted"
    me = sapp.get("/auth/me", both)  # me works without naming a tenant
    assert me.status_code == 200 and me.json()["active_tenant"] is None


def test_csrf_protects_every_state_changing_route_not_just_the_identity_ones(
    sapp: SessionApp, root: Person
) -> None:
    from ..core.harness import API

    author = sapp.invite(root, "author", "template_owner")
    doc = sapp.post("/catalog/templates/inline-dut/instantiate", author, {}).json()["topology"]
    sapp.client.cookies.clear()
    signed = sapp.sign_in("author", USER_PASSWORD, delivery="cookie").json()
    refused = sapp.client.post(f"{API}/topologies", json={"topology": doc})
    assert refused.status_code == 403 and refused.json()["code"] == "csrf_invalid"
    assert sapp.client.get(f"{API}/topologies").status_code == 200
    ok = sapp.client.post(
        f"{API}/topologies", json={"topology": doc}, headers={CSRF_HEADER: signed["csrf_token"]}
    )
    assert ok.status_code == 201, ok.text
