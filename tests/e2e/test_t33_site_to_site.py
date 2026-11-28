"""T33 item 2, plan 10.5: overlapping address space, MTU and NAT are checked before a
site-to-site tunnel exists.

Same composition as ``test_scenario5_site_to_site`` (its fixture and helpers are reused). A
remote source prefix that collides with the range's or any tenant's space is refused unless a
usable source-NAT design covers it; a NAT design that itself collides, shrinks the prefix or
lands in range space is refused; an MTU outside the tunnel's usable range is refused. A
refused matrix creates nothing (no tunnel, no dataplane call) and is audited with every
finding, and the range tears down clean afterwards.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.access import RouteMatrix
from cyberrange.domain import CyberRangeError, RangeState

from . import test_scenario5_site_to_site as scenario5
from .test_scenario5_site_to_site import (
    BASE,
    STOP_AUTHORITY,
    Poc5,
    assert_poc_clean,
    provision_only,
)

s5_poc = scenario5.poc  # the scenario 5 composition, reused as a fixture


@pytest.fixture
def poc(s5_poc: Poc5) -> Poc5:
    return s5_poc


def _setup(poc: Poc5) -> tuple[Any, Any, Any, RouteMatrix]:
    topology, compiled, provisioned = provision_only(poc)
    rid = compiled.plan.reservation_id
    poc.clock.set(BASE + timedelta(minutes=15))
    scope = poc.space.scope(rid, topology, client_pool="10.250.0.0/28")
    step = next(s for s in compiled.plan.steps if s.operation == "access.tunnel.create")
    good = RouteMatrix.parse(step.request.parameters["route_matrix"])
    return scope, rid, provisioned, good


def _findings(poc: Poc5) -> list[str]:
    out: list[str] = []
    for record in poc.audit.query(action="access.violation"):
        out += list(record.event.details.get("findings", []))
    return out


def _with(good: RouteMatrix, *, entry: dict[str, Any] | None = None, **top: Any) -> RouteMatrix:
    data = good.to_data()
    if entry is not None:
        data["entries"] = [{**data["entries"][0], **entry}]
    return RouteMatrix.parse({**data, **top})


def test_overlapping_address_space_is_refused_unless_a_usable_nat_covers_it(poc: Poc5) -> None:
    scope, rid, provisioned, good = _setup(poc)
    range_side = good.entries[0].destination_prefix  # the range's own protected prefix
    clash = _with(good, entry={"source_prefix": range_side})

    with pytest.raises(CyberRangeError) as refused:
        poc.s2s.create_tunnel(scope, clash, actor=STOP_AUTHORITY)
    assert getattr(refused.value, "code", None)
    assert "matrix.overlap_unhandled" in _findings(poc)
    assert not [c for c in poc.backend.calls if c.startswith("dataplane.")]

    # a NAT design that lands in range space does not cover the overlap (and is itself bad)
    bad = _with(
        good,
        entry={"source_prefix": range_side},
        nat=[{"original": range_side, "translated": range_side}],
    )
    before = len(_findings(poc))
    with pytest.raises(CyberRangeError):
        poc.s2s.create_tunnel(scope, bad, actor=STOP_AUTHORITY)
    new = _findings(poc)[before:]
    assert "matrix.nat_invalid" in new and "matrix.overlap_unhandled" in new

    # a translated prefix that is smaller than the original is refused too
    shrunk = _with(
        good,
        entry={"source_prefix": range_side},
        nat=[{"original": range_side, "translated": "198.51.100.64/30"}],
    )
    with pytest.raises(CyberRangeError):
        poc.s2s.create_tunnel(scope, shrunk, actor=STOP_AUTHORITY)
    assert "matrix.nat_invalid" in _findings(poc)[before:]
    assert not [c for c in poc.backend.calls if c.startswith("dataplane.")]

    # with a usable, covering source NAT the same overlap is accepted
    translated = "198.51.100.64/28"
    covered = _with(
        good,
        entry={"source_prefix": range_side},
        nat=[{"original": range_side, "translated": translated}],
    )
    tunnel = poc.s2s.create_tunnel(scope, covered, actor=STOP_AUTHORITY)
    assert tunnel.matrix.nat[0].translated == translated
    assert poc.lifecycle.teardown(provisioned.range.id, actor="operator").state is (
        RangeState.ARCHIVED
    )
    assert_poc_clean(poc, rid, tunnel.id)


@pytest.mark.parametrize("mtu", [576, 1000, 1279])
def test_an_unusable_tunnel_mtu_is_refused_and_creates_nothing(poc: Poc5, mtu: int) -> None:
    scope, rid, provisioned, good = _setup(poc)
    with pytest.raises(CyberRangeError) as refused:
        poc.s2s.create_tunnel(scope, _with(good, mtu=mtu), actor=STOP_AUTHORITY)
    assert getattr(refused.value, "code", None)
    assert "matrix.mtu_invalid" in _findings(poc)
    assert not [c for c in poc.backend.calls if c.startswith("dataplane.")]
    # the lowest usable MTU is accepted
    tunnel = poc.s2s.create_tunnel(scope, _with(good, mtu=1280), actor=STOP_AUTHORITY)
    assert poc.lifecycle.teardown(provisioned.range.id, actor="operator").state is (
        RangeState.ARCHIVED
    )
    assert_poc_clean(poc, rid, tunnel.id)
