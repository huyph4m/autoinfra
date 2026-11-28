"""Scenario 2 (plan 10.2): remote trainee and trainer access, isolation and expiry.

The range is provisioned and closed through the HTTP API. Grants are issued at the
*service* level (``AccessService.issue_grant`` over a scope that names the cohort) for the
route, isolation and lifetime assertions. The API path is covered too: a reservation created
through the API records its grantees (``access_grants``, T32) and each recorded trainee then
requests their own grant through the API (``test_trainees_recorded_at_reservation_creation_...``);
a trainee the reservation did not record is refused (fail closed).

Asserted from the scenario's "Safeguards" paragraph: route allowlists, no default or
management or foreign-tenant route, per-user isolation, MFA, short credential lifetime,
audit, an emergency control that disconnects users and quarantines the lab without deleting
diagnostic evidence, and a lab that stays inaccessible when readiness fails. At the end
access is revoked before the reservation's addresses are released.
"""

from __future__ import annotations

import ipaddress
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.access import (
    AccessDeniedError,
    GrantStatus,
    RoutePolicyViolation,
)
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessGrantSpec,
    AccessKind,
    Role,
    VpnProtocol,
)

from .harness import (
    OPERATOR,
    TENANT,
    TRAINEE,
    TRAINER,
    Who,
    World,
    approved_revision,
    assert_clean_world,
    held_reservation,
    provision,
    teardown,
    window,
    world,
)

PEER = "198.51.100.20"  # a documentation address standing in for the trainee's laptop


def spec(principal: str, role: Role, *targets: str) -> AccessGrantSpec:
    return AccessGrantSpec(
        principal=principal,
        role=role,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=targets,
    )


COHORT = (
    spec("trainee-1", Role.TRAINEE, "jump-1"),
    spec("trainee-2", Role.TRAINEE, "jump-2"),
    spec("trainer-1", Role.TRAINER, "seg-1", "seg-2", "seg-3"),
)


class Lab:
    """An active sandbox range with the cohort named in its access scope."""

    def __init__(self, w: World, reservation_id: str, range_id: str, scope: Any) -> None:
        self.w, self.reservation_id, self.range_id, self.scope = w, reservation_id, range_id, scope

    def issue(self, who: AccessGrantSpec, **kwargs: Any) -> Any:
        return self.w.services.access.issue_grant(self.scope, who, actor="trainer-1", **kwargs)


def open_lab(w: World) -> Lab:
    """Steps 1-2: the trainer picks the revision and window; the range is provisioned and
    the access window opens."""
    revision = approved_revision(w, "trainee-sandbox")
    held = held_reservation(w, revision["id"])
    job = provision(w, held["id"])
    assert job["result"]["state"] == "active", job
    w.clock.set(DEFAULT_EPOCH + timedelta(days=1))  # the reservation window opens
    topology = w.services.revisions.get(revision["id"]).topology
    scope = w.services.access_space.scope(
        held["id"], topology, client_pool=w.services.settings.access_client_pool
    ).model_copy(update={"requested_grants": COHORT})
    return Lab(w, held["id"], job["result"]["range_id"], scope)


def test_grants_carry_only_assigned_routes_and_isolate_users(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        t1, t2, trainer = (lab.issue(s, ttl_seconds=3600) for s in COHORT)

        # step 4: a trainee receives only the assigned jump-host route
        assert {r.prefix for r in t1.routes} == {"10.60.1.5/32"}
        assert {r.prefix for r in t2.routes} == {"10.60.2.5/32"}
        assert not {r.prefix for r in t1.routes} & {r.prefix for r in t2.routes}
        # no default, management, or foreign-tenant route on any grant
        management = [ipaddress.ip_network(p) for p in lab.scope.management_prefixes]
        for grant in (t1, t2, trainer):
            assert grant.routes
            for route in grant.routes:
                net = ipaddress.ip_network(route.prefix)
                assert net.prefixlen > 0, "no default route"
                assert not any(net.overlaps(m) for m in management), route.prefix
        # short credential lifetime, distinct addresses and credentials per user
        assert all(g.expires_at <= DEFAULT_EPOCH + timedelta(days=1, hours=4) for g in (t1, t2))
        assert len({g.client_address for g in (t1, t2, trainer)}) == 3
        assert len({g.key_id for g in (t1, t2, trainer)}) == 3
        # a repeat request is idempotent and creates no second grant
        assert lab.issue(COHORT[0], ttl_seconds=3600).id == t1.id
        assert len(w.services.access.grants(lab.reservation_id)) == 3

        # another identity cannot fetch a trainee's config through the API
        mallory = Who("trainee-2", (Role.TRAINEE,))
        denied = w.api.get(f"/access-grants/{t1.id}/config", mallory)
        assert denied.status_code in (403, 404)
        # the owner can read the grant list; the API never shows key material
        listing = w.api.get(f"/reservations/{lab.reservation_id}/access-grants", TRAINER)
        assert listing.status_code == 200 and "PRIVATE" not in listing.text.upper()

        torn = teardown(w, lab.range_id)
        assert torn["result"]["state"] == "archived"
        assert_clean_world(w)


def test_requests_outside_the_allowlist_are_refused_and_audited(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        trainee = COHORT[0]
        mgmt = lab.scope.management_prefixes[0]
        for bad in ("0.0.0.0/0", "10.0.0.0/8", mgmt, "10.60.2.5/32"):
            with pytest.raises(RoutePolicyViolation):
                lab.issue(trainee, requested_routes=[bad], ttl_seconds=3600)
        assert w.services.access.grants(lab.reservation_id) == ()
        # an identity the reservation did not request is refused, as is an over-long lifetime
        stranger = spec("mallory", Role.TRAINEE, "jump-1")
        with pytest.raises(AccessDeniedError) as unrequested:
            lab.issue(stranger)
        assert unrequested.value.code == "grant_not_requested"
        with pytest.raises(RoutePolicyViolation):
            lab.issue(trainee, ttl_seconds=10 * 365 * 24 * 3600)
        actions = {r.event.action for r in w.services.audit.query(tenant="tenant-a")}
        assert "access.violation" in actions
        torn = teardown(w, lab.range_id)
        assert torn["result"]["state"] == "archived"
        assert_clean_world(w)


def test_login_needs_mfa_and_ends_with_the_grant_lifetime(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        access = w.services.access
        grant = lab.issue(COHORT[0], ttl_seconds=3600)
        with pytest.raises(AccessDeniedError) as no_mfa:
            access.start_session(grant.id, peer_address=PEER, mfa_verified=False)
        assert no_mfa.value.code == "mfa_required"
        session = access.start_session(grant.id, peer_address=PEER, mfa_verified=True)
        assert access.active_sessions(lab.reservation_id) == (session,)
        assert access.render_config(grant.id, actor="trainee-1").client_text

        # expiry: after the lifetime the sweep expires the grant, ends the session and
        # revokes the credentials; nothing can log in or fetch a config any more
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=1, minutes=1))
        swept = w.services.lifecycle.sweep_access()
        assert swept.swept == 1 and swept.failures == ()
        assert access.get_grant(grant.id).status is GrantStatus.EXPIRED
        assert access.active_grants(lab.reservation_id) == ()
        assert access.active_sessions(lab.reservation_id) == ()
        with pytest.raises(AccessDeniedError):
            access.start_session(grant.id, peer_address=PEER, mfa_verified=True)
        with pytest.raises(Exception) as expired_config:
            access.render_config(grant.id, actor="trainee-1")
        assert getattr(expired_config.value, "code", "") != ""
        torn = teardown(w, lab.range_id)
        assert torn["result"]["state"] == "archived"
        assert_clean_world(w)


def test_emergency_disconnect_quarantines_without_deleting_evidence(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        access = w.services.access
        grants = [lab.issue(s, ttl_seconds=3600) for s in COHORT[:2]]
        for grant in grants:
            access.start_session(grant.id, peer_address=PEER, mfa_verified=True)
        inventory_before = w.provider_owned()
        audit_before = w.services.audit.count()

        result = access.emergency_disconnect(
            lab.reservation_id,
            correlation_id=lab.scope.correlation_id,
            actor="operator-1",
            reason="suspected boundary violation",
            tenant=TENANT,
        )
        assert set(result.revoked_grants) == {g.id for g in grants}
        assert len(result.ended_sessions) == 2 and result.failures == ()
        assert access.active_sessions(lab.reservation_id) == ()
        assert access.quarantine_of(lab.reservation_id) is not None
        # the lab and the audit trail are untouched: diagnostic evidence survives
        assert w.provider_owned() == inventory_before
        assert w.services.audit.count() > audit_before
        # new access is refused while quarantined, then allowed once it is lifted
        with pytest.raises(AccessDeniedError) as quarantined:
            lab.issue(COHORT[2], ttl_seconds=3600)
        assert quarantined.value.code == "reservation_quarantined"
        access.lift_quarantine(lab.reservation_id, actor="operator-1", reason="restored")
        assert lab.issue(COHORT[2], ttl_seconds=3600).status is GrantStatus.ACTIVE
        # repeating the emergency control is a harmless no-op
        again = access.emergency_disconnect(
            lab.reservation_id,
            correlation_id=lab.scope.correlation_id,
            actor="operator-1",
            reason="again",
            tenant=TENANT,
        )
        assert again.failures == ()
        torn = teardown(w, lab.range_id)
        assert torn["result"]["state"] == "archived"
        assert_clean_world(w)


def test_teardown_revokes_access_before_releasing_addresses(tmp_path: Path) -> None:
    keys = FakeKeyProvider()
    with world(tmp_path, keys=keys) as w:
        lab = open_lab(w)
        access = w.services.access
        grants = [lab.issue(s, ttl_seconds=3600) for s in COHORT]
        session = access.start_session(grants[0].id, peer_address=PEER, mfa_verified=True)

        torn = teardown(w, lab.range_id)
        assert torn["status"] == "succeeded", torn
        assert torn["result"]["state"] == "archived"

        # sessions ended and credentials revoked and destroyed for every grant
        assert not access.active_sessions(lab.reservation_id)
        assert access.get_grant(grants[0].id).status is GrantStatus.REVOKED
        assert not any(keys.exists(g.key_id) for g in grants)
        assert all(keys.is_revoked(g.key_id) for g in grants)
        assert session.id  # the session existed before teardown

        # order in the audit trail: access revoked, then the reservation released
        records = w.services.audit.query(tenant="tenant-a")
        sequence = {}
        for record in records:
            sequence.setdefault(record.event.action, []).append(record.sequence)
        assert max(sequence["access.session.end"]) < min(sequence["reservation.release"])
        assert max(sequence["access.grant.revoke"]) < min(sequence["reservation.release"])
        assert min(sequence["range.access.revoke"]) < min(sequence["reservation.release"])
        # the revocation of each key happened before its destruction
        for grant in grants:
            calls = [c for c in keys.calls if c.endswith(grant.key_id)]
            assert calls.index(f"keys.revoke:{grant.key_id}") < calls.index(
                f"keys.destroy:{grant.key_id}"
            )
        assert_clean_world(w)


@pytest.mark.parametrize(
    ("rollback_fails", "status", "code"),
    [(False, 403, "policy_denied"), (True, 409, "range_not_active")],
    ids=["rolled-back", "rollback-incomplete"],
)
def test_a_range_that_failed_provisioning_stays_inaccessible(
    tmp_path: Path, rollback_fails: bool, status: int, code: str
) -> None:
    """Safeguard: a failed provisioning leaves the lab with no access until it is rebuilt,
    whether the rollback completed (reservation released: policy refuses, since T31) or is
    still owed (held: the range is not active)."""
    with world(tmp_path) as w:
        revision = approved_revision(w, "trainee-sandbox")
        held = held_reservation(w, revision["id"])
        backend = w.services.sites[w.site].backend
        backend.faults.inject(
            FaultMode.FAIL,
            operation="compute.vm.clone",
            nth=2,
            times=50,
            reservation_id=held["id"],
        )
        if rollback_fails:
            backend.faults.inject(FaultMode.FAIL_ON_CLEANUP, times=2, reservation_id=held["id"])
        job = provision(w, held["id"])
        assert job["result"]["state"] != "active"
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1))
        asked = w.api.post(
            f"/reservations/{held['id']}/access-grants",
            TRAINER,
            {"protocol": "wireguard", "targets": ["seg-1"]},
        )
        assert asked.status_code == status and asked.json()["code"] == code, asked.text
        assert w.services.access.grants(held["id"]) == ()
        backend.faults.clear()
        assert teardown(w, job["result"]["range_id"])["result"]["state"] == "archived"
        assert_clean_world(w)


def test_a_trainee_the_reservation_did_not_record_is_refused(tmp_path: Path) -> None:
    """The API only lets reservation members request access; this reservation recorded no
    grantee, so the trainee is refused (fail closed)."""
    with world(tmp_path) as w:
        lab = open_lab(w)
        denied = w.api.post(
            f"/reservations/{lab.reservation_id}/access-grants",
            TRAINEE,
            {"protocol": "wireguard", "targets": ["jump-1"]},
        )
        assert denied.status_code == 403
        assert w.services.access.grants(lab.reservation_id) == ()
        assert teardown(w, lab.range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_trainees_recorded_at_reservation_creation_request_their_own_access_through_the_api(
    tmp_path: Path,
) -> None:
    """T32: ``access_grants`` on reservation creation records the cohort, and each recorded
    trainee then gets exactly their recorded grant through the API (and nothing wider)."""
    with world(tmp_path) as w:
        revision = approved_revision(w, "trainee-sandbox")
        created = w.api.post(
            "/reservations",
            TRAINER,
            {
                "revision_id": revision["id"],
                "window": window(days=1),
                "access_grants": [
                    {
                        "principal": "trainee-1",
                        "role": "trainee",
                        "protocol": "wireguard",
                        "targets": ["jump-1"],
                    },
                    {
                        "principal": "trainee-2",
                        "role": "trainee",
                        "protocol": "wireguard",
                        "targets": ["jump-2"],
                    },
                ],
            },
        )
        assert created.status_code == 201, created.text
        rid = created.json()["id"]
        assert w.api.post(f"/reservations/{rid}/approve", OPERATOR).status_code == 200
        job = provision(w, rid)
        assert job["result"]["state"] == "active", job
        w.clock.set(DEFAULT_EPOCH + timedelta(days=1))

        path = f"/reservations/{rid}/access-grants"
        mine = w.api.post(path, TRAINEE, {"protocol": "wireguard", "targets": ["jump-1"]})
        assert mine.status_code == 201, mine.text
        assert mine.json()["identity"] == "trainee-1" and mine.json()["targets"] == ["jump-1"]
        # a trainee cannot reach the other trainee's jump host, nor can an unrecorded user
        wider = w.api.post(path, TRAINEE, {"protocol": "wireguard", "targets": ["jump-2"]})
        assert wider.status_code == 403 and wider.json()["code"] == "grant_not_requested"
        stranger = Who("trainee-9", (Role.TRAINEE,))
        refused = w.api.post(path, stranger, {"protocol": "wireguard", "targets": ["jump-1"]})
        assert refused.status_code == 403
        assert [g.identity for g in w.services.access.grants(rid)] == ["trainee-1"]
        assert teardown(w, job["result"]["range_id"])["result"]["state"] == "archived"
        assert_clean_world(w)
