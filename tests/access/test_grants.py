"""AC1, AC2, AC3, AC7: grants, routes, expiry, idempotency, rendered configs."""

from __future__ import annotations

import pytest

from cyberrange.access import GatewaySettings, GrantNotActiveError, RoutePolicyViolation
from cyberrange.access.errors import AccessDeniedError, AccessInvariantError
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    AuditOutcome,
    IdempotencyConflictError,
    Role,
    VpnProtocol,
)

from .world import World


def spec_for(world: World, who: str = "alice") -> AccessGrantSpec:
    return next(s for s in world.scope.requested_grants if s.principal == who)


def test_trainee_grant_has_only_assigned_routes(world: World) -> None:  # AC1
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    assert grant.route_prefixes == ("10.20.1.10/32", "10.20.2.0/24")
    assert grant.targets == ("jump1", "lab-net")
    assert grant.reservation_id == world.scope.reservation_id and grant.tenant == "tenant-a"
    assert grant.source_address_validation and grant.bandwidth_limit_mbps == 20
    assert world.audit.actions().count("access.route.assign") == 2


def test_narrowing_to_requested_routes(world: World) -> None:
    grant = world.access.issue_grant(
        world.scope, spec_for(world), actor="portal", requested_routes=["10.20.2.0/25"]
    )
    assert grant.route_prefixes == ("10.20.2.0/25",)


@pytest.mark.parametrize(
    ("route", "code"),
    [
        ("0.0.0.0/0", "egress.default_route"),
        ("::/0", "egress.default_route"),
        ("10.99.0.5/32", "egress.management_plane"),
        ("10.30.4.0/24", "egress.cross_tenant"),
        ("10.20.0.0/16", "egress.overbroad"),
        ("10.0.0.0/8", "egress.private_wide"),
        ("10.21.1.1/32", "access.route_not_assigned"),
        ("10.20.1.10/24", "access.invalid_prefix"),
    ],
)
def test_forbidden_routes_are_rejected(world: World, route: str, code: str) -> None:  # AC1
    with pytest.raises(RoutePolicyViolation) as exc:
        world.access.issue_grant(
            world.scope, spec_for(world), actor="portal", requested_routes=[route]
        )
    assert code in {v["code"] for v in exc.value.details["violations"]}
    assert world.access.grants(world.scope.reservation_id) == ()
    denied = [e for e in world.audit.events if e.action == "access.violation"]
    assert denied and denied[0].outcome is AuditOutcome.DENIED
    assert denied[0].correlation_id == world.scope.correlation_id


def test_management_target_is_never_granted(world: World) -> None:
    spec = AccessGrantSpec(
        principal="alice",
        role=Role.TRAINEE,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=("mgmt-gw",),
    )
    scope = world.scope.evolve(requested_grants=(spec,))
    with pytest.raises(RoutePolicyViolation):
        world.access.issue_grant(scope, spec, actor="portal")


def test_unknown_target_and_unrequested_grant_refused(world: World) -> None:
    ghost = spec_for(world).evolve(targets=("nowhere",))
    with pytest.raises(AccessDeniedError):  # not requested by the reservation
        world.access.issue_grant(world.scope, ghost, actor="portal")
    scope = world.scope.evolve(requested_grants=(ghost,))
    with pytest.raises(RoutePolicyViolation):
        world.access.issue_grant(scope, ghost, actor="portal")


def test_unapproved_or_outside_window_reservation_refused(world: World) -> None:
    with pytest.raises(AccessDeniedError):
        world.access.issue_grant(
            world.scope.evolve(approved=False), spec_for(world), actor="portal"
        )
    world.clock.advance(5 * 3600)
    with pytest.raises(AccessDeniedError):
        world.access.issue_grant(world.scope, spec_for(world), actor="portal")


def test_grant_expires_by_clock_and_cannot_be_rendered(world: World) -> None:  # AC2
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal", ttl_seconds=600)
    rid = world.scope.reservation_id
    assert world.access.active_grants(rid) == (grant,)
    world.access.render_config(grant.id, actor="portal")
    world.clock.advance(601)
    assert world.access.active_grants(rid) == ()
    with pytest.raises(GrantNotActiveError):
        world.access.render_config(grant.id, actor="portal")
    swept = world.access.sweep_expired()
    assert [g.id for g in swept] == [grant.id]
    assert world.keys.exists(grant.key_id) is False
    assert "access.grant.expire" in world.audit.actions()


def test_grant_never_outlives_the_reservation_window(world: World) -> None:
    world.clock.advance(3.5 * 3600)
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    assert grant.expires_at == world.scope.window.end


def test_revoked_grant_not_active_and_not_renderable(world: World) -> None:  # AC2
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    world.access.revoke_grant(grant.id, actor="trainer", reason="end of class")
    assert world.access.active_grants(world.scope.reservation_id) == ()
    with pytest.raises(GrantNotActiveError):
        world.access.render_config(grant.id, actor="portal")
    with pytest.raises(AccessDeniedError):
        world.access.start_session(grant.id, peer_address="203.0.113.9", mfa_verified=True)
    assert world.access.get_grant(grant.id).credentials_revoked


def test_second_grant_is_idempotent_and_keys_not_shared(world: World) -> None:  # AC3
    first = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    again = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    assert again == first and world.keys.calls.count("keys.issue") == 1
    other = world.access.issue_grant(world.scope, spec_for(world, "bob"), actor="portal")
    assert other.id != first.id
    assert {first.key_id, first.private_key_ref, first.psk_ref}.isdisjoint(
        {other.key_id, other.private_key_ref, other.psk_ref}
    )
    assert first.client_address != other.client_address


def test_conflicting_repeat_request_is_rejected(world: World) -> None:
    world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    changed = spec_for(world).evolve(protocol=VpnProtocol.OPENVPN)
    scope = world.scope.evolve(requested_grants=(changed,))
    with pytest.raises(IdempotencyConflictError):
        world.access.issue_grant(scope, changed, actor="portal")


def test_provider_returning_shared_refs_is_refused(world: World) -> None:
    first = world.access.issue_grant(world.scope, spec_for(world), actor="portal")

    class Sharing(type(world.keys)):  # type: ignore[misc]
        def issue(self, **kw):  # type: ignore[no-untyped-def]
            material = super().issue(**kw)
            return material.evolve(private_key_ref=first.private_key_ref)

    world.access._keys = Sharing()
    with pytest.raises(AccessInvariantError):
        world.access.issue_grant(world.scope, spec_for(world, "bob"), actor="portal")


def test_reissue_after_expiry_gets_fresh_keys(world: World) -> None:
    first = world.access.issue_grant(world.scope, spec_for(world), actor="portal", ttl_seconds=60)
    world.clock.advance(61)
    second = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    assert second.id != first.id and second.key_id != first.key_id


def test_wireguard_config_has_allowed_routes_only_and_no_key_material(world: World) -> None:  # AC7
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    cfg = world.access.render_config(grant.id, actor="portal")
    allowed = next(line for line in cfg.client_text.splitlines() if line.startswith("AllowedIPs"))
    assert allowed == "AllowedIPs = 10.20.1.10/32, 10.20.2.0/24"
    assert "0.0.0.0/0" not in cfg.client_text and "::/0" not in cfg.client_text
    assert f"PrivateKey = {grant.private_key_ref}" in cfg.client_text
    assert f"AllowedIPs = {grant.client_address}" in cfg.server_text
    assert cfg.filename.endswith("-wg.conf")


def test_openvpn_config_has_allowed_routes_only_and_no_key_material(world: World) -> None:  # AC7
    spec = spec_for(world).evolve(protocol=VpnProtocol.OPENVPN)
    scope = world.scope.evolve(requested_grants=(spec,))
    grant = world.access.issue_grant(scope, spec, actor="portal")
    text = world.access.render_config(grant.id, actor="portal").client_text
    routes = [line for line in text.splitlines() if line.startswith("route ")]
    assert routes == ["route 10.20.1.10 255.255.255.255", "route 10.20.2.0 255.255.255.0"]
    assert "route-nopull" in text and 'pull-filter ignore "redirect-gateway"' in text
    assert "0.0.0.0 0.0.0.0" not in text
    assert f"key {grant.private_key_ref}" in text
    for forbidden in ("BEGIN", "PRIVATE KEY"):
        assert forbidden not in text


def test_no_private_material_in_audit_or_models(world: World) -> None:  # AC7 / invariant 8
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    world.access.render_config(grant.id, actor="portal")
    dump = grant.to_json() + "".join(e.to_json() for e in world.audit.events)
    assert "BEGIN" not in dump and "secret://" in dump
    for e in world.audit.events:
        assert "secret://" not in e.to_json()


def test_sessions_login_audit_and_mfa(world: World) -> None:
    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    with pytest.raises(AccessDeniedError):
        world.access.start_session(grant.id, peer_address="203.0.113.9", mfa_verified=False)
    session = world.access.start_session(grant.id, peer_address="203.0.113.9", mfa_verified=True)
    rid = world.scope.reservation_id
    assert world.access.active_sessions(rid) == (session,)
    world.access.end_session(session.id, actor="alice")
    assert world.access.active_sessions(rid) == ()
    actions = world.audit.actions()
    assert {"access.login", "access.session.start", "access.session.end"} <= set(actions)
    logins = [e for e in world.audit.events if e.action == "access.login"]
    assert [e.outcome for e in logins] == [AuditOutcome.DENIED, AuditOutcome.SUCCESS]
    assert all(e.correlation_id == world.scope.correlation_id for e in world.audit.events)


def test_revoke_credential_failure_keeps_grant_revoked_and_is_retryable(world: World) -> None:
    from cyberrange.access import CredentialRevocationFailed

    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    world.keys.fail("revoke")
    with pytest.raises(CredentialRevocationFailed):
        world.access.revoke_grant(grant.id, actor="trainer", reason="stop")
    assert world.access.active_grants(world.scope.reservation_id) == ()
    assert not world.access.get_grant(grant.id).credentials_revoked
    assert world.access.revoke_grant(grant.id, actor="trainer", reason="stop").credentials_revoked


def test_gateway_settings_reject_bad_endpoint() -> None:
    with pytest.raises(Exception):  # noqa: B017
        GatewaySettings(endpoint="no port", server_public_key="x")


def _issue_narrow(world: World):  # type: ignore[no-untyped-def]
    return world.access.issue_grant(
        world.scope,
        spec_for(world),
        actor="portal",
        requested_routes=["10.20.2.0/25"],
        ttl_seconds=600,
        bandwidth_mbps=30,
    )


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"requested_routes": ["0.0.0.0/0"]}, "egress.default_route"),
        ({"ttl_seconds": 100_000}, "access.ttl_limit"),
        ({"bandwidth_mbps": 9999}, "access.bandwidth_limit"),
        ({"bandwidth_mbps": 0}, "access.bandwidth_limit"),
    ],
)
def test_invalid_repeat_is_rejected_and_audited(world: World, kwargs: dict, code: str) -> None:  # type: ignore[type-arg]
    existing = _issue_narrow(world)
    before = len([e for e in world.audit.events if e.action == "access.violation"])
    params = {"requested_routes": ["10.20.2.0/25"], "ttl_seconds": 600, "bandwidth_mbps": 30}
    params.update(kwargs)
    with pytest.raises(RoutePolicyViolation) as exc:
        world.access.issue_grant(world.scope, spec_for(world), actor="portal", **params)  # type: ignore[arg-type]
    assert code in {v["code"] for v in exc.value.details["violations"]}
    after = [e for e in world.audit.events if e.action == "access.violation"]
    assert len(after) == before + 1 and after[-1].outcome is AuditOutcome.DENIED
    assert world.access.get_grant(existing.id) == existing


@pytest.mark.parametrize(
    "kwargs",
    [
        {"requested_routes": ["10.20.2.0/24"]},
        {"ttl_seconds": 900},
        {"bandwidth_mbps": 40},
        {},
    ],
)
def test_valid_but_different_repeat_is_a_conflict(world: World, kwargs: dict) -> None:  # type: ignore[type-arg]
    _issue_narrow(world)
    params = {"requested_routes": ["10.20.2.0/25"], "ttl_seconds": 600, "bandwidth_mbps": 30}
    params.update(kwargs)
    if not kwargs:  # omitted parameters mean the defaults, which differ from the original
        params = {}
    with pytest.raises(IdempotencyConflictError) as exc:
        world.access.issue_grant(world.scope, spec_for(world), actor="portal", **params)  # type: ignore[arg-type]
    assert exc.value.code == "grant_conflict"


def test_identical_repeat_returns_the_existing_grant(world: World) -> None:
    first = _issue_narrow(world)
    world.clock.advance(10)
    assert _issue_narrow(world) == first
    assert world.keys.calls.count("keys.issue") == 1


def test_bandwidth_zero_is_rejected_not_defaulted(world: World) -> None:
    with pytest.raises(RoutePolicyViolation):
        world.access.issue_grant(world.scope, spec_for(world), actor="portal", bandwidth_mbps=0)


@pytest.mark.parametrize(
    "peer", ["0.0.0.0", "::", "127.0.0.1", "::ffff:1.2.3.4", "224.0.0.1", "nope"]
)
def test_unusable_peer_address_rejected(world: World, peer: str) -> None:
    from cyberrange.domain import DomainValidationError

    grant = world.access.issue_grant(world.scope, spec_for(world), actor="portal")
    with pytest.raises(DomainValidationError):
        world.access.start_session(grant.id, peer_address=peer, mfa_verified=True)


@pytest.mark.parametrize("key", ["two words", "line\nbreak", "", "x" * 401])
def test_key_text_is_single_line(key: str) -> None:
    with pytest.raises(Exception):  # noqa: B017
        GatewaySettings(endpoint="vpn.lab.example:51820", server_public_key=key)
