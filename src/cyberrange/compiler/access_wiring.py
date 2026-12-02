"""Site-to-site wiring for the compiler (task T23; plan §4.3 step 3, §8.2, §10.5).

An ``encrypted_site_to_site`` link is realised by the T08 access adapter as an
``access.tunnel.create`` step carrying the approved **route matrix**. The matrix is the
contract between two network teams (exact prefixes, protocols and ports, bandwidth and rate
limits, DNS, MTU, NAT, ownership, window, expiry, stop authority). The domain
``Topology`` and ``Reservation`` do not carry it: a topology link only has a plain
``routes`` list and the egress allowances, with no ports, limits, DNS, NAT, owners, expiry
or stop authority. The compiler therefore never invents one. It asks an injected
:class:`RouteMatrixSource` and fails closed (``route_matrix_unavailable``) when none is
configured. A matrix that is supplied is then checked, before any plan is built and with
every finding reported, by the same ``validate_route_matrix`` the adapter applies at
provision time, against *authoritative* address space (:class:`AccessAddressSpace`), and
it may not name a remote prefix the approved topology did not declare
(``route_matrix_outside_declaration``).

The same authoritative address space builds the access scope's management and tenant
prefixes (:meth:`AccessAddressSpace.scope`) and backs the adapter's ``matrix_context``
callable (:meth:`AccessAddressSpace.matrix_context`), so the compiler, the adapter and the
access services all judge a prefix against the same inventory and reservation data.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from cyberrange.access import (
    AccessPolicy,
    MatrixContext,
    ReservationAccessScope,
    RouteMatrix,
    TargetRoute,
    build_scope,
    validate_route_matrix,
)
from cyberrange.adapters import WorkloadContext
from cyberrange.compiler.errors import CompilationError
from cyberrange.domain import Link, Node, Plane, TimeWindow, Topology, TransportProtocol
from cyberrange.inventory import (
    AllocationKind,
    AllocationService,
    Inventory,
    ReservationRecord,
    ReservationService,
    Site,
)

_PROTECTED_PLANES = frozenset({Plane.MANAGEMENT, Plane.CONTROL})
"""Planes whose address space no access or site-to-site route may reach."""

_RANGE_PLANES = frozenset({Plane.LAB_DATA, Plane.ACCESS})
"""Planes that make up the reservation's own, reachable lab address space."""


@dataclass(frozen=True)
class AddressSpace:
    """Authoritative prefixes for one reservation at one site (sorted, canonical)."""

    management: tuple[str, ...]
    """Management and control networks: site pools plus live allocations on those planes."""
    tenants: dict[str, tuple[str, ...]]
    """Every tenant's space at the site: dedicated pools plus live subnet allocations."""
    range: tuple[str, ...]
    """The reservation's own lab-data and access subnets."""


@dataclass(frozen=True)
class RouteMatrixRequest:
    """Everything a :class:`RouteMatrixSource` may use to produce the matrix of one tunnel.

    ``range_prefixes`` are the subnets actually allocated to the reservation, so a source
    can name exact destination prefixes inside them."""

    topology: Topology
    link: Link
    enclave: Node
    peer: Node
    """The range-side node of the site-to-site link."""
    reservation: ReservationRecord
    window: TimeWindow
    range_prefixes: tuple[str, ...]
    context: MatrixContext


@runtime_checkable
class RouteMatrixSource(Protocol):
    """Supplies the approved route matrix of each site-to-site link.

    Implementations read an approved POC charter or an enclave declaration; they must raise
    (a :class:`~cyberrange.domain.CyberRangeError`) rather than return a default."""

    def matrix_for(self, request: RouteMatrixRequest) -> RouteMatrix:
        """The approved matrix for ``request.link``."""
        ...


class MissingRouteMatrixSource:
    """The default source: there is none. Compiling a site-to-site link fails closed."""

    def matrix_for(self, request: RouteMatrixRequest) -> RouteMatrix:
        raise CompilationError(
            f"link {request.link.id!r} is an encrypted site-to-site link but no route matrix "
            "source is configured; the topology cannot carry the matrix (prefixes, ports, "
            "limits, DNS, NAT, expiry, stop authority) and no default is invented",
            code="route_matrix_unavailable",
            details={
                "link": request.link.id,
                "enclave": request.enclave.id,
                "needed": "an approved route matrix for the link, from a RouteMatrixSource",
            },
        )


def _canon(prefix: str) -> str:
    return str(ipaddress.ip_network(prefix, strict=True))


def _sorted_unique(prefixes: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({_canon(p) for p in prefixes}, key=lambda p: (":" in p, p)))


class AccessAddressSpace:
    """Authoritative address space from inventory pools and live T05 allocations."""

    def __init__(
        self,
        *,
        inventory: Inventory,
        allocations: AllocationService,
        reservations: ReservationService,
    ) -> None:
        self._inventory = inventory
        self._allocations = allocations
        self._reservations = reservations

    # -- address space ------------------------------------------------------------

    def pool_management_prefixes(self, site: Site | str) -> tuple[str, ...]:
        """Management and control pool prefixes of the site (stable; for adapter setup)."""
        found = self._site(site)
        return _sorted_unique(
            [p.prefix for p in found.network.ip_pools if p.plane in _PROTECTED_PLANES]
        )

    def pool_tenant_prefixes(self, site: Site | str) -> dict[str, tuple[str, ...]]:
        """Dedicated per-tenant pool prefixes of the site (stable; for adapter setup)."""
        found = self._site(site)
        out: dict[str, list[str]] = {}
        for pool in found.network.ip_pools:
            for tenant in pool.tenants:
                out.setdefault(tenant, []).append(pool.prefix)
        return {t: _sorted_unique(p) for t, p in sorted(out.items())}

    def for_reservation(self, reservation_id: str) -> AddressSpace:
        record = self._reservations.get(reservation_id)
        site = self._site(record.reservation.site or "")
        live = [
            a
            for a in self._allocations.list(site=site.name)
            if a.kind is AllocationKind.SUBNET and a.is_live
        ]
        management = [
            *(p for p in self.pool_management_prefixes(site)),
            *(a.value for a in live if a.plane in _PROTECTED_PLANES),
        ]
        tenants: dict[str, list[str]] = {
            t: list(p) for t, p in self.pool_tenant_prefixes(site).items()
        }
        for alloc in live:
            tenants.setdefault(alloc.tenant, []).append(alloc.value)
        own = [
            a.value for a in live if a.reservation_id == reservation_id and a.plane in _RANGE_PLANES
        ]
        return AddressSpace(
            management=_sorted_unique(management),
            tenants={t: _sorted_unique(p) for t, p in sorted(tenants.items())},
            range=_sorted_unique(own),
        )

    # -- consumers ----------------------------------------------------------------

    def matrix_context(self, context: WorkloadContext) -> MatrixContext:
        """The ``matrix_context`` callable of ``SimulatedAccessAdapter``."""
        return self.matrix_context_for(context.reservation_id)

    def matrix_context_for(self, reservation_id: str) -> MatrixContext:
        record = self._reservations.get(reservation_id)
        space = self.for_reservation(reservation_id)
        return MatrixContext(
            tenant=record.tenant,
            reservation_window=record.reservation.window,
            range_prefixes=space.range,
            management_prefixes=space.management,
            tenant_prefixes=space.tenants,
        )

    def scope(
        self,
        reservation_id: str,
        topology: Topology,
        *,
        client_pool: str,
        dns: Sequence[str] = (),
    ) -> ReservationAccessScope:
        """An access scope whose management, tenant and range prefixes are authoritative.

        Targets are the topology's assignable nodes (``build_scope``) plus, for each
        lab segment, the subnet actually allocated to it."""
        record = self._reservations.get(reservation_id)
        space = self.for_reservation(reservation_id)
        base = build_scope(
            record.reservation,
            topology,
            client_pool=client_pool,
            dns=dns,
            management_prefixes=space.management,
            tenant_prefixes=space.tenants,
            range_prefixes=space.range,
        )
        targets = {k: tuple(v) for k, v in base.targets.items()}
        allocated = {
            a.purpose: a.value
            for a in self._allocations.list(
                reservation_id=reservation_id, kind=AllocationKind.SUBNET
            )
            if a.plane in _RANGE_PLANES
        }
        for node in topology.nodes:
            prefix = allocated.get(node.id)
            if prefix is None or node.type.value != "network" or node.plane not in _RANGE_PLANES:
                continue
            routes = {r.prefix: r for r in targets.get(node.id, ())}
            routes.setdefault(prefix, TargetRoute(node=node.id, prefix=prefix))
            targets[node.id] = tuple(routes[p] for p in sorted(routes))
        return base.model_copy(update={"targets": targets})

    def _site(self, site: Site | str) -> Site:
        return site if isinstance(site, Site) else self._inventory.site(site)


# -- compile-time resolution --------------------------------------------------------


def _egress_rules(topology: Topology, enclave: Node, peer: Node) -> list[Any]:
    return [r for r in topology.egress.allow if r.source_node in {enclave.id, peer.id}]


def declared_remote_prefixes(
    topology: Topology, link: Link, enclave: Node, peer: Node
) -> list[str]:
    """Remote prefixes the approved topology declares for ``link``: the link's routes and
    the egress allowances sourced at the enclave or its range-side peer."""
    declared = [str(r.destination) for r in link.routes]
    declared += [str(rule.destination) for rule in _egress_rules(topology, enclave, peer)]
    return sorted({_canon(p) for p in declared})


def resolve_route_matrix(
    source: RouteMatrixSource,
    request: RouteMatrixRequest,
    *,
    policy: AccessPolicy,
    now: datetime,
    revision_id: str,
) -> RouteMatrix:
    """Ask ``source`` for the matrix and accept it only if it validates in full and stays
    inside what the topology declared. Raises :class:`CompilationError` otherwise."""
    matrix = source.matrix_for(request)
    details: dict[str, Any] = {"link": request.link.id, "poc_id": matrix.poc_id}
    result = validate_route_matrix(matrix, request.context, policy, now=now)
    if not result.ok:
        raise CompilationError(
            f"the route matrix for link {request.link.id!r} is not acceptable",
            code="route_matrix_invalid",
            source_revision_id=revision_id,
            details={**details, "findings": [f.to_data() for f in result.findings]},
        )
    declared = [
        ipaddress.ip_network(p)
        for p in declared_remote_prefixes(
            request.topology, request.link, request.enclave, request.peer
        )
    ]
    outside = sorted(
        p
        for p in matrix.source_prefixes
        if not any(
            ipaddress.ip_network(p).version == d.version and ipaddress.ip_network(p).subnet_of(d)  # type: ignore[arg-type]
            for d in declared
        )
    )
    if outside:
        raise CompilationError(
            f"the route matrix for link {request.link.id!r} names remote prefixes the "
            "approved topology does not declare",
            code="route_matrix_outside_declaration",
            source_revision_id=revision_id,
            details={**details, "prefixes": outside, "declared": [str(d) for d in declared]},
        )
    undeclared = undeclared_flows(
        matrix, _egress_rules(request.topology, request.enclave, request.peer)
    )
    if undeclared:
        raise CompilationError(
            f"the route matrix for link {request.link.id!r} carries protocols or ports the "
            "approved egress allowances do not declare",
            code="route_matrix_outside_declaration",
            source_revision_id=revision_id,
            details={**details, "entries": undeclared},
        )
    return matrix


def undeclared_flows(matrix: RouteMatrix, rules: Sequence[Any]) -> list[dict[str, Any]]:
    """Matrix entries whose protocol or ports are wider than the egress allowances that
    cover their remote prefix.

    Mapping (the direction is ambiguous - an egress rule is range-to-remote while a matrix
    entry is remote-to-range - so this fails closed): an entry is bounded by every egress
    rule, sourced at the enclave or its range-side peer, whose destination contains the
    entry's remote (source) prefix. If any such rule exists the entry must fit inside one of
    them: the same protocol (or a rule for ``any``) and every port inside the rule's ports
    (a rule without ports declares none narrower). With no covering rule - the remote
    prefix is declared only by the link's own routes - nothing further is declared and the
    matrix validation alone applies."""
    out: list[dict[str, Any]] = []
    for entry in matrix.entries:
        src = ipaddress.ip_network(entry.source_prefix)
        covering = [
            r
            for r in rules
            if src.version == r.destination.version and src.subnet_of(r.destination)
        ]
        if not covering:
            continue
        fits = any(
            r.protocol in (entry.protocol, TransportProtocol.ANY)
            and (not r.ports or set(entry.ports) <= set(r.ports))
            for r in covering
        )
        if not fits:
            out.append(
                {
                    "source_prefix": entry.source_prefix,
                    "protocol": entry.protocol.value,
                    "ports": list(entry.ports),
                }
            )
    return out


__all__ = [
    "AccessAddressSpace",
    "AddressSpace",
    "MissingRouteMatrixSource",
    "RouteMatrixRequest",
    "RouteMatrixSource",
    "declared_remote_prefixes",
    "resolve_route_matrix",
]
