"""Access grants: RBAC before the access service, own-grant-only, no key material, revocation."""

from __future__ import annotations

import re
from datetime import timedelta

from cyberrange.access import GrantStatus
from cyberrange.domain import DEFAULT_EPOCH, Role

from .conftest import (
    ADMIN,
    EVALUATOR,
    OPERATOR,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    World,
    approved_revision,
    reservation,
)

BODY = {"protocol": "wireguard", "targets": ["seg-1"]}


def path(w: World) -> str:
    return f"/reservations/{w.ids['sandbox_reservation']}/access-grants"


def test_a_grant_carries_only_derived_routes_and_no_default_route(world: World) -> None:
    grant = world.api.get(path(world), TRAINER).json()["items"][0]
    assert grant["identity"] == TRAINER.id and grant["role"] == "trainer"
    assert grant["status"] == "active" and grant["targets"] == ["seg-1"]
    prefixes = {r["prefix"] for r in grant["routes"]}
    assert prefixes and not prefixes & {"0.0.0.0/0", "::/0"}
    assert all(r["target"] == "seg-1" for r in grant["routes"])
    assert grant["client_address"].startswith("10.99.0.")


def test_the_client_config_has_references_not_key_material(world: World) -> None:
    response = world.api.get(f"/access-grants/{world.ids['grant']}/config", TRAINER)
    assert response.status_code == 200
    config = response.json()
    assert config["protocol"] == "wireguard" and config["filename"].endswith(".conf")
    assert "secret://" in config["client_config"]
    assert not re.search(r"[A-Za-z0-9+/]{43}=", config["client_config"])  # no raw WG key
    assert "BEGIN" not in config["client_config"]
    assert "server_text" not in response.text  # the gateway's peer stanza stays server-side
    assert set(config["routes"]) == {
        r["prefix"] for r in world.api.get(path(world), TRAINER).json()["items"][0]["routes"]
    }
    assert world.services.audit.query(action="access.config.render")


def test_only_reservation_members_in_the_window_can_request_access(world: World) -> None:
    api = world.api
    # RBAC is checked before the access service is reached
    for who in (TRAINEE, EVALUATOR, OPERATOR, ADMIN):
        denied = api.post(path(world), who, BODY)
        assert denied.status_code == 403, (who.id, denied.text)
    # before the window opens even the owner is refused
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=6))
    late = api.post(path(world), TRAINER, BODY)
    assert late.status_code == 403 and "window" in late.json()["detail"]
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=3))
    assert api.post(path(world), TRAINER, BODY).status_code == 403
    assert api.get(f"/access-grants/{world.ids['grant']}/config", TRAINER).status_code == 403


def test_the_role_comes_from_the_identity_never_the_body(world: World) -> None:
    api = world.api
    dual = Who(TRAINER.id, (Role.TRAINER, Role.EVALUATOR))
    ambiguous = api.post(path(world), dual, BODY)
    assert ambiguous.status_code == 403 and ambiguous.json()["code"] == "role_required"
    assert set(ambiguous.json()["details"]["eligible"]) == {"trainer", "evaluator"}
    unheld = api.post(path(world), TRAINER, {**BODY, "role": "evaluator"})
    assert unheld.status_code == 403 and unheld.json()["code"] == "role_not_held"
    chosen = api.post(path(world), dual, {**BODY, "role": "trainer"})
    assert chosen.status_code == 201 and chosen.json()["id"] == world.ids["grant"]
    for field in ("principal", "identity"):
        smuggled = api.post(path(world), TRAINER, {**BODY, field: "someone-else"})
        assert smuggled.status_code == 422 and smuggled.json()["code"] == "request_invalid"


def test_forbidden_routes_are_refused_and_audited(world: World) -> None:
    api = world.api
    for routes in (["0.0.0.0/0"], ["::/0"], ["0.0.0.0/1", "128.0.0.0/1"], ["8.8.8.8/32"]):
        response = api.post(path(world), TRAINER, {**BODY, "routes": routes})
        assert response.status_code == 403, (routes, response.text)
    violations = world.services.audit.query(action="access.violation")
    assert violations
    assert api.post(path(world), TRAINER, {**BODY, "targets": ["gw"]}).status_code == 403


def test_a_repeat_with_other_parameters_is_refused_not_ignored(world: World) -> None:
    api = world.api
    same = api.post(path(world), TRAINER, BODY)
    assert same.status_code == 201 and same.json()["id"] == world.ids["grant"]
    narrower = api.post(path(world), TRAINER, {**BODY, "routes": ["10.60.1.0/24"]})
    assert narrower.status_code in (403, 409), narrower.text
    other = api.post(path(world), TRAINER, {"protocol": "openvpn", "targets": ["seg-1"]})
    assert other.status_code in (403, 409), other.text
    assert len(api.get(path(world), TRAINER).json()["items"]) == 1


def test_listing_shows_own_grants_and_oversight_roles_see_all(world: World) -> None:
    api = world.api
    assert [g["id"] for g in api.get(path(world), TRAINER).json()["items"]] == [world.ids["grant"]]
    assert [g["id"] for g in api.get(path(world), OPERATOR).json()["items"]] == [world.ids["grant"]]
    assert api.get(path(world), TRAINEE).status_code == 403


def test_revocation_ends_the_grant_and_the_config(world: World) -> None:
    api = world.api
    assert api.delete(f"/access-grants/{world.ids['grant']}", TRAINEE).status_code == 403
    revoked = api.delete(f"/access-grants/{world.ids['grant']}", OPERATOR)
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert revoked.json()["revoked_at"] is not None
    again = api.delete(f"/access-grants/{world.ids['grant']}", TRAINER)
    assert again.status_code == 200 and again.json()["status"] == "revoked"
    gone = api.get(f"/access-grants/{world.ids['grant']}/config", TRAINER)
    assert gone.status_code == 409  # revoked grants are never rendered
    grant = world.services.access.get_grant(world.ids["grant"])
    assert grant.status is GrantStatus.REVOKED and grant.credentials_revoked
    assert api.delete("/access-grants/grt_424242", OPERATOR).status_code == 404


def test_teardown_revokes_access_before_the_reservation_is_released(world: World) -> None:
    api = world.api
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=2))
    torn = api.job_of(
        api.post(f"/ranges/{world.ids['sandbox_range']}/teardown", TRAINER, {}), TRAINER
    )
    assert torn["status"] == "succeeded" and torn["result"]["reservation_released"] is True
    grant = world.services.access.get_grant(world.ids["grant"])
    assert grant.status is GrantStatus.REVOKED and grant.credentials_revoked
    # after the reservation is released nothing new can be issued on it, even in the window
    again = api.post(path(world), TRAINER, BODY)
    assert again.status_code == 403 and again.json()["code"] == "policy_denied"
    assert "released" in again.json()["detail"]  # refused by the policy, not by the route


def test_access_needs_an_active_range(env: Env) -> None:
    api = env.api
    revision = approved_revision(api, "trainee-sandbox")
    held = reservation(api, revision["id"], env)  # approved, but nothing provisioned
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    response = api.post(f"/reservations/{held['id']}/access-grants", TRAINER, BODY)
    assert response.status_code == 409 and response.json()["code"] == "range_not_active"
