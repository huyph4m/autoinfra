"""The topology compiler (plan §4.3 steps 1-4 and 6, §10.1 steps 4 and 7).

``TopologyCompiler.compile`` turns an *approved* topology revision into a frozen
:class:`~cyberrange.compiler.model.ExecutionPlan` plus its teardown plan and connectivity
matrix. It validates the revision before any side effect (plan §3: "reject invalid plans
before side effects; preserve diagnostics and source revision"), selects a site
deterministically, binds each element to an approved adapter from the T06 registry,
resolves resources through the T05 reservation and allocation services, and emits the
dependency-aware plan.

Allocation rollback (plan §10.1 "a failed provisioning must roll back safely"): the
reservation and its compute/device locks are created first; network allocations, adapter
binding and plan building follow. If *anything* after the reservation fails - a domain
error, a planner bug, or a ``pydantic.ValidationError`` from the plan models - the compiler
releases the reservation, which frees its locks and every allocation it holds (T05), so a
failed compile leaves the inventory exactly as it was (safety invariants 3 and 4). If the
release *itself* fails, the compiler does not pretend it rolled back: it raises
``rollback_failed`` naming the residual reservation and the operator action, and audits it
(plan §10.1 "list explicit operator actions").

Notes for consumers (T13, T16):

* **Step IDs vs idempotency keys.** A :class:`PlanStep` id is derived from the revision
  content and the step's logical reference, so two concurrent ranges of the *same* revision
  produce the same step IDs - IDs are plan-scoped, not globally unique. The step's
  *idempotency key* is reservation-scoped (it binds the reservation ID), so adapter-side
  dedup never collides across ranges (safety invariant 4). A durable store that keys by bare
  step ID across plans must also include the plan or reservation ID.
* **Teardown relies on provider parent-cascade plus a final reconcile.** The teardown plan
  emits no explicit ``network.port.unbind`` / ``physical.interface.unmap`` /
  ``telemetry.source.remove`` steps: deleting a workload, releasing a device or detaching a
  collector cascades its child bindings/maps/sources (as the mock's ``destroy`` and vCenter's
  VM-delete do), and a per-family ``lifecycle.cleanup`` sweep runs last. ``network.segment.delete``
  still depends on every workload/device removal that was bound to it, so by the time it runs
  no referrer remains (T06's "segment delete refused while ports bound").
* **Site-to-site tunnels (T23).** An ``external_enclave`` node and an
  ``encrypted_site_to_site`` link are realised by the access adapter (``access.tunnel.create``
  with the approved route matrix, then ``access.route.assign`` per exact prefix; compensations
  ``access.tunnel.delete`` / ``access.route.withdraw``, which also form the teardown's
  ``REVOKE_ACCESS`` stage, ahead of every removal). The matrix comes from an injected
  :class:`~cyberrange.compiler.access_wiring.RouteMatrixSource` (the domain model cannot carry
  it); without one the compile fails closed with ``route_matrix_unavailable``. A site with no
  registered access adapter leaves the family unbound and the compile is rejected before any
  reservation with ``unsupported_operation`` (T20).
* **Access gateways and jump hosts are realised as plain compute VMs.** The MVP realises only
  the four mock families (compute, network, physical-lab, telemetry; amendment A1). An
  ``access_gateway``/``jump_host``/``traffic_source`` node is cloned as a VM; the per-range VPN
  routes and stimulus engines are applied at run time by the access (T08) and traffic/attack
  (T11) adapters, not by the compiler.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol, runtime_checkable

from cyberrange.access import AccessPolicy, RouteMatrix
from cyberrange.adapters import AdapterRegistry, ConnectionRef, RegisteredAdapter
from cyberrange.compiler import placement as placement_mod
from cyberrange.compiler import planner
from cyberrange.compiler.access_wiring import (
    AccessAddressSpace,
    MissingRouteMatrixSource,
    RouteMatrixRequest,
    RouteMatrixSource,
    resolve_route_matrix,
)
from cyberrange.compiler.definitions import (
    CustomizationLookup,
    ResolvedDefinition,
    resolve_definitions,
)
from cyberrange.compiler.errors import CompilationError
from cyberrange.compiler.model import (
    ConnectivityMatrix,
    ExecutionPlan,
    ExpectedNodeResult,
    TeardownPlan,
)
from cyberrange.compiler.realize import (
    TUNNEL_LINK_TYPES,
    device_kind,
    device_of,
    is_physical,
)
from cyberrange.domain import (
    AccessGrantSpec,
    AdapterFamily,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    CyberRangeError,
    ExpiryPolicy,
    IdFactory,
    IdPrefix,
    Plane,
    PolicyDeniedError,
    RevisionRef,
    TimeWindow,
)
from cyberrange.inventory import (
    Allocation,
    AllocationKind,
    AllocationService,
    Inventory,
    ReservationRecord,
    ReservationRequest,
    ReservationService,
    ReservationState,
    ResourceClaim,
    SiteAvailability,
)
from cyberrange.inventory.accounting import availability as _site_availability
from cyberrange.topology import DefinitionSource, TopologyRevision

DEFAULT_EXPIRY_POLICY = ExpiryPolicy(grace_seconds=0, warn_before_seconds=900, max_extensions=3)
"""Expiry policy of a compiled reservation when neither the request nor the site names one:
three extensions, no grace period. (``ExpiryPolicy()`` allows none, so an instance could
never be extended; T42 found that gap.)"""

_COMPUTE_NETWORK = frozenset({AdapterFamily.COMPUTE, AdapterFamily.NETWORK})


@dataclass(frozen=True)
class CompileResult:
    """What a successful compile produced."""

    plan: ExecutionPlan
    reservation: ReservationRecord
    allocations: tuple[Allocation, ...]

    @property
    def teardown(self) -> TeardownPlan:
        return self.plan.teardown

    @property
    def connectivity(self) -> ConnectivityMatrix:
        return self.plan.connectivity


def _expected_results(
    resolved: Mapping[str, ResolvedDefinition],
) -> tuple[ExpectedNodeResult, ...]:
    return tuple(
        ExpectedNodeResult(
            node=r.node, definition=r.pin, engine=r.engine, outputs=tuple(sorted(r.outputs))
        )
        for _, r in sorted(resolved.items())
    )


@runtime_checkable
class UserIpRangeSource(Protocol):
    """Strict per-user tagged IP range resolver enforced during topology compilation."""

    def resolve_subnet_for_user(
        self,
        *,
        tenant: str,
        user: str,
        site: str,
        plane: Plane,
        prefix_length: int,
        used_subnets: Sequence[Any],
        pool_networks: Sequence[Any] = (),
        max_prefix_length: int | None = None,
        aliases: Sequence[str] = (),
    ) -> Any: ...

    def record_provisioned_allocations(
        self,
        *,
        tenant: str,
        user: str,
        site: str,
        reservation_id: str,
        allocations: Sequence[Allocation],
        topology: Any,
        matched_ranges: dict[str, Any],
    ) -> Any: ...


class TopologyCompiler:
    """Compile approved topology revisions into execution plans."""

    def __init__(
        self,
        *,
        inventory: Inventory,
        reservations: ReservationService,
        allocations: AllocationService,
        registry: AdapterRegistry,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        route_matrices: RouteMatrixSource | None = None,
        access_policy: AccessPolicy | None = None,
        definitions: DefinitionSource | None = None,
        default_expiry: ExpiryPolicy = DEFAULT_EXPIRY_POLICY,
        site_expiry: Mapping[str, ExpiryPolicy] | None = None,
        connection_resolver: Callable[[str, str], ConnectionRef] | None = None,
        user_ip_ranges: UserIpRangeSource | None = None,
        user_alias_resolver: Callable[[str], Sequence[str]] | None = None,
        customization_lookup: CustomizationLookup | None = None,
    ) -> None:
        self._definitions = definitions
        self._customization_lookup = customization_lookup
        self._default_expiry = default_expiry
        self._site_expiry = dict(site_expiry or {})
        self._connection_resolver = connection_resolver
        self._user_ip_ranges = user_ip_ranges
        self._user_alias_resolver = user_alias_resolver
        self._route_matrices: RouteMatrixSource = (
            route_matrices if route_matrices is not None else MissingRouteMatrixSource()
        )
        self._access_policy = access_policy or AccessPolicy()
        self._address_space = AccessAddressSpace(
            inventory=inventory, allocations=allocations, reservations=reservations
        )
        self._inventory = inventory
        self._reservations = reservations
        self._allocations = allocations
        self._registry = registry
        self._clock = clock
        self._ids = ids
        self._audit = audit

    def compile(
        self,
        revision: TopologyRevision,
        *,
        window: TimeWindow,
        actor: str,
        owner: str | None = None,
        project: str | None = None,
        idempotency_key: str | None = None,
        access_grants: Sequence[AccessGrantSpec] = (),
        expiry: ExpiryPolicy | None = None,
        connection: str | ConnectionRef | None = None,
        vpn_gateway: ConnectionRef | None = None,
        connections: Mapping[str, ConnectionRef] | None = None,
    ) -> CompileResult:
        """Compile ``revision`` into an execution plan, reserving and allocating resources.

        ``access_grants`` are the requested grantees (trainees, plan §10.2): they are recorded
        on the reservation (``Reservation.access_grants``), count against the access-grant
        quota, and are the only identities the API issues remote access to besides the
        reservation owner. Each must name nodes of the revision, and a principal may appear
        once per kind (no shared accounts); anything else is rejected before any side effect.

        ``expiry`` is the reservation's expiry policy (extension allowance, grace); without it
        the site's entry in ``site_expiry`` or ``default_expiry`` applies, so extending an
        instance is not refused with ``extension_limit`` by default. ``connection`` is the
        connection reference handed to definition-backed nodes as compiler context.

        Nodes that pin a node definition are re-resolved first (T44): unknown, unapproved,
        deprecated, digest-mismatched or out-of-schema definitions are refused before any
        side effect, and each such node's step names the definition and its engine.

        Raises :class:`CompilationError` (no side effects) for an unapproved or invalid
        revision, an unsupported element, or when no site qualifies; on a resource failure
        after the reservation is made, everything allocated for this compile is released
        before the error propagates.
        """
        correlation_id = self._ids.new_id(IdPrefix.CORRELATION)
        try:
            self._require_compilable(revision)
        except CompilationError as exc:
            self._emit(actor, correlation_id, AuditOutcome.FAILURE, revision, exc.code)
            raise
        topology = revision.topology
        try:
            resolved = resolve_definitions(
                topology,
                self._definitions,
                revision_id=revision.id,
                customization_lookup=self._customization_lookup,
            )
        except CompilationError as exc:
            self._emit(actor, correlation_id, AuditOutcome.FAILURE, revision, exc.code)
            raise
        try:
            grants = self._require_valid_grants(revision, access_grants)
            plan_connections, connection_id = self._resolve_connections(
                revision,
                topology.tenant,
                connection=connection,
                vpn_gateway=vpn_gateway,
                connections=connections,
            )
        except CyberRangeError as exc:
            self._emit(actor, correlation_id, AuditOutcome.FAILURE, revision, exc.code)
            raise
        gateway_ref = plan_connections.get("vpn_gateway")
        emit_grants = bool(grants and gateway_ref is not None)

        # Idempotency is caller-opt-in: with an idempotency key a repeated compile replays
        # the same held reservation and never allocates twice (safety invariant 4). We find
        # that reservation before placement and exclude it from availability, so placement
        # reaches the same decision and the plan is identical. Without a key each compile is
        # a fresh operation.
        key = idempotency_key
        existing = None
        if key is not None:
            existing = next(
                (
                    r
                    for r in self._reservations.list(tenant=topology.tenant)
                    if r.is_held and r.reservation.idempotency_key == key
                ),
                None,
            )
        exclude_id = existing.id if existing is not None else None
        availabilities = self._availabilities(window, exclude_id)
        try:
            site_placement = placement_mod.select_site(
                topology,
                self._inventory,
                availabilities,
                access_sites=frozenset(
                    s.name
                    for s in self._inventory.sites
                    if self._registry.find(family=AdapterFamily.ACCESS, site=s.name)
                ),
                needs_access=emit_grants,
            )
        except CompilationError as exc:
            self._emit(actor, correlation_id, AuditOutcome.FAILURE, revision, exc.code)
            raise
        site = self._inventory.site(site_placement.site)

        try:
            bound = self._bind_adapters(topology, site, needs_access=emit_grants)
            self._require_supported_operations(
                revision,
                topology,
                site,
                site_placement,
                bound,
                grant_specs=grants if emit_grants else (),
                vpn_gateway=gateway_ref if emit_grants else None,
            )
        except CyberRangeError as exc:
            self._emit(actor, correlation_id, AuditOutcome.FAILURE, revision, exc.code)
            raise

        request = self._reservation_request(
            revision,
            site,
            topology,
            window,
            actor,
            owner,
            project,
            key,
            grants,
            expiry or self._site_expiry.get(site.name, self._default_expiry),
        )
        reserve_result = self._reservations.reserve(request, actor=actor)
        reservation = reserve_result.record
        reservation_id = reservation.id
        if not reservation.is_held:
            # The idempotency key names a reservation that was released or expired; a fresh
            # compile needs a fresh key (fail closed rather than build on dead resources).
            self._emit(
                actor,
                reservation.reservation.correlation_id,
                AuditOutcome.FAILURE,
                revision,
                "stale_idempotency_key",
                reservation_id=reservation_id,
            )
            raise CompilationError(
                f"idempotency key names reservation {reservation_id}, which is "
                f"{reservation.state.value}, not held",
                code="stale_idempotency_key",
                source_revision_id=revision.id,
                details={"reservation_id": reservation_id, "state": reservation.state.value},
            )
        try:
            alloc_reqs = planner.allocation_requests(topology)
            matched_user_ranges: dict[str, Any] = {}
            target_user = owner or actor
            if self._user_ip_ranges is not None:
                aliases = (
                    tuple(self._user_alias_resolver(target_user))
                    if self._user_alias_resolver is not None
                    else ()
                )
                existing_for_res = {
                    (a.kind, a.purpose): a
                    for a in self._allocations.list(reservation_id=reservation_id)
                }
                live_site_subnets = [
                    ipaddress.ip_network(a.value, strict=False)
                    for a in self._allocations.list(site=site.name, kind=AllocationKind.SUBNET)
                ]
                for req in alloc_reqs:
                    if req.get("kind") != "subnet":
                        continue
                    purpose = str(req["purpose"])
                    prior = existing_for_res.get((AllocationKind.SUBNET, purpose))
                    if prior is not None:
                        req["subnet"] = prior.value
                        continue
                    req_plane = Plane(str(req["plane"]))
                    req_prefix = int(req["prefix_length"])
                    matching_pools = [
                        pool
                        for pool in site.network.ip_pools
                        if pool.plane is req_plane and pool.serves(topology.tenant)
                    ]
                    pool_nets = [pool.network for pool in matching_pools]
                    max_pool_prefix = (
                        max(pool.prefix_bounds[1] for pool in matching_pools)
                        if matching_pools
                        else req_prefix
                    )
                    try:
                        resolved_range = self._user_ip_ranges.resolve_subnet_for_user(
                            tenant=topology.tenant,
                            user=target_user,
                            site=site.name,
                            plane=req_plane,
                            prefix_length=req_prefix,
                            used_subnets=live_site_subnets,
                            pool_networks=pool_nets,
                            max_prefix_length=max_pool_prefix,
                            aliases=aliases,
                        )
                    except (PolicyDeniedError, ConflictError) as range_exc:
                        raise CompilationError(
                            range_exc.message,
                            code=range_exc.code,
                            source_revision_id=revision.id,
                            details=dict(range_exc.details),
                        ) from range_exc
                    req["subnet"] = str(resolved_range.subnet)
                    req["prefix_length"] = resolved_range.subnet.prefixlen
                    live_site_subnets.append(resolved_range.subnet)
                    matched_user_ranges[purpose] = resolved_range.user_range

            self._allocations.allocate(reservation_id, alloc_reqs, actor=actor)
            live_allocations = self._allocations.list(reservation_id=reservation_id)
            if self._user_ip_ranges is not None and matched_user_ranges:
                self._user_ip_ranges.record_provisioned_allocations(
                    tenant=topology.tenant,
                    user=target_user,
                    site=site.name,
                    reservation_id=reservation_id,
                    allocations=live_allocations,
                    topology=topology,
                    matched_ranges=matched_user_ranges,
                )
            matrices = self._resolve_matrices(revision, topology, site, reservation, window)
            resolved_grants = (
                self._resolve_grants(revision, topology, reservation, window, grants)
                if emit_grants
                else ()
            )
            steps, teardown, connectivity, adapters = planner.build_program(
                topology,
                site,
                site_placement,
                bound,
                live_allocations,
                revision_hash=revision.content_hash,
                reservation_id=reservation_id,
                matrices=matrices,
                definitions=resolved,
                connection=connection_id,
                grants=resolved_grants,
                vpn_gateway=gateway_ref,
            )
            plan = ExecutionPlan(
                id=self._ids.new_id(IdPrefix.EXECUTION_PLAN),
                source_revision=self._revision_ref(revision),
                tenant=topology.tenant,
                site=site.name,
                provider=site.provider.value,
                reservation_id=reservation_id,
                correlation_id=reservation.reservation.correlation_id,
                placement=site_placement,
                adapters=adapters,
                steps=steps,
                teardown=teardown,
                connectivity=connectivity,
                compiled_at=self._clock.now(),
                expected_results=_expected_results(resolved),
                connections=plan_connections,
            )
        except Exception as exc:
            # Anything after the reservation is made - a domain error, a planner bug, or a
            # pydantic ValidationError from the plan models - must release the reservation
            # and all its allocations and fail closed (plan §10.1; invariants 3-4). A
            # non-domain exception has no stable code, so use its class name.
            correlation = reservation.reservation.correlation_id
            cause = exc.code if isinstance(exc, CyberRangeError) else type(exc).__name__
            release_error = self._rollback(reservation, actor)
            if release_error is not None:
                # The release itself failed: resources may still be held. Report the
                # residual reservation and the operator action; never claim it was released.
                self._emit(
                    actor,
                    correlation,
                    AuditOutcome.FAILURE,
                    revision,
                    "rollback_failed",
                    reservation_id=reservation_id,
                )
                raise CompilationError(
                    f"compile failed and reservation {reservation_id} could not be released; "
                    "its locks and allocations may still be held",
                    code="rollback_failed",
                    source_revision_id=revision.id,
                    details={
                        "reservation_id": reservation_id,
                        "cause": cause,
                        "release_error": release_error,
                        "operator_action": (
                            f"manually release reservation {reservation_id} and verify its "
                            "locks and allocations are freed"
                        ),
                    },
                ) from exc
            self._emit(
                actor,
                correlation,
                AuditOutcome.FAILURE,
                revision,
                cause,
                reservation_id=reservation_id,
            )
            if isinstance(exc, CompilationError):
                raise
            raise CompilationError(
                "resource allocation or plan assembly failed; the reservation was released",
                code="allocation_failed",
                source_revision_id=revision.id,
                details={"reservation_id": reservation_id, "cause": cause},
            ) from exc

        self._emit(
            actor,
            reservation.reservation.correlation_id,
            AuditOutcome.SUCCESS,
            revision,
            None,
            reservation_id=reservation_id,
            plan_id=plan.id,
        )
        return CompileResult(
            plan=plan,
            reservation=self._reservations.get(reservation_id),
            allocations=live_allocations,
        )

    def _availabilities(
        self, window: TimeWindow, exclude_id: str | None
    ) -> dict[str, SiteAvailability]:
        out: dict[str, SiteAvailability] = {}
        for site in self._inventory.sites:
            held = [
                r
                for r in self._reservations.list(site=site.name, state=ReservationState.HELD)
                if r.id != exclude_id
            ]
            out[site.name] = _site_availability(site, window, held)
        return out

    # -- validation -----------------------------------------------------------------

    def _require_compilable(self, revision: TopologyRevision) -> None:
        if not revision.is_approved:
            diagnostics = []
            if revision.validation is not None:
                diagnostics = [
                    {"code": d.code, "severity": d.severity.value, "message": d.message}
                    for d in revision.validation.diagnostics
                ]
            raise CompilationError(
                f"revision {revision.id} is {revision.status.value}, not approved",
                code="revision_not_approved",
                source_revision_id=revision.id,
                details={"status": revision.status.value, "diagnostics": diagnostics},
            )

    # -- adapter binding ------------------------------------------------------------

    def _bind_adapters(
        self, topology: Any, site: Any, *, needs_access: bool = False
    ) -> dict[AdapterFamily, RegisteredAdapter]:
        bound: dict[AdapterFamily, RegisteredAdapter] = {}
        families = placement_mod.required_families(topology, needs_access=needs_access)
        for family in sorted(families, key=lambda f: f.value):
            if family in _COMPUTE_NETWORK:
                bound[family] = self._registry.for_provider(
                    family, site.provider.value, site=site.name
                )
            elif family is AdapterFamily.ACCESS:
                # Optional binding: an unregistered or undeclared access adapter leaves the
                # family unbound so the operation-support check rejects the plan with
                # ``unsupported_operation`` before any reservation (T20).
                found = (
                    self._registry.find(family=family, site=site.name)
                    if family in site.adapter_families
                    else []
                )
                if len(found) > 1:
                    raise CompilationError(
                        f"several access adapters are registered at site {site.name}; "
                        "a provider binding must choose one",
                        code="ambiguous_adapter",
                        details={
                            "family": family.value,
                            "candidates": [f"{e.name}@{e.version}" for e in found],
                        },
                    )
                if found:
                    bound[family] = found[0]
            else:
                found = self._registry.find(family=family, site=site.name)
                if not found:
                    raise CompilationError(
                        f"no {family.value} adapter is registered at site {site.name}",
                        code="adapter_not_registered",
                        details={"family": family.value, "site": site.name},
                    )
                if len(found) > 1:
                    raise CompilationError(
                        f"several {family.value} adapters are registered at site {site.name}; "
                        "a provider binding must choose one",
                        code="ambiguous_adapter",
                        details={
                            "family": family.value,
                            "candidates": [f"{e.name}@{e.version}" for e in found],
                        },
                    )
                bound[family] = found[0]
        return bound

    # -- site-to-site route matrices ------------------------------------------------

    def _resolve_matrices(
        self,
        revision: TopologyRevision,
        topology: Any,
        site: Any,
        reservation: ReservationRecord,
        window: TimeWindow,
    ) -> dict[str, RouteMatrix]:
        """The validated route matrix of every site-to-site link (empty for a topology with
        none). Runs after allocation so destinations can be checked against the subnets
        actually allocated; any failure rolls the compile back."""
        links = [link for link in topology.links if link.type in TUNNEL_LINK_TYPES]
        if not links:
            return {}
        context = self._address_space.matrix_context_for(reservation.id)
        matrices: dict[str, RouteMatrix] = {}
        for link in links:
            enclave, peer = planner.tunnel_ends(topology, link)
            matrices[link.id] = resolve_route_matrix(
                self._route_matrices,
                RouteMatrixRequest(
                    topology=topology,
                    link=link,
                    enclave=enclave,
                    peer=peer,
                    reservation=reservation,
                    window=window,
                    range_prefixes=context.range_prefixes,
                    context=context,
                ),
                policy=self._access_policy,
                now=self._clock.now(),
                revision_id=revision.id,
            )
        return matrices

    def _resolve_connections(
        self,
        revision: TopologyRevision,
        tenant: str,
        *,
        connection: str | ConnectionRef | None,
        vpn_gateway: ConnectionRef | None,
        connections: Mapping[str, ConnectionRef] | None,
    ) -> tuple[dict[str, ConnectionRef], str | None]:
        out: dict[str, ConnectionRef] = {}
        if connections is not None:
            for key, ref in sorted(connections.items()):
                if key != ref.connection_type:
                    raise CompilationError(
                        f"connection key {key!r} does not match reference type "
                        f"{ref.connection_type!r}",
                        code="connection_type_mismatch",
                        source_revision_id=revision.id,
                        details={"expected": key, "actual": ref.connection_type},
                    )
                out[key] = ref

        def _put(ref: ConnectionRef) -> None:
            existing = out.get(ref.connection_type)
            if existing is not None and existing != ref:
                raise CompilationError(
                    f"conflicting {ref.connection_type!r} connections supplied to compile",
                    code="connection_conflict",
                    source_revision_id=revision.id,
                    details={"connection_type": ref.connection_type},
                )
            out[ref.connection_type] = ref

        if vpn_gateway is not None:
            if vpn_gateway.connection_type != "vpn_gateway":
                raise CompilationError(
                    "vpn_gateway connection reference must have connection_type 'vpn_gateway'",
                    code="connection_type_mismatch",
                    source_revision_id=revision.id,
                    details={"expected": "vpn_gateway", "actual": vpn_gateway.connection_type},
                )
            _put(vpn_gateway)

        connection_id: str | None = None
        if isinstance(connection, ConnectionRef):
            connection_id = connection.connection_id
            _put(connection)
        elif isinstance(connection, str):
            connection_id = connection
            if self._connection_resolver is not None:
                _put(self._connection_resolver(tenant, connection))
        return out, connection_id

    def _resolve_grants(
        self,
        revision: TopologyRevision,
        topology: Any,
        reservation: ReservationRecord,
        window: TimeWindow,
        grants: tuple[AccessGrantSpec, ...],
    ) -> tuple[planner.ResolvedGrant, ...]:
        scope = self._address_space.scope(reservation.id, topology, client_pool="10.99.0.0/24")
        now = self._clock.now()
        max_end = now + timedelta(seconds=self._access_policy.max_ttl_seconds)
        expires_at = min(window.end, max_end)
        if expires_at <= now:
            raise CompilationError(
                "reservation window ends in the past; access grants cannot be issued",
                code="access_grant_invalid",
                source_revision_id=revision.id,
            )
        resolved: list[planner.ResolvedGrant] = []
        for spec in grants:
            prefixes: list[str] = []
            unassignable: list[str] = []
            for target_node in spec.targets:
                target_routes = scope.targets.get(target_node, ())
                if not target_routes:
                    unassignable.append(target_node)
                else:
                    prefixes.extend(r.prefix for r in target_routes)
            if unassignable or not prefixes:
                raise CompilationError(
                    f"access grant for {spec.principal} names nodes with no assignable VPN route",
                    code="access_grant_invalid",
                    source_revision_id=revision.id,
                    details={"principal": spec.principal, "unassignable_targets": unassignable},
                )
            resolved.append(
                planner.ResolvedGrant(
                    spec=spec,
                    routes=tuple(sorted(set(prefixes))),
                    expires_at=expires_at,
                )
            )
        return tuple(resolved)

    # -- operation support ----------------------------------------------------------

    def _require_supported_operations(
        self,
        revision: TopologyRevision,
        topology: Any,
        site: Any,
        placement: Any,
        bound: dict[AdapterFamily, RegisteredAdapter],
        *,
        grant_specs: Sequence[AccessGrantSpec] = (),
        vpn_gateway: ConnectionRef | None = None,
    ) -> None:
        """Reject, before any reservation or allocation, a plan that would ask a bound
        adapter for an operation its manifest does not declare (plan §3 "reject invalid
        plans before side effects"; safety invariants 1-2: fail closed, no silent
        fallback). Without this a container node or routed link on an ESXi site would
        reserve resources and run earlier steps, then fail at execution with
        ``unsupported_operation`` after side effects. Every provisioning step, compensation
        and teardown step is covered."""
        offenders = planner.unsupported_operations(
            topology,
            site,
            placement,
            bound,
            grant_specs=grant_specs,
            vpn_gateway=vpn_gateway,
        )
        if not offenders:
            return
        raise CompilationError(
            f"the plan for site {site.name} needs operations its bound adapters do not "
            "support; no substitution is made (fail closed)",
            code="unsupported_operation",
            source_revision_id=revision.id,
            details={
                "site": site.name,
                "unsupported": [
                    {
                        "element": o.element,
                        "operation": o.operation,
                        "family": o.family.value,
                        "adapter": o.adapter,
                    }
                    for o in offenders
                ],
            },
        )

    # -- reservation ----------------------------------------------------------------

    @staticmethod
    def _require_valid_grants(
        revision: TopologyRevision, grants: Sequence[AccessGrantSpec]
    ) -> tuple[AccessGrantSpec, ...]:
        """Requested grantees must name nodes of the revision and not repeat (fail closed)."""
        node_ids = {n.id for n in revision.topology.nodes}
        seen: set[tuple[str, str]] = set()
        for grant in grants:
            unknown = sorted(set(grant.targets) - node_ids)
            if unknown:
                raise CompilationError(
                    f"access grant for {grant.principal} names nodes the topology does not have",
                    code="access_grant_invalid",
                    source_revision_id=revision.id,
                    details={"principal": grant.principal, "unknown_targets": unknown},
                )
            key = (grant.principal, grant.kind.value)
            if key in seen:
                raise CompilationError(
                    f"{grant.principal} has more than one {grant.kind.value} grant",
                    code="access_grant_invalid",
                    source_revision_id=revision.id,
                    details={"principal": grant.principal, "reason": "duplicate"},
                )
            seen.add(key)
        return tuple(sorted(grants, key=lambda g: (g.principal, g.kind)))

    def _reservation_request(
        self,
        revision: TopologyRevision,
        site: Any,
        topology: Any,
        window: TimeWindow,
        actor: str,
        owner: str | None,
        project: str | None,
        idempotency_key: str | None,
        grants: tuple[AccessGrantSpec, ...] = (),
        expiry: ExpiryPolicy = DEFAULT_EXPIRY_POLICY,
    ) -> ReservationRequest:
        claims: list[ResourceClaim] = []
        for node in topology.nodes:
            if not is_physical(node):
                continue
            device = device_of(node)
            kind = device_kind(site, device)
            if kind is None:  # pragma: no cover - placement already rejected this
                raise CompilationError(
                    f"site {site.name} has no device {device!r}",
                    code="revision_invalid",
                    source_revision_id=revision.id,
                )
            claims.append(ResourceClaim(kind=kind, resource_id=device))
        return ReservationRequest(
            tenant=topology.tenant,
            owner=owner or actor,
            project=project,
            site=site.name,
            window=window,
            compute=placement_mod.total_compute(topology, site),
            resources=tuple(claims),
            access_grants=grants,
            expiry=expiry,
            topology_revision_id=revision.id,
            idempotency_key=idempotency_key,
            correlation_id=None,
        )

    def _rollback(self, reservation: ReservationRecord, actor: str) -> str | None:
        """Release the reservation and every allocation it holds. Returns ``None`` on a
        clean release, or a short failure code if the release itself failed (the
        reservation then still holds its resources and the caller must fail closed)."""
        if not reservation.is_held:
            return None
        try:
            self._reservations.release(reservation.id, actor=actor, reason="compile rolled back")
            return None
        except CyberRangeError as exc:
            return exc.code
        except Exception:
            return "release_error"

    # -- misc -----------------------------------------------------------------------

    @staticmethod
    def _revision_ref(revision: TopologyRevision) -> RevisionRef:
        return RevisionRef(
            id=revision.id,
            number=revision.number if revision.number is not None else 1,
            content_hash=revision.content_hash,
        )

    def _emit(
        self,
        actor: str,
        correlation_id: str,
        outcome: AuditOutcome,
        revision: TopologyRevision,
        code: str | None,
        *,
        reservation_id: str | None = None,
        plan_id: str | None = None,
    ) -> None:
        details: dict[str, Any] = {
            "revision_id": revision.id,
            "content_hash": revision.content_hash,
        }
        if code is not None:
            details["error"] = code
        if reservation_id is not None:
            details["reservation_id"] = reservation_id
        if plan_id is not None:
            details["plan_id"] = plan_id
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action="compiler.compile",
                subject_type="topology_revision",
                subject_id=revision.id,
                tenant=revision.tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )
