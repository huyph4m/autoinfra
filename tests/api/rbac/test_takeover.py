"""Invariant 15 on user administration: no takeover of an account holding more than the caller."""

from __future__ import annotations

from .conftest import Person, RbacApp


def _sec(rapp: RbacApp, root: Person) -> Person:
    person = rapp.invite(root, "sec")
    rapp.seed(person, "security_approver")
    return person


def _attempts(rapp: RbacApp, caller: Person, target: Person) -> list[tuple[str, int, str]]:
    """Every account-changing call a user administrator can make, and what it got."""
    calls = (
        ("reset", rapp.post(f"/users/{target.id}/reset-credentials", caller)),
        ("disable", rapp.post(f"/users/{target.id}/disable", caller)),
        ("enable", rapp.post(f"/users/{target.id}/enable", caller)),
        ("patch", rapp.patch(f"/users/{target.id}", caller, {"display_name": "Changed"})),
        ("revoke_all", rapp.delete(f"/users/{target.id}/sessions", caller)),
        ("revoke_one", rapp.delete(f"/users/{target.id}/sessions/ssn_000999", caller)),
    )
    return [(name, r.status_code, r.json().get("code", "")) for name, r in calls]


def test_a_tenant_admin_cannot_take_over_a_security_approver(rapp: RbacApp, root: Person) -> None:
    tadmin = rapp.invite(root, "tadmin")
    rapp.seed(tadmin, "tenant_admin")
    sec = _sec(rapp, root)
    for name, status, code in _attempts(rapp, tadmin, sec):
        assert (status, code) == (403, "user_exceeds_caller"), name
    # nothing happened: still active, same name, the approver's session still works
    assert rapp.get("/auth/me", sec).status_code == 200
    assert rapp.get(f"/users/{sec.id}", tadmin).json()["display_name"] == "Sec"
    changed = {"identity.user_disable", "identity.credentials_reset", "identity.user_update"}
    assert not [
        e for e in rapp.audit_events("identity.") if e.action in changed and e.subject_id == sec.id
    ]
    # reading the user is unchanged, and the refusal says no more than a 403
    refused = rapp.post(f"/users/{sec.id}/reset-credentials", tadmin).json()
    assert refused["details"] == {} and "token" not in str(refused)


def test_a_tenant_admin_still_manages_users_holding_fewer_permissions(
    rapp: RbacApp, root: Person
) -> None:
    tadmin = rapp.invite(root, "tadmin")
    rapp.seed(tadmin, "tenant_admin")
    trainee = rapp.invite(root, "tina")
    rapp.seed(trainee, "trainee")
    bare = rapp.invite(root, "bare")
    for target in (trainee, bare):
        reset = rapp.post(f"/users/{target.id}/reset-credentials", tadmin)
        assert reset.status_code == 200 and reset.json()["token"], target.id
        assert rapp.patch(f"/users/{target.id}", tadmin, {"display_name": "X"}).status_code == 200
        assert rapp.post(f"/users/{target.id}/disable", tadmin).status_code == 200
        assert rapp.post(f"/users/{target.id}/enable", tadmin).status_code == 200
        assert rapp.delete(f"/users/{target.id}/sessions", tadmin).status_code == 200


def test_a_custom_user_manage_holder_cannot_touch_a_tenant_admin(
    rapp: RbacApp, root: Person
) -> None:
    rapp.make_role(root, "acme.helpdesk", ["user.manage"])
    desk = rapp.invite(root, "desk")
    rapp.assign(root, desk, "acme.helpdesk")
    boss = rapp.invite(root, "boss")
    rapp.seed(boss, "tenant_admin")
    for name, status, code in _attempts(rapp, desk, boss):
        assert (status, code) == (403, "user_exceeds_caller"), name
    assert rapp.get("/auth/me", boss).status_code == 200
    # it still manages users who hold no more than it does
    peer = rapp.invite(root, "peer")
    rapp.assign(root, peer, "acme.helpdesk")
    bare = rapp.invite(root, "bare")
    for target in (peer, bare):
        assert rapp.post(f"/users/{target.id}/reset-credentials", desk).status_code == 200
        assert rapp.post(f"/users/{target.id}/disable", desk).status_code == 200
        assert rapp.post(f"/users/{target.id}/enable", desk).status_code == 200


def test_a_user_may_still_change_its_own_account_details(rapp: RbacApp, root: Person) -> None:
    tadmin = rapp.invite(root, "tadmin")
    rapp.seed(tadmin, "tenant_admin")
    mine = rapp.patch(f"/users/{tadmin.id}", tadmin, {"display_name": "Me"})
    assert mine.status_code == 200
