"""The production RouteMatrixSource: the approved charter is the source of the site-to-site
route matrix; with no approved charter it fails closed and never invents a default."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyberrange.access import RouteEntry, RouteMatrix
from cyberrange.compiler import CompilationError, RouteMatrixSource
from cyberrange.domain import (
    ControlClass,
    FixedClock,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
    TransportProtocol,
)
from cyberrange.inventory import InMemoryInventoryStore, ReservationState
from cyberrange.poc import (
    CharterRouteMatrixSource,
    CharterService,
    InMemoryPocStore,
    SiteToSiteRoute,
    StopAuthority,
)
from cyberrange.policy import ApprovalService, InMemoryApprovalStore, PolicyEngine

from ._world import CREATOR, NETWORK, SECURITY, TENANT, make_charter

_COMPILER_DIR = Path(__file__).resolve().parent.parent / "compiler"
_PKG = "_t23_compiler_world"
if _PKG not in sys.modules:
    _pkg = types.ModuleType(_PKG)
    _pkg.__path__ = [str(_COMPILER_DIR)]  # type: ignore[attr-defined]
    sys.modules[_PKG] = _pkg
s2s = importlib.import_module(f"{_PKG}.s2s")
compiler_conftest = importlib.import_module(f"{_PKG}.conftest")
compiler_topologies = importlib.import_module(f"{_PKG}.topologies")

LINK = "l-s2s"


def learn_matrix():
    """The valid matrix for the deterministic compile environment (what a charter author
    would agree with the partner network team once the range address plan is known)."""
    probe = s2s.FunctionSource()
    env = s2s.make_s2s_env(InMemoryInventoryStore(), source=probe)
    revision = compiler_topologies.approved(s2s.s2s_topology())
    env.compiler.compile(revision, window=compiler_conftest.window(), actor="alice")
    return revision, s2s.matrix_from_request(probe.requests[0])


class Rig:
    """A compile environment whose route-matrix source is the charter source."""

    def __init__(self) -> None:
        self.revision, self.matrix = learn_matrix()
        self.store = InMemoryPocStore()
        clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
        policy = PolicyEngine.default()
        approvals = ApprovalService(
            policy.bundle, InMemoryApprovalStore(), clock=clock, ids=ids, audit=audit
        )
        self.charters = CharterService(
            store=self.store, policy=policy, approvals=approvals, clock=clock, ids=ids, audit=audit
        )
        self.source = CharterRouteMatrixSource(self.charters)
        self.env = s2s.make_s2s_env(InMemoryInventoryStore(), source=self.source)
        self.env.clock.set(clock.now())

    def charter(self, charter_id="poc_000001", *, routes=None, topology="pinned", **kw):
        routes = (
            routes if routes is not None else (SiteToSiteRoute(link_id=LINK, matrix=self.matrix),)
        )
        if charter_id != "poc_000001":
            routes = tuple(
                SiteToSiteRoute(link_id=r.link_id, matrix=r.matrix.evolve(poc_id=charter_id))
                for r in routes
            )
        return make_charter(
            ControlClass.IPS,
            charter_id=charter_id,
            topology=self.revision if topology == "pinned" else None,
            route_matrices=routes,
            stop_authority=StopAuthority(primary="poc-owner"),
            **kw,
        )

    def approve(self, charter) -> None:
        self.charters.create(charter, principal=CREATOR, idempotency_key=f"k-{charter.id}")
        self.charters.submit(charter.id, principal=CREATOR)
        self.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
        self.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)

    def compile(self, **kw):
        return self.env.compiler.compile(
            self.revision, window=compiler_conftest.window(), actor="alice", **kw
        )

    def nothing_held(self) -> bool:
        return (
            self.env.reservations.list(state=ReservationState.HELD) == ()
            and self.env.allocations.list() == ()
        )


def reason(err: pytest.ExceptionInfo[CompilationError]) -> str:
    return err.value.details["reason"]


# ---- through the real compiler ---------------------------------------------------------


def test_it_is_the_compilers_route_matrix_source() -> None:
    assert isinstance(CharterRouteMatrixSource(Rig().charters), RouteMatrixSource)


def test_compile_takes_the_matrix_from_the_approved_charter() -> None:
    rig = Rig()
    charter = rig.charter()
    rig.approve(charter)
    result = rig.compile(idempotency_key="compile-1")
    (tunnel,) = [s for s in result.plan.steps if s.operation == "access.tunnel.create"]
    assert RouteMatrix.parse(tunnel.request.parameters["route_matrix"]) == (
        charter.route_matrices[0].matrix
    )
    # the reservation was bound to the charter the matrix came from
    binding = rig.charters.binding_for(result.plan.reservation_id)
    assert binding is not None and binding.charter_id == charter.id
    assert (
        rig.charters.approved_charter_for_reservation(result.plan.reservation_id).charter == charter
    )
    # a replay returns the same plan, again from the charter
    again = rig.compile(idempotency_key="compile-1")
    assert again.plan.reservation_id == result.plan.reservation_id


def test_compiling_s2s_binds_the_reservation_and_the_guard_then_refuses_it() -> None:
    """T32 item 3 (T29 nit 4): the compile-time binding is a side effect with a consequence:
    a plain (non-POC) caller is refused for that reservation from then on."""
    from cyberrange.poc.session import PocReservationGuard

    rig = Rig()
    guard = PocReservationGuard(charters=rig.charters, store=rig.store)
    rig.approve(rig.charter())
    assert guard.refuses("res_000001") is False  # nothing bound yet
    result = rig.compile()
    reservation_id = result.plan.reservation_id
    assert rig.charters.binding_for(reservation_id) is not None
    assert guard.refuses(reservation_id) is True
    with guard.passage(reservation_id):  # only the POC services' passage is let through
        assert guard.refuses(reservation_id) is False
    assert guard.refuses(reservation_id) is True


def test_compile_without_any_charter_fails_closed_and_leaves_nothing() -> None:
    rig = Rig()
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert err.value.code == "route_matrix_unavailable" and reason(err) == "no_charter_bound"
    assert rig.nothing_held()


def test_compile_with_an_unapproved_or_revoked_charter_fails_closed() -> None:
    rig = Rig()
    charter = rig.charter()
    rig.charters.create(charter, principal=CREATOR, idempotency_key="k")
    with pytest.raises(CompilationError) as err:  # created but never submitted
        rig.compile()
    assert err.value.code == "route_matrix_unavailable" and reason(err) == "no_charter_bound"
    rig.charters.submit(charter.id, principal=CREATOR)
    rig.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    with pytest.raises(CompilationError) as err:  # one of two approvals
        rig.compile()
    assert err.value.code == "route_matrix_unavailable"
    rig.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
    assert rig.compile().plan
    rig.charters.revoke(charter.id, actor=SECURITY, reason="withdrawn")
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert err.value.code == "route_matrix_unavailable"
    assert rig.charters.is_approved(charter.id) is False


def test_a_charter_for_another_topology_never_serves_this_one() -> None:
    rig = Rig()
    other = rig.charter(topology="unpinned")
    rig.approve(other)  # approved, but pins no topology and is bound to no reservation
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert err.value.code == "route_matrix_unavailable" and reason(err) == "no_charter_bound"
    assert rig.nothing_held()


def test_ambiguous_charters_for_one_topology_fail_closed() -> None:
    rig = Rig()
    rig.approve(rig.charter("poc_000001"))
    rig.approve(rig.charter("poc_000002"))
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert reason(err) == "ambiguous_charter"
    assert err.value.details["charters"] == "poc_000001,poc_000002"
    assert rig.nothing_held()


def test_a_link_the_charter_has_no_matrix_for_gets_no_default() -> None:
    rig = Rig()
    rig.approve(rig.charter(routes=(SiteToSiteRoute(link_id="other-link", matrix=rig.matrix),)))
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert err.value.code == "route_matrix_unavailable" and reason(err) == "no_matrix_for_link"
    assert rig.nothing_held()


def test_the_compiler_still_validates_the_charters_matrix_in_full() -> None:
    rig = Rig()
    wide = rig.matrix.evolve(
        entries=(
            RouteEntry(
                source_prefix="0.0.0.0/0",
                destination_prefix=rig.matrix.entries[0].destination_prefix,
                protocol=TransportProtocol.TCP,
                ports=(443,),
                bandwidth_mbps=50,
                rate_limit_pps=10_000,
            ),
        )
    )
    rig.approve(rig.charter(routes=(SiteToSiteRoute(link_id=LINK, matrix=wide),)))
    with pytest.raises(CompilationError) as err:
        rig.compile()
    assert err.value.code == "route_matrix_invalid"  # the source does not launder a bad matrix
    assert rig.nothing_held()


# ---- unit: explicit binding, tenant, error shape -----------------------------------------


def stub_request(reservation_id="res_000042", tenant=TENANT, revision_id=None, link=LINK):
    return SimpleNamespace(
        reservation=SimpleNamespace(
            reservation=SimpleNamespace(id=reservation_id, topology_revision_id=revision_id),
            tenant=tenant,
        ),
        link=SimpleNamespace(id=link),
    )


def test_a_reservation_bound_explicitly_uses_its_charter_even_without_a_topology_pin() -> None:
    rig = Rig()
    charter = rig.charter(topology="unpinned")
    rig.approve(charter)
    rig.charters.bind_reservation(charter.id, "res_000042", actor=CREATOR)
    assert rig.source.matrix_for(stub_request()) == charter.route_matrices[0].matrix
    with pytest.raises(CompilationError) as err:
        rig.source.matrix_for(stub_request(link="x"))
    assert reason(err) == "no_matrix_for_link"
    with pytest.raises(CompilationError) as err:  # another reservation is not bound
        rig.source.matrix_for(stub_request(reservation_id="res_000043"))
    assert reason(err) == "no_charter_bound"
    with pytest.raises(CompilationError) as err:  # the reservation's tenant is not the charter's
        rig.source.matrix_for(stub_request(tenant="tenant-b"))
    assert reason(err) == "charter_tenant_mismatch"
    rig.charters.revoke(charter.id, actor=NETWORK, reason="withdrawn")
    with pytest.raises(CompilationError) as err:
        rig.source.matrix_for(stub_request())
    assert err.value.code == "route_matrix_unavailable"
    assert reason(err) == "charter_not_approved"


def test_a_changed_charter_binding_is_never_followed_silently() -> None:
    rig = Rig()
    first = rig.charter(topology="unpinned")
    rig.approve(first)
    rig.charters.bind_reservation(first.id, "res_000042", actor=CREATOR)
    # a revised charter has a new id and its own approval; the reservation stays on `first`
    revised = rig.charter("poc_000002", topology="unpinned", title="revised")
    rig.approve(revised)
    assert rig.source.matrix_for(stub_request()) == first.route_matrices[0].matrix


def test_auto_bind_only_serves_reservations_inside_the_charter_window() -> None:
    from datetime import timedelta

    from cyberrange.domain import TimeWindow

    rig = Rig()
    base = rig.matrix.window.start - timedelta(minutes=10)  # the compile window starts here
    narrow = TimeWindow(
        start=base + timedelta(minutes=5), end=base + timedelta(hours=3, minutes=30)
    )
    assert narrow.covers(rig.matrix.window)
    rig.approve(rig.charter(window=narrow))
    with pytest.raises(CompilationError) as err:  # the reservation (4 h) is wider than the charter
        rig.compile()
    assert err.value.code == "route_matrix_unavailable" and reason(err) == "no_charter_bound"
    assert rig.nothing_held()
