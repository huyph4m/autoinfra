"""Provisioning a charter-bound reservation is refused outside the POC provisioner (T29)."""

from __future__ import annotations

import pytest

from cyberrange.domain import AuditOutcome, PocSessionRequiredError, RangeState

from .conftest import Backend
from .topologies import approved, pair_topology


class FakeGuard:
    def __init__(self, bound: set[str]) -> None:
        self.bound = bound
        self.passage: set[str] = set()

    def refuses(self, reservation_id: str) -> bool:
        return reservation_id in self.bound and reservation_id not in self.passage


def test_a_charter_bound_reservation_is_not_provisioned_directly(backend: Backend) -> None:
    guard = FakeGuard(set())
    world = backend.world(poc_guard=guard)
    plan = world.compile(approved(pair_topology())).plan
    guard.bound.add(plan.reservation_id)

    with pytest.raises(PocSessionRequiredError) as raised:
        world.lifecycle.provision(plan, actor="operator")

    assert raised.value.code == "poc_session_required"
    assert world.provider().inventory(plan.reservation_id) == ()  # nothing was built
    denied = [
        e
        for e in world.audit.events
        if e.action == "range.provision" and e.outcome is AuditOutcome.DENIED
    ]
    assert len(denied) == 1 and denied[0].subject_id == plan.reservation_id
    assert denied[0].details["reason"] == "poc_session_required"


def test_the_poc_provisioner_passage_and_unbound_reservations_provision(
    backend: Backend,
) -> None:
    guard = FakeGuard(set())
    world = backend.world(poc_guard=guard)
    plan = world.compile(approved(pair_topology())).plan
    # not bound: the plain path works
    unbound = world.lifecycle.provision(plan, actor="operator")
    assert unbound.state is RangeState.ACTIVE

    other = backend.world(poc_guard=FakeGuard(set()))
    other_plan = other.compile(approved(pair_topology())).plan
    other.lifecycle._poc_guard.bound.add(other_plan.reservation_id)
    other.lifecycle._poc_guard.passage.add(other_plan.reservation_id)  # the provisioner's passage
    assert other.lifecycle.provision(other_plan, actor="operator").state is RangeState.ACTIVE


def test_the_lifecycle_has_no_default_guard() -> None:
    """T32 item 4: ``poc_guard`` is a required argument; there is no allow-all default."""
    import inspect

    from cyberrange.workflow import RangeLifecycleService

    parameter = inspect.signature(RangeLifecycleService).parameters["poc_guard"]
    assert parameter.default is inspect.Parameter.empty
    with pytest.raises(TypeError, match="poc_guard"):
        RangeLifecycleService()  # type: ignore[call-arg]


def test_an_unreadable_guard_store_refuses_a_provision_with_a_typed_error(
    backend: Backend,
) -> None:
    """T32 item 6: the lifecycle fails closed with ``poc_guard_unavailable`` (raised by the
    guard itself) and builds nothing."""
    from cyberrange.poc import PocGuardUnavailableError
    from cyberrange.poc.session import PocReservationGuard

    class Unreadable:
        def binding_for(self, reservation_id: str) -> object:
            raise RuntimeError("charter store is down")

    ok = backend.world()
    plan = ok.compile(approved(pair_topology())).plan
    world = backend.world(poc_guard=PocReservationGuard(charters=Unreadable(), store=None))  # type: ignore[arg-type]
    with pytest.raises(PocGuardUnavailableError) as raised:
        world.lifecycle.provision(plan, actor="operator")
    assert raised.value.code == "poc_guard_unavailable"
    assert "store is down" not in str(raised.value)
    assert world.provider().inventory(plan.reservation_id) == ()
