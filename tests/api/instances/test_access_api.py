"""Acceptance 6: access details never contain a secret, a user without a grant cannot read them,
and revoking a grant ends that user's VPN session."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, Role
from cyberrange.scenarios import Caller

from ..conftest import ADMIN, AUTHOR, EVALUATOR, OPERATOR, TRAINEE, Env, Who
from .conftest import approved_scenario, launch, launch_window, launched

GRANTEE = {
    "principal": TRAINEE.id,
    "role": "trainee",
    "protocol": "wireguard",
    "targets": ["seg-1"],
}
MARKER = "hunter2-MARKER-9f3a"


def sandbox(env: Env) -> dict[str, Any]:
    """A launched trainee-sandbox with TRAINEE as a grantee, the window open, and the trainee's
    own grant requested through the access plane."""
    api = env.api
    scenario = approved_scenario(api, template="trainee-sandbox")
    instance = launched(api, scenario, access_grants=[GRANTEE])
    env.clock.set(DEFAULT_EPOCH + timedelta(hours=2))
    path = f"/reservations/{instance['reservation_id']}/access-grants"
    made = api.post(path, TRAINEE, {"protocol": "wireguard", "targets": ["seg-1"]})
    assert made.status_code == 201, made.text
    return {"instance": instance, "grant": made.json()}


def test_the_manager_sees_grants_addresses_and_console_references(env: Env) -> None:
    ctx = sandbox(env)
    shown = env.api.get(f"/instances/{ctx['instance']['id']}/access", OPERATOR)
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert [g["identity"] for g in body["grants"]] == [TRAINEE.id]
    grant = body["grants"][0]
    assert grant["credential_refs"]["private_key_ref"].startswith("secret://")
    assert grant["client_address"] and grant["public_key"]
    assert body["consoles"] and all(
        c["reference"].startswith("console://") for c in body["consoles"]
    )
    assert body["addresses"]


def test_access_details_never_contain_a_secret(env: Env) -> None:
    ctx = sandbox(env)
    for who in (OPERATOR, TRAINEE):
        text = env.api.get(f"/instances/{ctx['instance']['id']}/access", who).text
        assert "BEGIN" not in text and MARKER not in text
        assert not re.search(r"[A-Za-z0-9+/]{43}=", text.replace("secret://", ""))
        assert not re.search(r'"(?:private_key|psk|client_config|password|token)"\s*:', text)
        for ref in re.findall(r'"(?:private_key_ref|psk_ref|cert_ref)":\s*"([^"]+)"', text):
            assert ref.startswith("secret://")


def test_a_grantee_reads_only_their_own_access(env: Env) -> None:
    ctx = sandbox(env)
    mine = env.api.get(f"/instances/{ctx['instance']['id']}/access", TRAINEE)
    assert mine.status_code == 200, mine.text
    body = mine.json()
    assert [g["identity"] for g in body["grants"]] == [TRAINEE.id]
    assert body["addresses"] == []  # the range's address plan is for managers


def test_a_user_without_a_grant_cannot_read_access_details(env: Env) -> None:
    ctx = sandbox(env)
    path = f"/instances/{ctx['instance']['id']}/access"
    stranger = Who("trainee-2", (Role.TRAINEE,))
    for who in (stranger, EVALUATOR):
        denied = env.api.get(path, who)
        assert denied.status_code == 404, denied.text  # not a viewer: no hint it exists
    # a trainer-less shared viewer (named by the owner) can see the instance but not its access
    env.services.instances.set_sharing(
        Caller(id=AUTHOR.id, tenant=AUTHOR.tenant), ctx["instance"]["id"], [stranger.id]
    )
    assert env.api.get(f"/instances/{ctx['instance']['id']}", stranger).status_code == 200
    assert env.api.get(path, stranger).status_code == 403


def test_revoking_a_grant_ends_that_users_vpn_session(env: Env) -> None:
    ctx = sandbox(env)
    iid, gid = ctx["instance"]["id"], ctx["grant"]["id"]
    session = env.services.access.start_session(gid, peer_address="203.0.113.7", mfa_verified=True)
    assert env.services.access.active_sessions(ctx["instance"]["reservation_id"])

    assert env.api.post(f"/instances/{iid}/access/{gid}/revoke", TRAINEE, {}).status_code == 403
    revoked = env.api.post(f"/instances/{iid}/access/{gid}/revoke", OPERATOR, {"reason": "left"})
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"

    assert env.services.access.active_sessions(ctx["instance"]["reservation_id"]) == ()
    ended = env.services.access._store.get_session(session.id)  # type: ignore[attr-defined]
    assert ended.ended_at is not None and ended.end_reason
    # the revoked user can no longer read an active grant
    after = env.api.get(f"/instances/{iid}/access", OPERATOR).json()
    assert after["grants"][0]["status"] == "revoked"
    # a grant of another instance is the same 404 as a missing one
    other = launched(
        env.api,
        approved_scenario(env.api, title="Other"),
        window=launch_window(start=DEFAULT_EPOCH + timedelta(hours=6)),
    )
    foreign = env.api.post(f"/instances/{other['id']}/access/{gid}/revoke", OPERATOR, {})
    missing = env.api.post(f"/instances/{other['id']}/access/grt_999999/revoke", OPERATOR, {})
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "access_grant_not_found"


def test_launch_refuses_an_access_grant_naming_a_missing_node(env: Env) -> None:
    scenario = approved_scenario(env.api, template="trainee-sandbox")
    bad = {**GRANTEE, "targets": ["no-such-node"]}
    refused = launch(env.api, scenario, access_grants=[bad])
    assert refused.status_code == 422, refused.text
    assert env.api.get("/instances", AUTHOR).json()["total"] == 0
    assert ADMIN and OPERATOR
