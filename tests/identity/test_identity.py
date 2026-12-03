from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta

import pytest
from tests.identity.conftest import GOOD_PW, OTHER_PW, Harness

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
    UnauthenticatedError,
)
from cyberrange.identity import SecureTokenSource, UserStatus, hash_token


def secs(h: Harness, n: int) -> None:
    h.clock.advance(n)


# ---- criterion 1: nothing sensitive stored or logged -------------------------------


def test_no_clear_secrets_in_db_audit_or_logs(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    marker_pw = "Marker-Planted-Pw-4242!"
    user, issued = h.service.invite(
        actor=h.admin_id,
        scope=None,
        login="mia",
        display_name="Mia",
        email=None,
        tenants=("acme",),
    )
    h.service.accept_invitation(issued.token, marker_pw)
    signed = h.service.sign_in("mia", marker_pw)
    reset = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("mia", "Wrong-Marker-Pw-1!")
    planted = [marker_pw, "Wrong-Marker-Pw-1!", issued.token, reset.token, signed.token, GOOD_PW]
    blob = "\n".join(e.model_dump_json() for e in h.audit._events) + caplog.text
    for value in planted:
        assert value not in blob
    assert "secret://bootstrap/admin" in blob  # the reference, not the value, is audited
    if h.path is not None:
        for name in ("users.db", "sessions.db"):
            con = sqlite3.connect(h.path / name)
            con.execute("PRAGMA wal_checkpoint(FULL)")
            con.close()
            raw = b"".join(p.read_bytes() for p in h.path.glob(name + "*"))
            for value in planted:
                assert value.encode() not in raw
            assert hash_token(signed.token).encode() in raw or name == "users.db"
    assert signed.token not in repr(signed)


# ---- criterion 2: uniform failure, lockout ------------------------------------------


def test_unknown_and_wrong_password_fail_identically(h: Harness) -> None:
    h.invite_active("ann")
    errs = []
    for login, pw in (("ghost", GOOD_PW), ("ann", "Wrong-Pass-123!"), ("!!bad login", "x")):
        with pytest.raises(UnauthenticatedError) as ei:
            h.service.sign_in(login, pw)
        errs.append((ei.value.code, ei.value.message, ei.value.details))
    assert len(set(map(str, errs))) == 1


def test_unknown_user_still_does_scrypt_work(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    from cyberrange.identity import provider

    calls = []
    real = provider.verify_password
    monkeypatch.setattr(provider, "verify_password", lambda p, s: calls.append(1) or real(p, s))
    h.invite_active("ann")
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ghost", "whatever")
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ann", "whatever")
    assert len(calls) == 2


def test_lockout_and_expiry(h: Harness) -> None:
    h.invite_active("ann")
    for _ in range(3):
        with pytest.raises(UnauthenticatedError):
            h.service.sign_in("ann", "Wrong-Pass-123!")
    with pytest.raises(UnauthenticatedError) as ei:  # correct password, still locked
        h.service.sign_in("ann", GOOD_PW)
    assert ei.value.code == "invalid_credentials"
    secs(h, 599)
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ann", GOOD_PW)
    secs(h, 2)
    assert h.service.sign_in("ann", GOOD_PW).user.login == "ann"
    # counter was reset: two failures do not lock again
    for _ in range(2):
        with pytest.raises(UnauthenticatedError):
            h.service.sign_in("ann", "Wrong-Pass-123!")
    assert h.service.sign_in("ann", GOOD_PW)


# ---- criterion 3: sessions ----------------------------------------------------------


def test_session_idle_and_absolute_expiry(h: Harness) -> None:
    h.invite_active("ann")
    s = h.service.sign_in("ann", GOOD_PW)
    secs(h, 1700)
    h.service.validate_session(s.token)  # slides idle window
    secs(h, 1700)
    h.service.validate_session(s.token)
    secs(h, 1859)  # never early: idle + one throttle interval (1800 + 60)
    h.service.validate_session(s.token)
    secs(h, 1861)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(s.token)
    s2 = h.service.sign_in("ann", GOOD_PW)
    for _ in range(5):  # keep active past absolute limit (7200)
        secs(h, 1500)
        try:
            h.service.validate_session(s2.token)
        except UnauthenticatedError:
            break
    else:
        pytest.fail("absolute expiry never applied")
    assert h.clock.now() - s2.session.created_at >= timedelta(seconds=7200)


def test_revoke_single_and_per_user_and_disable(h: Harness) -> None:
    user = h.invite_active("ann")
    a, b, c = (h.service.sign_in("ann", GOOD_PW) for _ in range(3))
    h.service.revoke_session(actor=h.admin_id, scope=None, session_id=a.session.id)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(a.token)
    h.service.validate_session(b.token)
    h.service.sign_out(b.token)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(b.token)
    h.service.validate_session(c.token)
    d = h.service.sign_in("ann", GOOD_PW)
    assert h.service.revoke_user_sessions(actor=h.admin_id, scope=None, user_id=user.id) == 2
    for t in (c, d):
        with pytest.raises(UnauthenticatedError):
            h.service.validate_session(t.token)
    e = h.service.sign_in("ann", GOOD_PW)
    h.service.disable_user(actor=h.admin_id, scope=None, user_id=user.id)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(e.token)
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ann", GOOD_PW)
    h.service.enable_user(actor=h.admin_id, scope=None, user_id=user.id)
    assert h.service.sign_in("ann", GOOD_PW)


def test_garbage_token_rejected(h: Harness) -> None:
    for t in ("", "nope", "tok123"):
        with pytest.raises(UnauthenticatedError):
            h.service.validate_session(t)


# ---- criterion 4: invitation and reset tokens ---------------------------------------


def test_invitation_single_use_expiry_and_supersede(h: Harness) -> None:
    user, t1 = h.service.invite(
        actor=h.admin_id,
        scope=None,
        login="bob",
        display_name="Bob",
        email=None,
        tenants=("acme",),
    )
    t2 = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    with pytest.raises(UnauthenticatedError):  # superseded by newer token
        h.service.accept_invitation(t1.token, GOOD_PW)
    with pytest.raises(DomainValidationError):  # policy failure does not burn the token
        h.service.accept_invitation(t2.token, "short")
    u = h.service.accept_invitation(t2.token, GOOD_PW)
    assert u.status is UserStatus.ACTIVE
    with pytest.raises(UnauthenticatedError):  # once only
        h.service.accept_invitation(t2.token, OTHER_PW)

    _, t3 = h.service.invite(
        actor=h.admin_id,
        scope=None,
        login="cy",
        display_name="Cy",
        email=None,
        tenants=("acme",),
    )
    secs(h, 86400)
    with pytest.raises(UnauthenticatedError):
        h.service.accept_invitation(t3.token, GOOD_PW)


def test_reset_flow_expiry_supersede_and_session_revocation(h: Harness) -> None:
    user = h.invite_active("ann")
    s = h.service.sign_in("ann", GOOD_PW)
    r1 = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    r2 = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    with pytest.raises(UnauthenticatedError):
        h.service.complete_reset(r1.token, OTHER_PW)
    with pytest.raises(UnauthenticatedError):  # wrong purpose
        h.service.accept_invitation(r2.token, OTHER_PW)
    h.service.complete_reset(r2.token, OTHER_PW)
    with pytest.raises(UnauthenticatedError):
        h.service.complete_reset(r2.token, GOOD_PW)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(s.token)
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ann", GOOD_PW)
    assert h.service.sign_in("ann", OTHER_PW)
    r3 = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    secs(h, 3600)
    with pytest.raises(UnauthenticatedError):
        h.service.complete_reset(r3.token, GOOD_PW)


def test_reset_clears_lockout(h: Harness) -> None:
    user = h.invite_active("ann")
    for _ in range(3):
        with pytest.raises(UnauthenticatedError):
            h.service.sign_in("ann", "Wrong-Pass-123!")
    r = h.service.reset_credentials(actor=h.admin_id, scope=None, user_id=user.id)
    h.service.complete_reset(r.token, OTHER_PW)
    assert h.service.sign_in("ann", OTHER_PW)


def test_change_password(h: Harness) -> None:
    h.invite_active("ann")
    user = h.users.find_by_login("ann")
    assert user is not None
    s = h.service.sign_in("ann", GOOD_PW)
    with pytest.raises(UnauthenticatedError):
        h.service.change_password(user_id=user.id, current="Wrong-Pass-123!", new=OTHER_PW)
    h.service.change_password(user_id=user.id, current=GOOD_PW, new=OTHER_PW)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(s.token)
    assert h.service.sign_in("ann", OTHER_PW)


def test_password_policy(h: Harness) -> None:
    _, t = h.service.invite(
        actor=h.admin_id,
        scope=None,
        login="dee",
        display_name="Dee",
        email=None,
        tenants=("acme",),
    )
    for bad in ("short1A!", "alllowercaseletters", "Dee-Dee-Dee-1234"):
        with pytest.raises(DomainValidationError) as ei:
            h.service.accept_invitation(t.token, bad)
        assert bad not in str(ei.value.to_dict())


# ---- criterion 5: administration ----------------------------------------------------


def test_admin_crud_tenant_scoped_and_audited(h: Harness) -> None:
    a1 = h.invite_active("ann", ("acme",))
    b1 = h.invite_active("bob", ("beta",))
    h.invite_active("cat", ("acme", "beta"))
    # make ann an acme administrator-by-membership: members of the tenant may act in it
    scoped = dict(actor=a1.id, scope="acme")
    logins = [u.login for u in h.service.list_users(**scoped)]
    assert logins == ["ann", "cat"]
    assert [u.login for u in h.service.list_users(**scoped, search="CAT")] == ["cat"]
    assert [u.login for u in h.service.list_users(**scoped, search="ann@")] == ["ann"]
    assert h.service.list_users(**scoped, status=UserStatus.DISABLED) == ()
    # beta user is invisible: not found, same as nonexistent
    with pytest.raises(NotFoundError) as e1:
        h.service.get_user(**scoped, user_id=b1.id)
    with pytest.raises(NotFoundError) as e2:
        h.service.get_user(**scoped, user_id="usr_999999")
    assert e1.value.to_dict() == e2.value.to_dict()
    with pytest.raises(NotFoundError):
        h.service.disable_user(**scoped, user_id=b1.id)
    with pytest.raises(NotFoundError):
        h.service.update_user(**scoped, user_id=b1.id, display_name="X")
    # cannot act in a tenant you do not belong to
    with pytest.raises(PolicyDeniedError):
        h.service.list_users(actor=a1.id, scope="beta")
    # platform-wide needs a platform admin; tenant member cannot escalate
    with pytest.raises(PolicyDeniedError):
        h.service.list_users(actor=a1.id, scope=None)
    with pytest.raises(PolicyDeniedError):
        h.service.set_platform_admin(actor=a1.id, user_id=a1.id, value=True)
    with pytest.raises(PolicyDeniedError):
        h.service.invite(
            **scoped,
            login="eve",
            display_name="E",
            email=None,
            tenants=("acme",),
            platform_admin=True,
        )
    with pytest.raises(PolicyDeniedError):
        h.service.invite(**scoped, login="eve", display_name="E", email=None, tenants=("beta",))
    upd = h.service.update_user(**scoped, user_id=a1.id, display_name="Ann A", email="a@x.org")
    assert upd.display_name == "Ann A"
    d = h.service.disable_user(**scoped, user_id=a1.id)
    assert d.status is UserStatus.DISABLED
    assert len(h.service.list_users(actor=h.admin_id, scope=None, limit=2, offset=1)) == 2
    actions = {e.action for e in h.audit._events}
    assert {
        "identity.user_invite",
        "identity.user_update",
        "identity.user_disable",
        "identity.invitation_accept",
        "identity.bootstrap",
    } <= actions
    disable = next(e for e in h.audit._events if e.action == "identity.user_disable")
    assert disable.actor == a1.id and disable.tenant == "acme"


def test_duplicate_login_conflict_and_invalid_login(h: Harness) -> None:
    h.invite_active("ann")
    with pytest.raises(ConflictError) as ei:
        h.service.invite(
            actor=h.admin_id,
            scope=None,
            login="ANN",
            display_name="A",
            email=None,
            tenants=("acme",),
        )
    assert ei.value.code == "login_unavailable"
    with pytest.raises(DomainValidationError):
        h.service.invite(
            actor=h.admin_id,
            scope=None,
            login="no spaces",
            display_name="A",
            email=None,
            tenants=("acme",),
        )


def test_last_platform_admin_protected(h: Harness) -> None:
    with pytest.raises(ConflictError) as ei:
        h.service.disable_user(actor=h.admin_id, scope=None, user_id=h.admin_id)
    assert ei.value.code == "last_platform_admin"
    with pytest.raises(ConflictError):
        h.service.set_platform_admin(actor=h.admin_id, user_id=h.admin_id, value=False)
    second = h.invite_active("two")
    h.service.set_platform_admin(actor=h.admin_id, user_id=second.id, value=True)
    h.service.disable_user(actor=h.admin_id, scope=None, user_id=second.id)  # not the last
    h.service.enable_user(actor=h.admin_id, scope=None, user_id=second.id)
    h.service.disable_user(actor=second.id, scope=None, user_id=h.admin_id)
    with pytest.raises(PolicyDeniedError):  # disabled admin cannot act any more
        h.service.list_users(actor=h.admin_id, scope=None)
    with pytest.raises(ConflictError):
        h.service.disable_user(actor=second.id, scope=None, user_id=second.id)


# ---- criterion 6: activity ----------------------------------------------------------


def test_active_users_and_throttled_writes(h: Harness) -> None:
    ann = h.invite_active("ann")
    h.invite_active("bob", ("beta",))
    s = h.service.sign_in("ann", GOOD_PW)
    t0 = h.users.get_user(ann.id).last_activity_at
    assert t0 == h.clock.now()
    secs(h, 30)
    h.service.validate_session(s.token)
    assert h.users.get_user(ann.id).last_activity_at == t0  # throttled
    secs(h, 31)
    h.service.validate_session(s.token)
    assert h.users.get_user(ann.id).last_activity_at == h.clock.now()
    active = h.service.active_users(actor=h.admin_id, scope=None, within_seconds=300)
    assert [u.login for u in active] == ["ann"]
    secs(h, 400)
    assert h.service.active_users(actor=h.admin_id, scope=None, within_seconds=300) == ()
    assert [
        u.login for u in h.service.active_users(actor=h.admin_id, scope=None, within_seconds=9999)
    ] == ["ann"]
    assert h.service.active_users(actor=h.admin_id, scope="beta", within_seconds=9999) == ()


# ---- criterion 7: bootstrap ---------------------------------------------------------


def test_bootstrap_once(h: Harness) -> None:
    before = h.users.list_users()
    admin = before[0]
    cred = h.users.get_credential(admin.id)
    res = h.service.bootstrap_platform_admin(
        login="other",
        display_name="O",
        tenant="platform",
        password_ref="secret://bootstrap/admin",
        resolver=lambda r: OTHER_PW,
    )
    assert not res.created
    assert h.users.list_users() == before
    assert h.users.get_credential(admin.id) == cred
    assert h.service.sign_in("root", GOOD_PW)
    assert admin.platform_admin and admin.status is UserStatus.ACTIVE


def test_bootstrap_rejects_non_reference_and_weak_secret(h: Harness, tmp_path) -> None:
    from cyberrange.identity import IdentityService, InMemorySessionStore, InMemoryUserStore

    svc = IdentityService(
        users=InMemoryUserStore(),
        sessions=InMemorySessionStore(),
        clock=h.clock,
        ids=h.ids,
        audit=h.audit,
        config=h.config,
        tokens=h.tokens,
    )
    with pytest.raises(DomainValidationError):
        svc.bootstrap_platform_admin(
            login="r",
            display_name="R",
            tenant="p",
            password_ref=GOOD_PW,
            resolver=lambda r: GOOD_PW,
        )
    with pytest.raises(DomainValidationError) as ei:
        svc.bootstrap_platform_admin(
            login="r",
            display_name="R",
            tenant="p",
            password_ref="secret://x/y",
            resolver=lambda r: "weak",
        )
    assert "weak" not in str(ei.value.to_dict())


# ---- criterion 8: durability --------------------------------------------------------


def test_sqlite_survives_reopen(h: Harness) -> None:
    if h.path is None:
        pytest.skip("memory store has nothing to reopen")
    h.invite_active("ann")
    s = h.service.sign_in("ann", GOOD_PW)
    _, inv = h.service.invite(
        actor=h.admin_id, scope=None, login="new", display_name="N", email=None, tenants=("acme",)
    )
    for _ in range(3):
        with pytest.raises(UnauthenticatedError):
            h.service.sign_in("root", "Wrong-Pass-123!")
    h.reopen()
    assert h.service.validate_session(s.token).user.login == "ann"
    assert h.service.accept_invitation(inv.token, OTHER_PW).login == "new"
    with pytest.raises(UnauthenticatedError):  # lockout persisted
        h.service.sign_in("root", GOOD_PW)
    with pytest.raises(UnauthenticatedError):  # token still single use
        h.service.accept_invitation(inv.token, OTHER_PW)


def test_secure_token_source_and_hash() -> None:
    src = SecureTokenSource()
    assert src.new_token() != src.new_token()
    assert len(src.random_bytes(16)) == 16
    assert hash_token("a").startswith("sha256:")


# ---- review round 1 ----------------------------------------------------------------


def test_idle_bound_is_precise(h: Harness) -> None:
    h.invite_active("ann")
    s = h.service.sign_in("ann", GOOD_PW)
    secs(h, 1859)
    h.service.validate_session(s.token)
    s = h.service.sign_in("ann", GOOD_PW)
    secs(h, 1860)
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(s.token)


def test_tenant_member_cannot_act_on_platform_admin(h: Harness) -> None:
    member = h.invite_active("mem", ("platform",))  # shares a tenant with root
    root = h.admin_id
    scoped = dict(actor=member.id, scope="platform")
    calls = [
        lambda: h.service.reset_credentials(**scoped, user_id=root),
        lambda: h.service.disable_user(**scoped, user_id=root),
        lambda: h.service.update_user(**scoped, user_id=root, display_name="Pwned"),
        lambda: h.service.enable_user(**scoped, user_id=root),
        lambda: h.service.revoke_user_sessions(**scoped, user_id=root),
        lambda: h.service.list_sessions(**scoped, user_id=root),
    ]
    sess = h.service.sign_in("root", GOOD_PW)
    calls.append(lambda: h.service.revoke_session(**scoped, session_id=sess.session.id))
    for call in calls:
        with pytest.raises(PolicyDeniedError):
            call()
    assert h.users.get_user(root).display_name == "Root"
    assert h.service.validate_session(sess.token)
    assert h.service.sign_in("root", GOOD_PW)


def test_tenant_member_cannot_act_on_multi_tenant_user(h: Harness) -> None:
    member = h.invite_active("mem", ("acme",))
    other = h.invite_active("two", ("acme", "beta"))
    scoped = dict(actor=member.id, scope="acme")
    with pytest.raises(PolicyDeniedError):
        h.service.reset_credentials(**scoped, user_id=other.id)
    with pytest.raises(PolicyDeniedError):
        h.service.disable_user(**scoped, user_id=other.id)
    # a platform administrator still can
    h.service.disable_user(actor=h.admin_id, scope="acme", user_id=other.id)


def test_revoke_between_read_and_touch_stays_revoked(h: Harness) -> None:
    h.invite_active("ann")
    s = h.service.sign_in("ann", GOOD_PW)
    secs(h, 120)  # past the throttle so validate wants to write
    real = h.sessions.touch

    def racing_touch(session_id, at):  # type: ignore[no-untyped-def]
        h.sessions.revoke(session_id, at)  # revoke lands between read and write
        real(session_id, at)

    h.sessions.touch = racing_touch  # type: ignore[method-assign]
    h.service.validate_session(s.token)  # this request began before the revoke
    h.sessions.touch = real  # type: ignore[method-assign]
    assert h.sessions.get_session(s.session.id).revoked_at is not None
    with pytest.raises(UnauthenticatedError):
        h.service.validate_session(s.token)


def test_change_password_is_lockout_limited(h: Harness) -> None:
    ann = h.invite_active("ann")
    for _ in range(3):
        with pytest.raises(UnauthenticatedError):
            h.service.change_password(user_id=ann.id, current="Wrong-Pass-123!", new=OTHER_PW)
    with pytest.raises(UnauthenticatedError):  # correct current password, now locked
        h.service.change_password(user_id=ann.id, current=GOOD_PW, new=OTHER_PW)
    with pytest.raises(UnauthenticatedError):
        h.service.sign_in("ann", GOOD_PW)
    secs(h, 601)
    h.service.change_password(user_id=ann.id, current=GOOD_PW, new=OTHER_PW)


def test_platform_changes_audited_at_platform_scope(h: Harness) -> None:
    two = h.invite_active("two", ("acme", "beta"))
    h.service.set_platform_admin(actor=h.admin_id, user_id=two.id, value=True)
    h.service.set_tenants(actor=h.admin_id, user_id=two.id, tenants=("beta", "acme"))
    events = [
        e for e in h.audit._events if e.action == "identity.user_update" and e.actor == h.admin_id
    ]
    assert len(events) == 2 and all(e.tenant is None for e in events)
