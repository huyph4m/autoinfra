"""Operations dashboard HTTP routes: summary, tenant scoping, SSE stream, and guards (T59)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import PeerSpec, SimulatedGateway
from cyberrange.domain import DEFAULT_EPOCH

from ..core.harness import (
    OTHER_TENANT,
    TENANT,
    Person,
    SessionApp,
)


def parse_sse(text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for chunk in text.split("\n\n"):
        lines = [line for line in chunk.splitlines() if line]
        if not lines or lines[0].startswith("retry:"):
            continue
        frame: dict[str, Any] = {}
        for line in lines:
            key, _, val = line.partition(": ")
            frame[key] = json.loads(val) if key == "data" else val
        frames.append(frame)
    return frames


def create_approved_scenario(app: SessionApp, who: Person, title: str = "HTTP Lab") -> str:
    inst = app.post("/catalog/templates/inline-dut/instantiate", who, {"variables": {}})
    assert inst.status_code == 200, inst.text
    created = app.post("/scenarios", who, {"title": title, "topology": inst.json()["topology"]})
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert app.post(f"/scenarios/{sid}/submit", who, {}).status_code == 200
    assert app.post(f"/scenarios/{sid}/approve", who, {}).status_code == 200
    return sid


def launch_over_http(
    app: SessionApp, who: Person, scenario_id: str, *, start_offset_hours: int = 0
) -> dict[str, Any]:
    start = app.clock.now() + timedelta(hours=start_offset_hours)
    end = start + timedelta(hours=4)
    resp = app.post(
        "/instances",
        who,
        {
            "scenario_id": scenario_id,
            "window": {"start": start.isoformat(), "end": end.isoformat()},
        },
    )
    assert resp.status_code == 202, resp.text
    return resp.json()["instance"]


def test_summary_and_stream_over_http_across_tenants_and_lifecycle(
    sapp: SessionApp,
    root: Person,
) -> None:
    admin_a = sapp.invite(root, "admina", "tenant_admin", "range_operator", "auditor")
    author_a = sapp.invite(root, "authora", "template_owner", "trainer")
    viewer_a = sapp.invite(root, "viewera", "viewer")
    admin_b = sapp.invite(
        root,
        "adminb",
        "tenant_admin",
        "template_owner",
        "trainer",
        "auditor",
        tenants=[OTHER_TENANT],
        scope="platform",
    )

    # Create scenarios in both tenants.
    scn_a = create_approved_scenario(sapp, author_a, title="ACME Range")
    scn_b = create_approved_scenario(sapp, admin_b, title="Globex Range")

    # Record stream cursor before instance lifecycle in ACME.
    init_resp = sapp.get("/dashboard", admin_a)
    assert init_resp.status_code == 200, init_resp.text
    seq0 = init_resp.json()["last_seq"]

    # Launch an instance in ACME and an instance in GLOBEX (non-overlapping windows on shared DUT).
    inst_a = launch_over_http(sapp, author_a, scn_a, start_offset_hours=0)
    inst_b = launch_over_http(sapp, admin_b, scn_b, start_offset_hours=6)
    iid_a, res_a = inst_a["id"], inst_a["reservation_id"]

    # Attach one connected VPN session in ACME.
    gw = sapp.services.vpn_gateway
    assert isinstance(gw, SimulatedGateway)
    scope = sample_scope(res_a, tenant=TENANT, identities=("authora",)).evolve(
        tenant_prefixes={TENANT: ("10.20.0.0/16",)},
        client_pool="10.250.0.0/28",
    )
    grant = sapp.services.access.issue_grant(scope, scope.requested_grants[0], actor=root.login)
    gw.add_peer(
        PeerSpec(
            public_key=grant.public_key,
            client_address=grant.client_address,
            routes=grant.route_prefixes,
            label=f"cyberrange:{TENANT}:{res_a}:authora",
        )
    )
    gw.handshake(grant.public_key, since=sapp.clock.now())

    # Stream after launch for ACME has 1 coalesced instance update for iid_a (never inst_b).
    stream_launch = sapp.get("/dashboard/stream", admin_a, params={"after": seq0})
    assert stream_launch.status_code == 200
    assert stream_launch.headers["content-type"].startswith("text/event-stream")
    frames_launch = parse_sse(stream_launch.text)
    inst_frames = [f for f in frames_launch if f["event"] == "instance"]
    assert len(inst_frames) == 1
    assert inst_frames[0]["data"]["action"] == "instance.provision"
    assert inst_frames[0]["data"]["subject_id"] == iid_a
    last_id = frames_launch[-1]["id"]

    # Verify ACME tenant summary is strictly isolated to ACME.
    sum_a = sapp.get("/dashboard", admin_a).json()
    assert sum_a["scope"] == {
        "mode": "tenant",
        "tenant": TENANT,
        "available_tenants": [TENANT],
    }
    assert sum_a["scenarios"]["total"] == 1
    assert sum_a["instances"]["total"] == 1 and sum_a["instances"]["running"] == 1
    assert sum_a["vpn"]["total"] == 1 and sum_a["vpn"]["connected"] == 1
    assert sum_a["vpn"]["items"][0]["instance_id"] == iid_a
    assert sum_a["vpn"]["items"][0]["user"] == "authora"
    assert sum_a["active_users"]["total"] >= 3
    assert all(u["tenants"] == [TENANT] for u in sum_a["active_users"]["items"])
    assert sum_a["capacity_and_quota"]["sites"] == []
    assert [t["tenant"] for t in sum_a["capacity_and_quota"]["tenants"]] == [TENANT]
    assert sum_a["recent_activity"]["may_view"] is True
    assert all(ev["tenant"] == TENANT for ev in sum_a["recent_activity"]["items"])

    # Viewer without audit.view receives may_view=False and empty activity list.
    sum_viewer = sapp.get("/dashboard", viewer_a).json()
    assert sum_viewer["recent_activity"] == {"may_view": False, "total": 0, "items": []}

    # Platform admin sees all tenants + site capacity, and can filter with ?tenant=globex.
    sum_plat = sapp.get("/dashboard", root).json()
    assert sum_plat["scope"]["mode"] == "platform"
    assert set(sum_plat["scope"]["available_tenants"]) == {TENANT, OTHER_TENANT}
    assert sum_plat["scenarios"]["total"] == 2
    assert sum_plat["instances"]["total"] == 2
    assert len(sum_plat["capacity_and_quota"]["sites"]) >= 1

    sum_globex = sapp.get("/dashboard", root, params={"tenant": OTHER_TENANT}).json()
    assert sum_globex["scope"]["mode"] == "tenant"
    assert sum_globex["scope"]["tenant"] == OTHER_TENANT
    assert sum_globex["scenarios"]["total"] == 1
    assert sum_globex["instances"]["total"] == 1
    assert [t["tenant"] for t in sum_globex["capacity_and_quota"]["tenants"]] == [OTHER_TENANT]
    assert sum_globex["capacity_and_quota"]["sites"] == []
    assert inst_b["id"]

    # Suspend then teardown iid_a over HTTP; verify Last-Event-ID resumption yields 1 event each.
    sapp.clock.set(DEFAULT_EPOCH + timedelta(minutes=10))
    susp = sapp.post(f"/instances/{iid_a}/suspend", author_a)
    assert susp.status_code == 202, susp.text
    assert sapp.get("/dashboard", admin_a).json()["instances"]["suspended"] == 1

    resumed_susp = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": str(last_id)})
    susp_frames = parse_sse(resumed_susp.text)
    assert len(susp_frames) == 1
    assert susp_frames[0]["data"]["action"] == "instance.suspend"
    last_id = susp_frames[0]["id"]

    td = sapp.post(f"/instances/{iid_a}/teardown", author_a, {})
    assert td.status_code == 202, td.text
    after_td = sapp.get("/dashboard", admin_a).json()["instances"]
    assert after_td["total"] == 0 and after_td["archived"] == 1

    resumed_td = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": str(last_id)})
    td_frames = parse_sse(resumed_td.text)
    assert len(td_frames) == 1
    assert td_frames[0]["data"]["action"] == "instance.teardown"

    # Responses never expose WireGuard keys, private key refs, or client addresses.
    combined = init_resp.text + stream_launch.text + sapp.get("/dashboard", root).text
    for secret in (grant.public_key, grant.private_key_ref, grant.client_address, "secret://"):
        assert secret not in combined


def test_authentication_authorization_and_parameter_validation(
    sapp: SessionApp,
    root: Person,
) -> None:
    trainee = sapp.invite(root, "trainee1", "trainee")
    admin_a = sapp.invite(root, "admin1", "tenant_admin")

    # Unauthenticated -> 401
    assert sapp.get("/dashboard").status_code == 401
    assert sapp.get("/dashboard/stream").status_code == 401

    # Role without dashboard.view -> 403 policy_denied
    for path in ("/dashboard", "/dashboard/stream"):
        denied = sapp.get(path, trainee)
        assert denied.status_code == 403
        assert denied.json()["code"] == "policy_denied"

    # Non-platform-admin filtering another tenant -> 403 tenant_scope_violation
    for path in ("/dashboard", "/dashboard/stream"):
        cross = sapp.get(path, admin_a, params={"tenant": OTHER_TENANT})
        assert cross.status_code == 403
        assert cross.json()["code"] == "tenant_scope_violation"

    # Same-tenant explicit filter by non-admin is accepted and scoped to own tenant.
    own = sapp.get("/dashboard", admin_a, params={"tenant": TENANT})
    assert own.status_code == 200 and own.json()["scope"]["tenant"] == TENANT

    # Unknown query parameters -> 422 unknown_parameter
    bad_q1 = sapp.get("/dashboard", admin_a, params={"bogus": "1"})
    assert bad_q1.status_code == 422 and bad_q1.json()["code"] == "unknown_parameter"
    bad_q2 = sapp.get("/dashboard/stream", admin_a, params={"extra": "x"})
    assert bad_q2.status_code == 422 and bad_q2.json()["code"] == "unknown_parameter"

    # Malformed Last-Event-ID -> 422 last_event_id_invalid
    bad_hdr = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": "not-an-int"})
    assert bad_hdr.status_code == 422 and bad_hdr.json()["code"] == "last_event_id_invalid"

    # Invalid tenant format on platform admin -> 422
    bad_tenant = sapp.get("/dashboard", root, params={"tenant": "BAD TENANT!"})
    assert bad_tenant.status_code == 422
