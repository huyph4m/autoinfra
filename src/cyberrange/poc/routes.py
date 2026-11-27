"""The production :class:`~cyberrange.compiler.RouteMatrixSource`: the approved charter.

The compiler never invents a route matrix (T23): it asks a source. This source reads the
matrix of a site-to-site link from the POC charter bound to the reservation, and only when
that charter is approved for its current content hash. In every other case it fails closed
with ``route_matrix_unavailable`` and a ``reason`` detail: no charter bound, charter not
approved (or changed, rejected, revoked, expired), another tenant's charter, ambiguous
charters, or no matrix for that link. It never returns a default, never merges or edits a
matrix, and never falls back to another charter.

Binding at compile time. The compiler creates the reservation itself and asks for the
matrix immediately, so a reservation cannot have been bound beforehand. When the reservation
is not yet bound, the source looks for the tenant's *approved* charters that pin the
reservation's topology revision: exactly one is bound to the reservation (recorded, audited,
idempotent) and used; none or several is a refusal. A charter that does not pin a topology
revision can only serve a reservation it was explicitly bound to.
"""

from __future__ import annotations

from typing import NoReturn

from cyberrange.access import RouteMatrix
from cyberrange.compiler import CompilationError, RouteMatrixRequest
from cyberrange.poc.charter import CharterService, service_principal
from cyberrange.poc.errors import CharterNotApprovedError
from cyberrange.poc.records import CharterRecord


def _unavailable(request: RouteMatrixRequest, reason: str, **details: str) -> NoReturn:
    raise CompilationError(
        f"link {request.link.id!r} is an encrypted site-to-site link but no approved route "
        f"matrix is available for it ({reason}); none is invented",
        code="route_matrix_unavailable",
        details={
            "link": request.link.id,
            "reservation": request.reservation.reservation.id,
            "reason": reason,
            **details,
        },
    )


class CharterRouteMatrixSource:
    """Reads the route matrix of each site-to-site link from the approved bound charter."""

    def __init__(self, charters: CharterService) -> None:
        self._charters = charters

    def matrix_for(self, request: RouteMatrixRequest) -> RouteMatrix:
        reservation = request.reservation.reservation
        reservation_id = reservation.id
        try:
            if self._charters.binding_for(reservation_id) is not None:
                record = self._charters.approved_charter_for_reservation(reservation_id)
            else:
                record = self._bind_by_revision(request)
        except CharterNotApprovedError as exc:
            _unavailable(request, exc.code)
        if record.tenant != request.reservation.tenant:
            _unavailable(request, "charter_tenant_mismatch")
        for route in record.charter.route_matrices:
            if route.link_id == request.link.id:
                return route.matrix
        _unavailable(request, "no_matrix_for_link", charter=record.charter.id)

    def _bind_by_revision(self, request: RouteMatrixRequest) -> CharterRecord:
        reservation = request.reservation.reservation
        revision_id = reservation.topology_revision_id
        if revision_id is None:
            _unavailable(request, "no_charter_bound")
        found = tuple(
            r
            for r in self._charters.approved_for_revision(request.reservation.tenant, revision_id)
            if r.charter.window.covers(reservation.window)
        )
        if not found:
            _unavailable(request, "no_charter_bound")
        if len(found) > 1:
            _unavailable(
                request,
                "ambiguous_charter",
                charters=",".join(sorted(r.charter.id for r in found)),
            )
        (record,) = found
        self._charters.bind_reservation(
            record.charter.id, reservation.id, actor=service_principal(record.tenant)
        )
        return self._charters.approved_charter_for_reservation(reservation.id)
