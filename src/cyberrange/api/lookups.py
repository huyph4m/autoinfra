"""Tenant-scoped lookups: the first step of every route that names a resource."""

from __future__ import annotations

from dataclasses import dataclass

from cyberrange.access import AccessGrant
from cyberrange.api.context import Gate, entity_id, not_found
from cyberrange.api.store import JobRecord
from cyberrange.domain import IdPrefix, NotFoundError, PolicyDeniedError
from cyberrange.inventory import ReservationRecord
from cyberrange.poc import BakeOffSpec, CharterNotFoundError, CharterRecord, PocSession, VendorGrant
from cyberrange.poc.bakeoff import K_BAKEOFF
from cyberrange.poc.session import K_SESSION
from cyberrange.poc.vendor import K_VENDOR_GRANT
from cyberrange.runs import RunNotFoundError, RunRecord
from cyberrange.scenarios import Caller, Right
from cyberrange.topology import TopologyRevision
from cyberrange.workflow import RangeRecord, WorkflowNotFoundError


def revision(g: Gate, raw: str) -> TopologyRevision:
    rid = entity_id("revision", raw, IdPrefix.REVISION)
    try:
        found = g.s.revisions.get(rid)
    except NotFoundError:
        raise not_found("revision", rid) from None
    g.visible(found.tenant, "revision", rid)
    return found


def check_lineage(g: Gate, kind: str, resource_id: str, topology_id: str, need: Right) -> bool:
    """Apply scenario rights to a revision lineage (invariant 16). A caller who may not view a
    scenario-owned lineage gets the same 404 as for a missing object, before any status check;
    one who may view but lacks ``need`` is refused. Returns True when a scenario owns the
    lineage (or owned it: a deleted scenario's lineage is administrators-only) and False when
    none does (legacy behaviour)."""
    access = g.s.scenarios.topology_access(Caller.of(g.principal), [topology_id])[topology_id]
    if access is True:
        return False
    if access is None:
        raise not_found(kind, resource_id)
    assert isinstance(access, Right)
    if not access.covers(need):
        raise PolicyDeniedError(
            "the caller's right on this scenario does not allow that",
            code="scenario_right_required",
            details={"required": need.value, "right": access.value},
        )
    return True


def scenario_revision(g: Gate, raw: str, need: Right) -> TopologyRevision:
    """The revision, tenant- and scenario-scoped: ``need`` is the right wanted on the
    scenario that owns its lineage (``USE`` to reserve or charter it)."""
    found = revision(g, raw)
    check_lineage(g, "revision", found.id, found.topology_id, need)
    return found


def reservation(g: Gate, raw: str) -> ReservationRecord:
    rid = entity_id("reservation", raw, IdPrefix.RESERVATION)
    try:
        found = g.s.reservations.get(rid)
    except NotFoundError:
        raise not_found("reservation", rid) from None
    g.visible(found.tenant, "reservation", rid)
    return found


@dataclass(frozen=True)
class RangeContext:
    record: RangeRecord
    reservation: ReservationRecord


def range_(g: Gate, raw: str) -> RangeContext:
    rid = entity_id("range", raw, IdPrefix.RANGE)
    try:
        found = g.s.lifecycle.get_range(rid)
    except (NotFoundError, WorkflowNotFoundError):
        raise not_found("range", rid) from None
    g.visible(found.tenant, "range", rid)
    return RangeContext(found, reservation_of(g, found.reservation_id))


def reservation_of(g: Gate, reservation_id: str) -> ReservationRecord:
    """The reservation a child resource (range, run, job) belongs to."""
    try:
        return g.s.reservations.get(reservation_id)
    except NotFoundError:  # a child without its reservation is a corrupt store, not a 404
        raise not_found("reservation", reservation_id) from None


@dataclass(frozen=True)
class RunContext:
    record: RunRecord
    reservation: ReservationRecord


def run(g: Gate, raw: str) -> RunContext:
    rid = entity_id("run", raw, IdPrefix.RUN)
    try:
        found = g.s.controller.get(rid)
    except RunNotFoundError:
        raise not_found("run", rid) from None
    g.visible(found.tenant, "run", rid)
    return RunContext(found, reservation_of(g, found.reservation_id))


def job(g: Gate, raw: str) -> JobRecord:
    jid = entity_id("job", raw, IdPrefix.OPERATION)
    found = g.s.jobs.get(jid)
    if found is None:
        raise not_found("job", jid)
    g.visible(found.tenant, "job", jid)
    return found


def grant(g: Gate, raw: str) -> AccessGrant:
    gid = entity_id("access_grant", raw, IdPrefix.ACCESS_GRANT)
    try:
        found = g.s.access.get_grant(gid)
    except NotFoundError:
        raise not_found("access_grant", gid) from None
    g.visible(found.tenant, "access_grant", gid)
    return found


def charter(g: Gate, raw: str) -> CharterRecord:
    """A charter of the caller's tenant (another tenant's looks exactly like a missing one)."""
    cid = entity_id("charter", raw, IdPrefix.POC)
    try:
        found = g.s.charters.stored(cid)
    except CharterNotFoundError:
        raise not_found("charter", cid) from None
    g.visible(found.tenant, "charter", cid)
    return found


@dataclass(frozen=True)
class SessionContext:
    reservation: ReservationRecord
    session: PocSession
    charter: CharterRecord


def poc_session(g: Gate, raw: str) -> SessionContext:
    """The POC session of a reservation the caller can see; 404 when it has none."""
    res = reservation(g, raw)
    found = g.s.poc_store.fetch(K_SESSION, res.id, PocSession)
    if found is None:
        raise not_found("poc_session", res.id)
    g.visible(found.tenant, "poc_session", res.id)
    return SessionContext(res, found, g.s.charters.stored(found.charter_id))


def vendor_grant(g: Gate, raw: str) -> VendorGrant:
    gid = entity_id("vendor_grant", raw, IdPrefix.ACCESS_GRANT)
    found = g.s.poc_store.fetch(K_VENDOR_GRANT, gid, VendorGrant)
    if found is None:
        raise not_found("vendor_grant", gid)
    g.visible(found.tenant, "vendor_grant", gid)
    return found


def bakeoff(g: Gate, raw: str) -> BakeOffSpec:
    bid = entity_id("bakeoff", raw, IdPrefix.POC)
    found = g.s.poc_store.fetch(K_BAKEOFF, bid, BakeOffSpec)
    if found is None:
        raise not_found("bakeoff", bid)
    g.visible(found.tenant, "bakeoff", bid)
    return found
