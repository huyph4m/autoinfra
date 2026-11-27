"""Tenant-scoped lookups: the first step of every route that names a resource."""

from __future__ import annotations

from dataclasses import dataclass

from cyberrange.access import AccessGrant
from cyberrange.api.context import Gate, entity_id, not_found
from cyberrange.api.store import JobRecord
from cyberrange.domain import IdPrefix, NotFoundError
from cyberrange.inventory import ReservationRecord
from cyberrange.runs import RunNotFoundError, RunRecord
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
