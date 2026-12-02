"""T32 item 6: ``access_grants`` on reservation creation. The grantees are validated strictly,
recorded on the reservation, and are the only identities besides the owner that can later
request a VPN grant."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.api import Settings
from cyberrange.domain import DEFAULT_EPOCH, Role

from .conftest import (
    BIG_QUOTA,
    EVALUATOR,
    OPERATOR,
    OTHER_TENANT,
    TENANT,
    TRAINEE,
    TRAINER,
    Env,
    approved_revision,
    window,
)

GRANTEE = {
    "principal": TRAINEE.id,
    "role": "trainee",
    "protocol": "wireguard",
    "targets": ["seg-1"],
}


def _create(env: Env, revision_id: str, grants: list[Any], **extra: Any) -> Any:
    return env.api.post(
        "/reservations",
        TRAINER,
        {"revision_id": revision_id, "window": window(env, days=2), "access_grants": grants},
        **extra,
    )


def test_a_recorded_grantee_can_later_request_access_and_others_cannot(env: Env) -> None:
    api = env.api
    revision = approved_revision(api, "trainee-sandbox")
    created = _create(env, revision["id"], [GRANTEE])
    assert created.status_code == 201, created.text
    stored = env.services.reservations.get(created.json()["id"]).reservation
    assert [(g.principal, g.role, g.targets) for g in stored.access_grants] == [
        (TRAINEE.id, Role.TRAINEE, ("seg-1",))
    ]
    rid = created.json()["id"]
    assert api.post(f"/reservations/{rid}/approve", OPERATOR).status_code == 200
    job = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": rid}), TRAINER)
    assert job["status"] == "succeeded", job
    env.clock.set(DEFAULT_EPOCH + timedelta(days=2))

    body = {"protocol": "wireguard", "targets": ["seg-1"]}
    granted = api.post(f"/reservations/{rid}/access-grants", TRAINEE, body)
    assert granted.status_code == 201, granted.text
    assert granted.json()["identity"] == TRAINEE.id and granted.json()["targets"] == ["seg-1"]
    # the recorded grant is the ceiling: another protocol is refused, and so is anyone unnamed
    other = api.post(f"/reservations/{rid}/access-grants", TRAINEE, {**body, "protocol": "openvpn"})
    assert other.status_code == 403 and other.json()["code"] == "grant_not_requested"
    assert api.post(f"/reservations/{rid}/access-grants", EVALUATOR, body).status_code == 403


@pytest.mark.parametrize(
    ("grantee", "status", "code"),
    [
        ({**GRANTEE, "role": "vendor_operator"}, 422, None),  # not a lab role
        ({**GRANTEE, "role": "tenant_admin"}, 422, None),
        ({**GRANTEE, "role": "superuser"}, 422, None),  # unknown role
        ({**GRANTEE, "protocol": "telnet"}, 422, None),  # unknown protocol
        ({k: v for k, v in GRANTEE.items() if k != "protocol"}, 422, None),  # protocol required
        ({**GRANTEE, "targets": []}, 422, None),
        ({**GRANTEE, "targets": ["no-such-node"]}, 422, "access_grant_invalid"),
        ({**GRANTEE, "kind": "vendor_management"}, 422, None),  # extra field forbidden
        ({**GRANTEE, "principal": "bad principal!"}, 422, None),
    ],
)
def test_a_malformed_grantee_is_refused_before_anything_is_reserved(
    env: Env, grantee: dict[str, Any], status: int, code: str | None
) -> None:
    revision = approved_revision(env.api, "trainee-sandbox")
    refused = _create(env, revision["id"], [grantee])
    assert refused.status_code == status, refused.text
    if code is not None:
        assert refused.json()["code"] == code
    assert env.api.get("/reservations", TRAINER).json()["count"] == 0


def test_a_principal_may_appear_only_once(env: Env) -> None:
    revision = approved_revision(env.api, "trainee-sandbox")
    refused = _create(env, revision["id"], [GRANTEE, {**GRANTEE, "protocol": "openvpn"}])
    assert refused.status_code == 422 and refused.json()["code"] == "access_grant_invalid"
    assert env.api.get("/reservations", TRAINER).json()["count"] == 0


def test_grants_are_part_of_the_idempotent_request(env: Env) -> None:
    revision = approved_revision(env.api, "trainee-sandbox")
    headers = {"Idempotency-Key": "res-grants-1"}
    first = _create(env, revision["id"], [GRANTEE], headers=headers)
    again = _create(env, revision["id"], [GRANTEE], headers=headers)
    assert first.status_code == again.status_code == 201
    assert (
        again.headers["idempotent-replayed"] == "true" and again.json()["id"] == first.json()["id"]
    )
    changed = _create(env, revision["id"], [], headers=headers)
    assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"


def test_a_grantee_cannot_name_a_node_an_access_scope_cannot_grant(env: Env) -> None:
    """Collectors, gateways and the like are never reachable by a grant; refused up front."""
    revision = approved_revision(env.api, "trainee-sandbox")
    for node in ("collector", "gw", "oob", "ws-1", "tgt-1"):
        refused = _create(env, revision["id"], [{**GRANTEE, "targets": ["seg-1", node]}])
        assert refused.status_code == 422, (node, refused.text)
        body = refused.json()
        assert body["code"] == "access_grant_invalid", body
        assert body["details"]["ungrantable_targets"] == [node]
    assert env.api.get("/reservations", TRAINER).json()["count"] == 0
    # a jump host is grantable
    assert _create(env, revision["id"], [{**GRANTEE, "targets": ["jump-1"]}]).status_code == 201


def test_access_grants_on_create_count_against_the_access_grant_quota(make_env: Any) -> None:
    """T32 review nit 2: the grantees are charged to the tenant's ``access_grants`` quota."""
    quota = {**BIG_QUOTA, "access_grants": 1}
    env = make_env(
        settings=Settings(
            identity="test_headers", tenant_quotas={TENANT: quota, OTHER_TENANT: quota}
        )
    )
    revision = approved_revision(env.api, "trainee-sandbox")
    two = [GRANTEE, {**GRANTEE, "principal": EVALUATOR.id, "role": "evaluator"}]
    refused = _create(env, revision["id"], two)
    assert refused.status_code == 403 and refused.json()["code"] == "quota_exceeded", refused.text
    assert env.api.get("/reservations", TRAINER).json()["count"] == 0
    assert _create(env, revision["id"], [GRANTEE]).status_code == 201  # exactly at the limit
