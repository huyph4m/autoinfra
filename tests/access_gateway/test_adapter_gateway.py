"""Criteria 2 (T08 behaviours), 3 and 6: peers on the simulated gateway, read back directly."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.adapters import InMemoryReceiptStore, ReceiptStatus
from cyberrange.domain import DEFAULT_EPOCH

from .harness import MARKER, POOL, RES_A, RES_B, Rig, build, grant_request, req

ALICE = ("10.20.1.10/32", "10.20.2.0/24")


def issue(rig: Rig, name: str = "alice", routes: tuple[str, ...] = ALICE, res: str = RES_A):
    receipt = rig.adapter.execute(rig.ctx(res), grant_request(name, routes))
    assert receipt.ok, receipt.error
    return receipt


def record(rig: Rig, name: str, res: str = RES_A):
    return rig.provider.by_name(res, name, ("grant",))


def test_grant_adds_exactly_one_peer_with_exactly_the_grants_routes() -> None:
    rig = build()
    issue(rig, "alice")
    peers = rig.gateway.snapshot()
    assert len(peers) == 1
    (peer,) = peers
    row = record(rig, "alice")
    assert row is not None
    assert peer.public_key == row.attributes["public_key"]
    assert peer.routes == tuple(sorted(ALICE))
    assert peer.managed and peer.label == f"cyberrange:lab-1:{RES_A}:alice"
    assert peer.client_address == "10.250.0.1/32"  # one host from the connection's pool
    assert "0.0.0.0/0" not in peer.routes
    issue(rig, "bob", ("10.20.1.10/32",))
    assert len(rig.gateway.snapshot()) == 2
    bob = next(p for p in rig.gateway.snapshot() if p.label.endswith(":bob"))
    assert bob.routes == ("10.20.1.10/32",) and bob.client_address == "10.250.0.2/32"


def test_repeating_a_grant_never_adds_a_second_peer() -> None:
    rig = build()
    first = issue(rig)
    again = rig.adapter.execute(rig.ctx(), grant_request("alice"))
    assert again.ok and len(rig.gateway.snapshot()) == 1
    assert first.request_hash == again.request_hash
    other_key = rig.adapter.execute(rig.ctx(), grant_request("alice", key="other-key"))
    assert other_key.error_code == "resource_conflict" and len(rig.gateway.snapshot()) == 1


def test_replay_restores_a_missing_peer_but_never_re_enables_a_stopped_grant() -> None:
    rig = build()
    issue(rig)
    (peer,) = rig.gateway.snapshot()
    rig.gateway.remove_peer(peer.public_key)  # lost on the gateway while the grant is live
    rig.adapter.receipt_store = InMemoryReceiptStore()  # a restarted worker: no cached receipt
    assert rig.adapter.execute(rig.ctx(), grant_request("alice")).ok
    assert [p.public_key for p in rig.gateway.snapshot()] == [peer.public_key]
    assert rig.adapter.stop(rig.ctx(), "stop-1").ok and rig.gateway.snapshot() == ()
    rig.adapter.receipt_store = InMemoryReceiptStore()
    assert rig.adapter.execute(rig.ctx(), grant_request("alice")).ok
    assert rig.gateway.snapshot() == ()  # emergency disconnect is not undone by a replay


def test_revoke_removes_the_peer_then_the_record_and_keys() -> None:
    rig = build()
    issue(rig, "alice")
    issue(rig, "bob", ("10.20.1.10/32",))
    rig.keys.calls.clear()
    receipt = rig.adapter.execute(rig.ctx(), req("access.grant.revoke", "r.alice", "alice"))
    assert receipt.ok
    assert [p.label.rsplit(":", 1)[1] for p in rig.gateway.snapshot()] == ["bob"]
    assert record(rig, "alice") is None and record(rig, "bob") is not None
    assert rig.keys.calls[0].startswith("keys.revoke")  # keys after the peer, record, then destroy


def test_revoke_cuts_access_before_any_record_or_key_is_touched() -> None:
    rig = build()
    issue(rig)
    rig.keys.calls.clear()
    rig.gateway.fail_next("remove_peer")
    receipt = rig.adapter.execute(rig.ctx(), req("access.grant.revoke", "r.alice", "alice"))
    assert receipt.status is ReceiptStatus.FAILED and receipt.error_code == "gateway_unreachable"
    assert record(rig, "alice") is not None and len(rig.gateway.snapshot()) == 1
    assert rig.keys.calls == []  # nothing was revoked behind a live peer
    retry = rig.adapter.execute(rig.ctx(), req("access.grant.revoke", "r.alice", "alice"))
    assert retry.ok and rig.gateway.snapshot() == () and record(rig, "alice") is None


def test_expiry_removes_the_peer() -> None:
    rig = build()
    issue(rig)
    assert rig.adapter.sweep_expired(rig.ctx()) == ()  # not yet due
    rig.clock.advance(timedelta(hours=3).total_seconds())
    ctx = rig.ctx(issued_at=rig.clock.now(), expires_at=rig.clock.now() + timedelta(hours=1))
    assert rig.adapter.sweep_expired(ctx) == ("alice",)
    assert rig.gateway.snapshot() == ()
    row = record(rig, "alice")
    assert row is not None and not row.running and row.attributes["expired"] is True
    assert any(e.event.action == "access.grant.expire" for e in _events(rig))


def _events(rig: Rig):
    return [type("E", (), {"event": e}) for e in rig.audit.events]


def test_emergency_disconnect_removes_every_peer_of_the_reservation_only() -> None:
    rig = build()
    issue(rig, "alice")
    issue(rig, "bob", ("10.20.1.10/32",))
    issue(rig, "carol", ("10.20.1.10/32",), res=RES_B)
    rig.gateway.plant_foreign_peer("FOREIGN-KEY-1", "10.250.0.9/32")
    stop = rig.adapter.stop(rig.ctx(), "emergency-1")
    assert stop.ok
    left = {p.public_key: p for p in rig.gateway.snapshot()}
    labels = sorted(p.label for p in left.values())
    assert labels == [f"cyberrange:lab-1:{RES_B}:carol", "hand-made"]
    assert "FOREIGN-KEY-1" in left
    assert all(not r.running for r in rig.provider.inventory(RES_A))  # records stay, disabled
    assert len(rig.provider.inventory(RES_A)) == 2
    assert rig.adapter.stop(rig.ctx(), "emergency-2").ok  # idempotent


def test_session_disconnect_removes_one_peer_and_can_quarantine() -> None:
    rig = build()
    issue(rig, "alice")
    issue(rig, "bob", ("10.20.1.10/32",))
    receipt = rig.adapter.execute(
        rig.ctx(), req("access.session.disconnect", "d.alice", "alice", quarantine=True)
    )
    assert receipt.ok
    assert [p.label.rsplit(":", 1)[1] for p in rig.gateway.snapshot()] == ["bob"]
    row = record(rig, "alice")
    assert row is not None and row.attributes["quarantined"] is True and not row.running


def test_cleanup_removes_every_peer_of_the_reservation() -> None:
    rig = build()
    issue(rig, "alice")
    issue(rig, "bob", ("10.20.1.10/32",))
    issue(rig, "carol", ("10.20.1.10/32",), res=RES_B)
    assert rig.adapter.cleanup(rig.ctx(), "clean-1").ok
    assert [p.label.rsplit(":", 1)[1] for p in rig.gateway.snapshot()] == ["carol"]
    assert rig.provider.inventory(RES_A) == ()


@pytest.mark.parametrize("route", ["0.0.0.0/0", "10.99.0.5/32", "10.30.1.1/32", "10.20.0.0/16"])
def test_forbidden_routes_reach_neither_keys_nor_gateway(route: str) -> None:
    rig = build()
    receipt = rig.adapter.execute(rig.ctx(), grant_request("alice", (route,)))
    assert receipt.error_code == "route_policy_violation"
    assert rig.keys.calls == [] and rig.provider.inventory(RES_A) == ()
    assert rig.gateway.snapshot() == () and "add_peer" not in rig.gateway.calls


def test_routes_outside_the_range_space_and_non_wireguard_are_refused() -> None:
    rig = build()
    assert rig.adapter.execute(rig.ctx(), grant_request("a", ("8.8.8.8/32",))).error_code == (
        "route_policy_violation"
    )
    bad = rig.adapter.execute(
        rig.ctx(),
        grant_request("alice").evolve(
            parameters={**grant_request("alice").parameters, "protocol": "openvpn"}
        ),
    )
    assert bad.error_code == "invalid_parameters" and rig.gateway.snapshot() == ()


def test_unsupported_operations_are_refused() -> None:
    rig = build()
    issue(rig)
    for op, params in (
        ("access.route.assign", {"grant": "alice", "prefix": "10.20.1.10/32"}),
        ("access.dns.publish", {"record": "a.lab", "address": "10.20.1.10"}),
        ("access.tunnel.delete", {}),
    ):
        receipt = rig.adapter.execute(rig.ctx(), req(op, f"u.{op}", "alice", **params))
        assert receipt.status is ReceiptStatus.REJECTED
        assert receipt.error_code == "unsupported_operation"


def test_a_foreign_peer_with_the_same_key_is_a_conflict_and_is_untouched() -> None:
    rig = build()
    key = "FAKE-PUBLIC-KEY-0001"  # the key the fake provider issues first
    rig.gateway.plant_foreign_peer(key, "10.250.0.7/32", ("10.20.9.0/24",))
    receipt = rig.adapter.execute(rig.ctx(), grant_request("alice"))
    assert receipt.error_code == "gateway_peer_conflict"
    (peer,) = rig.gateway.snapshot()
    assert not peer.managed and peer.routes == ("10.20.9.0/24",)


def test_revoke_refuses_to_remove_a_peer_the_platform_did_not_create() -> None:
    rig = build()
    issue(rig)
    (peer,) = rig.gateway.snapshot()
    rig.gateway.remove_peer(peer.public_key)
    rig.gateway.plant_foreign_peer(peer.public_key, "10.250.0.1/32", peer.routes, peer.label)
    receipt = rig.adapter.execute(rig.ctx(), req("access.grant.revoke", "r.alice", "alice"))
    assert receipt.error_code == "gateway_peer_not_managed"
    assert len(rig.gateway.snapshot()) == 1 and record(rig, "alice") is not None


def test_client_pool_is_required_and_exhaustion_is_refused() -> None:
    rig = build(pool=None)
    assert rig.adapter.execute(rig.ctx(), grant_request("alice")).error_code == (
        "gateway_client_pool_missing"
    )
    tiny = build(pool="10.250.0.0/30")  # two usable hosts
    issue(tiny, "a")
    issue(tiny, "b", ("10.20.1.10/32",))
    full = tiny.adapter.execute(tiny.ctx(), grant_request("c", ("10.20.1.10/32",)))
    assert full.error_code == "gateway_client_pool_exhausted"
    assert POOL  # the default pool used elsewhere


def test_addresses_of_foreign_peers_are_never_reused() -> None:
    rig = build()
    rig.gateway.plant_foreign_peer("FOREIGN-KEY-1", "10.250.0.1/32")
    issue(rig)
    (peer,) = [p for p in rig.gateway.snapshot() if p.managed]
    assert peer.client_address == "10.250.0.2/32"


def test_the_gateway_is_reached_only_through_the_context_connection() -> None:
    rig = build()
    bare = rig.ctx(connections={})
    receipt = rig.adapter.execute(bare, grant_request("alice"))
    assert (
        receipt.status is ReceiptStatus.REJECTED and receipt.error_code == "connection_ref_missing"
    )
    assert rig.built == [] and rig.gateway.calls == []
    issue(rig)
    assert set(rig.built) == {"con_000001"} and rig.resolved
    assert all(tenant == "tenant-a" for _c, tenant, _n in rig.resolved)
    # new launches are resolved as such; teardown is not a new launch
    assert rig.resolved[0][2] is True
    rig.adapter.execute(rig.ctx(), req("access.grant.revoke", "r", "alice"))
    assert rig.resolved[-1][2] is False


def test_no_credential_or_key_leaks_into_receipts_events_errors_or_gateway_calls() -> None:
    rig = build()
    outputs: list[str] = []
    for request in (
        grant_request("alice"),
        grant_request("alice", ("8.8.8.8/32",), key="bad"),
        req("access.session.disconnect", "d", "alice"),
        req("access.grant.revoke", "r", "alice"),
    ):
        outputs.append(repr(rig.adapter.execute(rig.ctx(), request)))
    rig.gateway.fail_next("add_peer")
    outputs.append(repr(rig.adapter.execute(rig.ctx(), grant_request("bob", ("10.20.1.10/32",)))))
    outputs += [repr(e) for e in rig.audit.events]
    outputs += rig.gateway.calls
    outputs += [repr(r) for r in rig.provider.inventory()]
    outputs.append(repr(rig.adapter.probe()))
    blob = "\n".join(outputs)
    assert MARKER not in blob and "PrivateKey" not in blob and "gw.lab.invalid" not in blob
    # private keys are referenced, never held: the only key text on the record is public
    for row in rig.provider.inventory():
        assert str(row.attributes.get("key_ref", "secret://")).startswith("secret://")


def test_gateway_failures_become_structured_receipts() -> None:
    rig = build()
    rig.gateway.fail_next("list_peers")
    receipt = rig.adapter.execute(rig.ctx(), grant_request("alice"))
    assert receipt.status is ReceiptStatus.FAILED and receipt.error_code == "gateway_unreachable"
    assert rig.provider.inventory(RES_A) == () and rig.keys.calls == []
    rig.gateway.fail_next("add_peer")
    receipt = rig.adapter.execute(rig.ctx(), grant_request("alice"))
    assert receipt.status is ReceiptStatus.FAILED
    # the record exists so a retry with the same key completes it
    assert rig.adapter.execute(rig.ctx(), grant_request("alice")).ok
    assert len(rig.gateway.snapshot()) == 1


def test_probe_reports_gateway_health_with_stable_reasons() -> None:
    from cyberrange.access_gateway import GatewayError
    from cyberrange.adapters import ProbeTarget
    from cyberrange.adapters.connection import ProbeReason

    from .harness import REF, target_for

    rig = build()
    target: ProbeTarget = target_for(REF)
    assert rig.adapter.probe(target).reason == "ok"
    rig.gateway.fail_next("health")
    assert rig.adapter.probe(target).reason == ProbeReason.UNREACHABLE.value
    rig.gateway.set_healthy(False)
    assert rig.adapter.probe(target).reason == ProbeReason.UNHEALTHY.value
    rig.gateway.set_healthy(True)
    insecure = ProbeTarget(ref=REF, endpoint="gw.lab.invalid:8443", tls_verify=False)
    result = rig.adapter.probe(insecure)
    assert result.reason == "tls_verification_disabled" and result.status.value == "degraded"
    assert GatewayError  # imported for the error classes the probe maps
    assert DEFAULT_EPOCH
