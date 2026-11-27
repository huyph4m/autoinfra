"""T31 items 1 and 2: access is issued to recorded grantees only, and never on a closed
reservation (refused by the policy itself, not by a route-level state check)."""

from __future__ import annotations

from datetime import timedelta

from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessGrantSpec,
    AccessKind,
    Principal,
    Role,
    TimeWindow,
    VpnProtocol,
)
from cyberrange.policy import Action, PolicyEngine, ResourceContext

from .conftest import (
    OPERATOR,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    approved_revision,
)

BODY = {"protocol": "wireguard", "targets": ["seg-1"]}


def _spec(principal: str, role: Role = Role.TRAINEE, targets=("seg-1",)) -> AccessGrantSpec:
    return AccessGrantSpec(
        principal=principal,
        role=role,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=targets,
    )


def cohort_range(env: Env, grants: list[AccessGrantSpec]) -> tuple[str, str]:
    """A sandbox reservation compiled with ``grants`` as the requested grantees, approved and
    provisioned through the API. Returns (reservation id, range id)."""
    api, services = env.api, env.services
    revision = approved_revision(api, "trainee-sandbox")
    start = DEFAULT_EPOCH + timedelta(days=1)
    result = services.compiler.compile(
        services.revisions.get(revision["id"]),
        window=TimeWindow(start=start, end=start + timedelta(hours=4)),
        actor=TRAINER.id,
        owner=TRAINER.id,
        access_grants=grants,
    )
    services.api_store.put_execution_plan(result.plan)
    rid = result.reservation.id
    assert api.post(f"/reservations/{rid}/approve", OPERATOR).status_code == 200
    job = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": rid}), TRAINER)
    assert job["status"] == "succeeded", job
    env.clock.set(start + timedelta(minutes=5))
    return rid, job["result"]["range_id"]


def test_a_recorded_trainee_gets_their_own_grant_and_a_stranger_does_not(env: Env) -> None:
    rid, _ = cohort_range(env, [_spec(TRAINEE.id)])
    api = env.api
    path = f"/reservations/{rid}/access-grants"
    granted = api.post(path, TRAINEE, BODY)
    assert granted.status_code == 201, granted.text
    assert granted.json()["identity"] == TRAINEE.id and granted.json()["role"] == "trainee"
    # the trainer owns the reservation: no record needed for their own grant
    assert api.post(path, TRAINER, BODY).status_code == 201
    # a trainee nobody recorded is not a member: the policy refuses before the route
    stranger = Who("trainee-9", (Role.TRAINEE,))
    assert api.post(path, stranger, BODY).status_code == 403
    # the trainee sees only their own grant
    mine = api.get(path, TRAINEE)
    assert mine.status_code == 200, mine.text
    assert [g["identity"] for g in mine.json()["items"]] == [TRAINEE.id]


def test_a_grant_must_match_what_was_recorded(env: Env) -> None:
    rid, _ = cohort_range(env, [_spec(TRAINEE.id)])
    api = env.api
    path = f"/reservations/{rid}/access-grants"
    other_protocol = api.post(path, TRAINEE, {**BODY, "protocol": "openvpn"})
    assert other_protocol.status_code == 403
    assert other_protocol.json()["code"] == "grant_not_requested"
    other_node = api.post(path, TRAINEE, {**BODY, "targets": ["gw"]})
    assert other_node.status_code == 403 and other_node.json()["code"] == "grant_not_requested"
    other_role = api.post(
        path, Who(TRAINEE.id, (Role.TRAINEE, Role.EVALUATOR)), {**BODY, "role": "evaluator"}
    )
    assert other_role.status_code == 403
    assert api.get(path, OPERATOR).json()["count"] == 0  # nothing was issued


def test_a_member_with_another_role_is_not_an_unrecorded_grantee(env: Env) -> None:
    # recorded as an evaluator, the identity also holds the trainee role: asking as trainee
    # is not what was requested
    rid, _ = cohort_range(env, [_spec("dual-1", Role.EVALUATOR)])
    dual = Who("dual-1", (Role.TRAINEE, Role.EVALUATOR))
    path = f"/reservations/{rid}/access-grants"
    refused = env.api.post(path, dual, {**BODY, "role": "trainee"})
    assert refused.status_code == 403, refused.text


def test_a_released_reservation_is_never_approved_by_the_policy(env: Env) -> None:
    rid, range_id = cohort_range(env, [_spec(TRAINEE.id)])
    record = env.services.reservations.get(rid)
    engine: PolicyEngine = env.services.policy
    member = TRAINEE.id
    who = Principal(id=member, tenant=record.tenant, roles=(Role.TRAINEE,))
    now = env.clock.now()

    def ask(state: str | None):
        return engine.authorize(
            who,
            Action.ACCESS_REQUEST,
            ResourceContext(
                tenant=record.tenant,
                resource_type="access_grant",
                resource_id=rid,
                reservation=record.reservation,
                reservation_state=state,
            ),
            at=now,
        )

    assert ask("held").allowed
    # tear the range down: the reservation is released but its approval status stays approved
    api = env.api
    assert (
        api.job_of(api.post(f"/ranges/{range_id}/teardown", OPERATOR, {}), OPERATOR)["status"]
        == "succeeded"
    )
    released = env.services.reservations.get(rid)
    assert released.state.value == "released"
    assert released.reservation.approval_status.value == "approved"  # the quirk being guarded
    for state in ("released", "expired", "revoked", "rejected", "anything-unknown"):
        decision = ask(state)
        assert decision.denied, state
        assert "not held" in " ".join(decision.reasons)
    # and the API route, which passes the stored state, is refused for the recorded trainee
    refused = api.post(f"/reservations/{rid}/access-grants", TRAINEE, BODY)
    assert refused.status_code == 403 and "released" in refused.json()["detail"]


def test_grant_spec_refuses_a_principal_nobody_recorded_unless_they_own_the_reservation() -> None:
    """The route's own check, independent of the policy that normally refuses non-members."""
    import pytest

    from cyberrange.api import schemas as m
    from cyberrange.api.routes.access import _grant_spec
    from cyberrange.domain import PolicyDeniedError
    from cyberrange.domain.reservation import Reservation

    reservation = Reservation(
        id="res_000001",
        tenant="tenant-a",
        owner="trainer-1",
        window=TimeWindow(start=DEFAULT_EPOCH, end=DEFAULT_EPOCH + timedelta(hours=1)),
        access_grants=(_spec("trainee-1"),),
        correlation_id="cor_000001",
        created_at=DEFAULT_EPOCH,
    )
    body = m.AccessGrantRequest(protocol=VpnProtocol.WIREGUARD, targets=["seg-1"])
    with pytest.raises(PolicyDeniedError) as err:
        _grant_spec("stranger-1", Role.TRAINEE, body, reservation)
    assert err.value.code == "grant_not_requested"
    assert _grant_spec("trainer-1", Role.TRAINER, body, reservation).principal == "trainer-1"
    assert _grant_spec("trainee-1", Role.TRAINEE, body, reservation).targets == ("seg-1",)
