"""T31 item 5: the vendor flow (request, approve, activate, check, revoke) runs end to end
through the API. The vendor is named by an approver through the new membership route; no
store is written directly."""

from __future__ import annotations

import copy
from typing import Any

from cyberrange.domain import Role

from .conftest import (
    AUTHOR,
    OPERATOR,
    OTHER_ADMIN,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    instantiate,
)
from .poc_world import (
    SEC_APPROVER,
    VENDOR,
    PocApiWorld,
    approved_charter,
    enter_window,
    prepare_reservation,
    provision_session,
)


def separate_management_revision(env: Env) -> dict[str, Any]:
    """``inline-dut`` with the DUT's management port on a switch of its own: a separate
    management boundary, which is what vendor access requires."""
    document = copy.deepcopy(instantiate(env.api, "inline-dut"))
    oob_dut = copy.deepcopy(next(n for n in document["nodes"] if n["id"] == "oob"))
    oob_dut["id"] = "oob-dut"
    oob_dut["label"] = "DUT management switch"
    oob_dut["ports"] = [{**oob_dut["ports"][0], "id": "m1"}]
    document["nodes"].append(oob_dut)
    for link in document["links"]:
        if link["id"] == "m-dut":
            link["endpoints"] = [
                {"node": "dut", "port": "mgmt"},
                {"node": "oob-dut", "port": "m1"},
            ]
    created = env.api.post("/topologies", AUTHOR, {"topology": document, "comment": "t31"})
    assert created.status_code == 201, created.text
    approved = env.api.post(f"/revisions/{created.json()['id']}/approve", AUTHOR, {"comment": "ok"})
    assert approved.status_code == 200, approved.text
    return approved.json()


def vendor_session(env: Env) -> PocApiWorld:
    revision = separate_management_revision(env)
    held, plan = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(env, revision)
    return provision_session(env, revision, held, plan, charter_id)


def members_path(w: PocApiWorld) -> str:
    return f"/poc/reservations/{w.reservation_id}/vendor-members"


def test_the_vendor_flow_runs_end_to_end_through_the_api(env: Env) -> None:
    w = vendor_session(env)
    api = w.api
    access = f"/poc/reservations/{w.reservation_id}/vendor-access"
    ask = {"targets": ["dut"], "duration_seconds": 600}

    # before anyone names the vendor, the policy refuses: not a reservation member
    assert api.post(access, VENDOR, ask).status_code == 403

    # who may record a vendor: an approver, in the tenant, for a party the charter names
    body = {"principal": VENDOR.id, "targets": ["dut"]}
    for who in (TRAINER, TRAINEE, VENDOR, OPERATOR):
        assert api.post(members_path(w), who, body).status_code == 403, who.id
    foreign = api.post(members_path(w), OTHER_ADMIN, body)
    assert foreign.status_code == 404  # tenant scoped: no existence across tenants
    member = api.post(members_path(w), SEC_APPROVER, body)
    assert member.status_code == 201, member.text
    assert member.json()["principal"] == VENDOR.id and member.json()["targets"] == ["dut"]
    assert member.json()["recorded_by"] == SEC_APPROVER.id
    # recording again is the same record, not a second one
    again = api.post(members_path(w), SEC_APPROVER, body)
    assert again.status_code == 201 and again.json()["id"] == member.json()["id"]
    listed = api.get(members_path(w), OPERATOR).json()
    assert [m["principal"] for m in listed["items"]] == [VENDOR.id]
    assert [e for e in env.services.audit.query(action="vendor.member.record")]

    # request -> approve -> activate -> check -> revoke
    requested = api.post(access, VENDOR, ask)
    assert requested.status_code == 201, requested.text
    grant_id = requested.json()["id"]
    assert requested.json()["status"] == "requested"
    base = f"/poc/vendor-grants/{grant_id}"
    not_approved = api.post(f"{base}/activate", VENDOR)
    assert not_approved.status_code == 403
    assert not_approved.json()["code"] == "vendor_access_not_approved"
    assert api.post(f"{base}/approve", VENDOR, {"role": "security_approver"}).status_code == 403
    approved = api.post(f"{base}/approve", SEC_APPROVER, {"role": "security_approver"})
    assert approved.status_code == 200, approved.text
    active = api.post(f"{base}/activate", VENDOR)
    assert active.status_code == 200 and active.json()["status"] == "active"
    assert api.post(f"{base}/check", VENDOR, {"target": "dut"}).status_code == 200
    other = api.post(f"{base}/check", VENDOR, {"target": "gen"})
    assert other.status_code == 403 and other.json()["code"] == "vendor_target_not_granted"
    revoked = api.post(f"{base}/revoke", OPERATOR, {"reason": "done"})
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    after = api.post(f"{base}/check", VENDOR, {"target": "dut"})
    assert after.status_code == 403 and after.json()["code"] == "vendor_access_revoked"

    # closeout ends the membership with the grants; nothing grants access again
    closeout = f"/poc/reservations/{w.reservation_id}/closeout/revoke-vendor-access"
    assert api.post(closeout, OPERATOR).status_code == 200
    ended = api.get(members_path(w), OPERATOR).json()["items"]
    assert [m["revoked_at"] is not None for m in ended] == [True]
    late = api.post(access, VENDOR, ask)
    assert late.status_code == 403 and late.json()["code"] == "policy_denied"  # no longer a member
    again = api.post(members_path(w), SEC_APPROVER, {"principal": VENDOR.id, "targets": ["dut"]})
    assert again.status_code == 403 and again.json()["code"] == "vendor_access_closed"


def test_only_a_party_the_charter_names_for_approved_duts_can_be_recorded(env: Env) -> None:
    w = vendor_session(env)
    api = w.api
    stranger = api.post(
        members_path(w), SEC_APPROVER, {"principal": "vendor-9", "targets": ["dut"]}
    )
    assert stranger.status_code == 403 and stranger.json()["code"] == "vendor_member_not_named"
    for nodes in (["gen"], ["target"], ["dut", "gen"], ["nope"]):
        wide = api.post(members_path(w), SEC_APPROVER, {"principal": VENDOR.id, "targets": nodes})
        assert wide.status_code == 403, nodes
        assert wide.json()["code"] == "vendor_member_targets_unapproved"
    # an approver cannot name themselves
    me = Who(VENDOR.id, (Role.SECURITY_APPROVER,))
    assert (
        api.post(members_path(w), me, {"principal": VENDOR.id, "targets": ["dut"]}).json()["code"]
        == "vendor_member_self_recorded"
    )
    # recording does not widen anything: other targets for a recorded party are a conflict
    first = api.post(members_path(w), SEC_APPROVER, {"principal": VENDOR.id, "targets": ["dut"]})
    assert first.status_code == 201
    assert api.get(members_path(w), OPERATOR).json()["count"] == 1
    denied = [
        e
        for e in env.services.audit.query(action="vendor.member.record")
        if e.event.outcome.value == "denied"
    ]
    assert len(denied) >= 6  # every refusal is audited


def test_a_recorded_member_is_not_a_reservation_member_elsewhere(env: Env) -> None:
    w = vendor_session(env)
    api = w.api
    assert (
        api.post(
            members_path(w), SEC_APPROVER, {"principal": VENDOR.id, "targets": ["dut"]}
        ).status_code
        == 201
    )
    stored = env.services.reservations.get(w.reservation_id).reservation
    assert VENDOR.id not in {g.principal for g in stored.access_grants}  # nothing stored widens
    assert api.get(f"/reservations/{w.reservation_id}", VENDOR).status_code in (403, 404)


def test_a_vendor_who_signed_the_agreement_but_is_not_a_listed_operator_is_refused(
    env: Env,
) -> None:
    """T32 item 6: the roster is the charter's explicit ``vendor.operators``, not ``agreed_by``
    (the fixture's charter has the vendor in ``agreed_by``)."""
    from cyberrange.poc.models import VendorAccessTerms

    revision = separate_management_revision(env)
    held, plan = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(
        env, revision, vendor=VendorAccessTerms(max_access_seconds=3600, operators=())
    )
    w = provision_session(env, revision, held, plan, charter_id)
    refused = w.api.post(
        members_path(w), SEC_APPROVER, {"principal": VENDOR.id, "targets": ["dut"]}
    )
    assert refused.status_code == 403
    assert refused.json()["code"] == "vendor_member_not_named"
    assert w.api.get(members_path(w), OPERATOR).json()["count"] == 0
