"""T32 item 3 (T29 nit 5): a live-fire run's requester is its stop authority and must be named
in the charter. Checked through the HTTP route, with nothing created on refusal."""

from __future__ import annotations

from datetime import timedelta

from cyberrange.access import DnsMode, DnsPolicy, RouteEntry, RouteMatrix
from cyberrange.domain import (
    DEFAULT_EPOCH,
    SafetyClass,
    TimeWindow,
    TransportProtocol,
    VpnProtocol,
)
from cyberrange.poc import SiteToSiteRoute, StopAuthority

from .conftest import OPERATOR, TRAINER, Env
from .poc_world import open_session, request_run


def _matrix() -> RouteMatrix:
    window = TimeWindow(start=DEFAULT_EPOCH, end=DEFAULT_EPOCH + timedelta(days=2))
    return RouteMatrix(
        poc_id="poc_000001",
        tenant="tenant-a",
        protocol=VpnProtocol.WIREGUARD,
        entries=(
            RouteEntry(
                source_prefix="198.51.100.0/28",
                destination_prefix="10.10.0.0/28",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                bandwidth_mbps=50,
                rate_limit_pps=10_000,
            ),
        ),
        dns=DnsPolicy(mode=DnsMode.NONE),
        mtu=1380,
        owner="range-team",
        remote_owner="partner-team",
        window=window,
        expires_at=window.end,
        stop_authority=("stop-lead",),
    )


def _live_fire_plan(env: Env, plan_id: str) -> str:
    stored = env.services.api_store.get_stimulus_plan(plan_id)
    assert stored is not None
    live_fire = stored[0].evolve(id="spl_888888", safety_class=SafetyClass.LIVE_FIRE_POC)
    env.services.api_store.put_stimulus_plan(live_fire, reservation_id=stored[1])
    return live_fire.id


def test_a_live_fire_run_by_a_requester_the_charter_does_not_name_is_refused(env: Env) -> None:
    w = open_session(
        env,
        safety_mode=SafetyClass.LIVE_FIRE_POC,
        stop_authority=StopAuthority(primary="stop-lead", deputies=(OPERATOR.id,)),
        active_operator=OPERATOR.id,
        route_matrices=(SiteToSiteRoute(link_id="l-s2s", matrix=_matrix()),),
    )
    assert TRAINER.id not in ("stop-lead", OPERATOR.id)
    plan_id = _live_fire_plan(env, w.plan_id)
    refused = request_run(w, TRAINER, plan_id=plan_id)
    assert refused.status_code == 403, refused.text
    assert refused.json()["code"] == "stop_authority_mismatch"
    assert w.api.get("/runs", OPERATOR).json()["count"] == 0
    assert env.services.controller.list_runs() == ()
