"""Virtualization IPAM service: virtual networking inventory, IP scanner, tracker, subnetting,
conflict detection/resolution, IP tagging, and strict per-user IP ranges for provisioning.

Safety invariants:
* Fail closed (Invariant 1): provisioning refuses any user lacking an assigned tagged IP range
  (``user_ip_range_required``) or whose assigned range is exhausted (``user_ip_range_exhausted``);
  overlapping user ranges on the same scope are refused (``user_range_overlap``).
* No secrets (Invariants 8 & 13): all tags, descriptions, hostnames, and notes are screened.
* Tenant scope (Invariant 16): non-admin callers only see their own tenant's user IP ranges
  and tagged allocations; platform-wide infrastructure (switches, dSwitches, port groups,
  unmanaged VMs, host VMkernel IPs) is restricted to platform administrators.
* Audit trail: every mutating operation emits an :class:`~cyberrange.domain.AuditEvent`.
"""

from __future__ import annotations

import ipaddress
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    Plane,
    PolicyDeniedError,
    Topology,
)
from cyberrange.inventory import Allocation, AllocationKind, AllocationService
from cyberrange.inventory.ipam import IpNetwork, first_free_subnet
from cyberrange.ipam.calculator import (
    calculate_subnet,
    compute_subnet_utilization,
    plan_subnet_split,
)
from cyberrange.ipam.models import (
    ConflictClaimant,
    ConflictKind,
    ConflictResolutionAction,
    ConflictStatus,
    IpAddressStatus,
    IpamAddress,
    IpamConflict,
    IpamScanRun,
    IpamSubnet,
    IpamSummary,
    PlannedSplitBlock,
    SubnetCalculation,
    SubnetWithUtilization,
    VirtualNetworksReport,
    VirtualPortGroupRow,
    VirtualSwitchRow,
    VlanSummaryRow,
    normalize_cidr,
    normalize_ip,
    normalize_tags,
)
from cyberrange.ipam.store import IpamStore
from cyberrange.providers.esxi import SwitchType, VSphereMonitorSnapshot


@dataclass(frozen=True)
class MonitoredPlatformView:
    """Narrow read-only view of one monitored virtualization platform and its latest snapshot."""

    platform_id: str
    platform_name: str
    simulated: bool
    linked_site: str | None
    snapshot: VSphereMonitorSnapshot | None


@runtime_checkable
class VirtualizationSnapshotSource(Protocol):
    """Read-only source of monitored virtualization platforms and their latest snapshots."""

    def list_platform_snapshots(
        self, *, platform_id: str | None = None
    ) -> tuple[MonitoredPlatformView, ...]: ...


@dataclass(frozen=True)
class ResolvedUserSubnet:
    """A concrete subnet carved from a user's assigned tagged IP range for provisioning."""

    subnet: IpNetwork
    user_range: IpamSubnet


class IpamService:
    """Core SolarWinds-inspired IPAM service integrated with Virtualization & Provisioning."""

    def __init__(
        self,
        *,
        store: IpamStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        allocations: AllocationService | None = None,
        virtualization: VirtualizationSnapshotSource | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._allocations = allocations
        self._virtualization = virtualization
        self._lock = threading.RLock()

    def attach_virtualization(self, source: VirtualizationSnapshotSource) -> None:
        """Bind the virtualization snapshot source after both services are constructed."""
        self._virtualization = source

    # ------------------------------------------------------------------ audit helper

    def _emit(
        self,
        *,
        actor: str,
        tenant: str | None,
        action: str,
        subject_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        reason: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        meta = dict(details or {})
        if reason is not None:
            meta["reason"] = reason
        self._audit.append(
            AuditEvent(
                id=self._ids.new_id(IdPrefix.AUDIT_EVENT),
                timestamp=self._clock.now(),
                actor=actor,
                tenant=tenant or "platform",
                action=action,
                subject_type="ipam",
                subject_id=subject_id,
                outcome=outcome,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                details=meta,
            )
        )

    # ------------------------------------------------------------------ helpers

    def _live_subnet_allocations(self) -> tuple[Allocation, ...]:
        if self._allocations is None:
            return ()
        return self._allocations.list(kind=AllocationKind.SUBNET)

    def _sync_released_reservations(self) -> None:
        """Reconcile any RESERVED IPAM address whose reservation is no longer live."""
        if self._allocations is None:
            return
        live_res_ids = {a.reservation_id for a in self._allocations.list()}
        now = self._clock.now()
        for addr in self._store.list_addresses():
            if (
                addr.status is IpAddressStatus.RESERVED
                and addr.reservation_id is not None
                and addr.reservation_id not in live_res_ids
            ):
                released = addr.evolve(
                    status=IpAddressStatus.AVAILABLE,
                    reservation_id=None,
                    instance_id=None,
                    component_id=None,
                    asset_kind=None,
                    asset_id=None,
                    asset_name=None,
                    updated_at=now,
                )
                self._store.put_address(released)

    def _best_subnet_for_ip(self, ip_str: str, subnets: Sequence[IpamSubnet]) -> IpamSubnet | None:
        """Return the most-specific (longest prefix) subnet containing ``ip_str``."""
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            return None
        matches: list[tuple[int, IpamSubnet]] = []
        for sub in subnets:
            net = ipaddress.ip_network(sub.cidr, strict=True)
            if net.version == addr.version and addr in net:
                matches.append((net.prefixlen, sub))
        if not matches:
            return None
        matches.sort(key=lambda item: (-item[0], item[1].id))
        return matches[0][1]

    def _check_user_range_overlap(
        self,
        *,
        cidr: str,
        tenant: str | None,
        site: str | None,
        plane: Plane | None,
        assigned_user: str | None,
        ignore_subnet_id: str | None = None,
    ) -> None:
        """Fail closed if a user-assigned IP range overlaps another user's assigned range."""
        if assigned_user is None:
            return
        cand = ipaddress.ip_network(cidr, strict=True)
        for existing in self._store.list_subnets():
            if existing.id == ignore_subnet_id or existing.assigned_user is None:
                continue
            if existing.assigned_user.lower() == assigned_user.lower():
                continue
            if tenant and existing.tenant and existing.tenant != tenant:
                continue
            if site and existing.site and existing.site != site:
                continue
            if plane and existing.plane and existing.plane is not plane:
                continue
            ex_net = ipaddress.ip_network(existing.cidr, strict=True)
            if ex_net.version == cand.version and ex_net.overlaps(cand):
                raise ConflictError(
                    f"user IP range {cidr} overlaps range {existing.cidr} already assigned to "
                    f"{existing.assigned_user}",
                    code="user_range_overlap",
                    details={
                        "cidr": cidr,
                        "conflicting_subnet_id": existing.id,
                        "conflicting_cidr": existing.cidr,
                        "conflicting_user": existing.assigned_user,
                    },
                )

    # ------------------------------------------------------------------ subnets & user ranges

    def create_subnet(
        self,
        *,
        actor: str,
        name: str,
        cidr: str,
        tenant: str | None = None,
        parent_id: str | None = None,
        is_supernet: bool = False,
        site: str | None = None,
        platform_id: str | None = None,
        plane: Plane | None = None,
        vlan_id: int | None = None,
        switch_name: str | None = None,
        portgroup_name: str | None = None,
        gateway: str | None = None,
        assigned_user: str | None = None,
        tags: Sequence[str] = (),
        description: str = "",
        auto_discovered: bool = False,
        warn_threshold_percent: int = 80,
        critical_threshold_percent: int = 95,
    ) -> IpamSubnet:
        with self._lock:
            canonical = normalize_cidr(cidr)
            net = ipaddress.ip_network(canonical, strict=True)
            if parent_id is not None:
                parent = self._store.get_subnet(parent_id)
                parent_net = ipaddress.ip_network(parent.cidr, strict=True)
                if net.version != parent_net.version or not net.subnet_of(parent_net):  # type: ignore[arg-type]
                    raise DomainValidationError(
                        f"subnet {canonical} is not inside parent supernet {parent.cidr}",
                        code="subnet_outside_parent",
                        details={"cidr": canonical, "parent_cidr": parent.cidr},
                    )
            if is_supernet and assigned_user is not None:
                raise DomainValidationError(
                    "a supernet cannot be assigned to a single user; split into a user range",
                    code="supernet_cannot_assign_user",
                )
            self._check_user_range_overlap(
                cidr=canonical,
                tenant=tenant,
                site=site,
                plane=plane,
                assigned_user=assigned_user,
            )
            now = self._clock.now()
            subnet = IpamSubnet(
                id=self._ids.new_id(IdPrefix.IPAM_SUBNET),
                name=name,
                cidr=canonical,
                tenant=tenant,
                parent_id=parent_id,
                is_supernet=is_supernet,
                site=site,
                platform_id=platform_id,
                plane=plane,
                vlan_id=vlan_id,
                switch_name=switch_name,
                portgroup_name=portgroup_name,
                gateway=gateway,
                assigned_user=assigned_user,
                tags=tuple(tags),
                description=description,
                auto_discovered=auto_discovered,
                warn_threshold_percent=warn_threshold_percent,
                critical_threshold_percent=critical_threshold_percent,
                created_at=now,
                updated_at=now,
                created_by=actor,
            )
            self._store.put_subnet(subnet)
            self._recompute_subnet_conflicts()
            self._emit(
                actor=actor,
                tenant=tenant,
                action="ipam.subnet.create",
                subject_id=subnet.id,
                details={
                    "cidr": subnet.cidr,
                    "assigned_user": subnet.assigned_user,
                    "tags": list(subnet.tags),
                },
            )
            return subnet

    def update_subnet(
        self,
        subnet_id: str,
        *,
        actor: str,
        name: str | None = None,
        description: str | None = None,
        tenant: str | None = ...,  # type: ignore[assignment]
        site: str | None = ...,  # type: ignore[assignment]
        platform_id: str | None = ...,  # type: ignore[assignment]
        plane: Plane | None = ...,  # type: ignore[assignment]
        vlan_id: int | None = ...,  # type: ignore[assignment]
        switch_name: str | None = ...,  # type: ignore[assignment]
        portgroup_name: str | None = ...,  # type: ignore[assignment]
        gateway: str | None = ...,  # type: ignore[assignment]
        assigned_user: str | None = ...,  # type: ignore[assignment]
        tags: Sequence[str] | None = None,
        warn_threshold_percent: int | None = None,
        critical_threshold_percent: int | None = None,
    ) -> IpamSubnet:
        with self._lock:
            current = self._store.get_subnet(subnet_id)
            next_tenant = current.tenant if tenant is ... else tenant
            next_site = current.site if site is ... else site
            next_plane = current.plane if plane is ... else plane
            next_user = current.assigned_user if assigned_user is ... else assigned_user
            if current.is_supernet and next_user is not None:
                raise DomainValidationError(
                    "a supernet cannot be assigned directly to a single user",
                    code="supernet_cannot_assign_user",
                )
            self._check_user_range_overlap(
                cidr=current.cidr,
                tenant=next_tenant,
                site=next_site,
                plane=next_plane,
                assigned_user=next_user,
                ignore_subnet_id=current.id,
            )
            # Strip old auto user tag if user changed
            base_tags = list(current.tags if tags is None else tags)
            if (
                current.assigned_user is not None
                and next_user != current.assigned_user
                and tags is None
            ):
                old_tag = f"user:{current.assigned_user.lower()}"
                base_tags = [t for t in base_tags if t != old_tag]
            updated = current.evolve(
                name=current.name if name is None else name,
                description=current.description if description is None else description,
                tenant=next_tenant,
                site=next_site,
                platform_id=current.platform_id if platform_id is ... else platform_id,
                plane=next_plane,
                vlan_id=current.vlan_id if vlan_id is ... else vlan_id,
                switch_name=current.switch_name if switch_name is ... else switch_name,
                portgroup_name=current.portgroup_name if portgroup_name is ... else portgroup_name,
                gateway=current.gateway if gateway is ... else gateway,
                assigned_user=next_user,
                tags=normalize_tags(base_tags),
                warn_threshold_percent=(
                    current.warn_threshold_percent
                    if warn_threshold_percent is None
                    else warn_threshold_percent
                ),
                critical_threshold_percent=(
                    current.critical_threshold_percent
                    if critical_threshold_percent is None
                    else critical_threshold_percent
                ),
                updated_at=self._clock.now(),
            )
            self._store.put_subnet(updated)
            self._recompute_subnet_conflicts()
            self._emit(
                actor=actor,
                tenant=updated.tenant,
                action="ipam.subnet.update",
                subject_id=updated.id,
                details={
                    "assigned_user": updated.assigned_user,
                    "tags": list(updated.tags),
                },
            )
            return updated

    def delete_subnet(self, subnet_id: str, *, actor: str) -> None:
        with self._lock:
            current = self._store.get_subnet(subnet_id)
            net = ipaddress.ip_network(current.cidr, strict=True)
            for alloc in self._live_subnet_allocations():
                try:
                    alloc_net = ipaddress.ip_network(alloc.value, strict=False)
                except ValueError:
                    continue
                if alloc_net.version == net.version and alloc_net.overlaps(net):
                    raise ConflictError(
                        f"cannot delete subnet {current.cidr}: live reservation "
                        f"{alloc.reservation_id} holds {alloc.value}",
                        code="subnet_in_use",
                        details={
                            "subnet_id": current.id,
                            "reservation_id": alloc.reservation_id,
                        },
                    )
            self._store.delete_subnet(subnet_id)
            self._recompute_subnet_conflicts()
            self._emit(
                actor=actor,
                tenant=current.tenant,
                action="ipam.subnet.delete",
                subject_id=subnet_id,
                details={"cidr": current.cidr},
            )

    def split_subnet(
        self,
        subnet_id: str,
        *,
        actor: str,
        target_prefix: int,
        name_prefix: str | None = None,
        tags: Sequence[str] = (),
    ) -> tuple[IpamSubnet, ...]:
        """Convert a subnet/supernet into child subnets of ``/target_prefix``."""
        with self._lock:
            parent = self._store.get_subnet(subnet_id)
            if parent.assigned_user is not None:
                raise ConflictError(
                    "cannot split a range currently assigned to a user; unassign it first",
                    code="subnet_assigned_to_user",
                )
            existing = self._store.list_subnets()
            planned = plan_subnet_split(
                parent.cidr,
                target_prefix,
                existing,
                ignore_subnet_id=parent.id,
            )
            blocked = [b.cidr for b in planned if not b.available]
            if blocked:
                raise ConflictError(
                    f"split blocked by overlapping subnets: {', '.join(blocked[:5])}",
                    code="split_overlap",
                    details={"blocked_cidrs": blocked[:10]},
                )
            if not parent.is_supernet:
                parent = parent.evolve(is_supernet=True, updated_at=self._clock.now())
                self._store.put_subnet(parent)
            base_name = (name_prefix or parent.name).strip()
            merged_tags = normalize_tags([*parent.tags, *tags])
            created: list[IpamSubnet] = []
            now = self._clock.now()
            for idx, block in enumerate(planned, start=1):
                child = IpamSubnet(
                    id=self._ids.new_id(IdPrefix.IPAM_SUBNET),
                    name=f"{base_name}-{idx:02d}",
                    cidr=block.cidr,
                    tenant=parent.tenant,
                    parent_id=parent.id,
                    is_supernet=False,
                    site=parent.site,
                    platform_id=parent.platform_id,
                    plane=parent.plane,
                    vlan_id=parent.vlan_id,
                    switch_name=parent.switch_name,
                    portgroup_name=parent.portgroup_name,
                    tags=merged_tags,
                    description=f"Split from {parent.cidr}",
                    warn_threshold_percent=parent.warn_threshold_percent,
                    critical_threshold_percent=parent.critical_threshold_percent,
                    created_at=now,
                    updated_at=now,
                    created_by=actor,
                )
                self._store.put_subnet(child)
                created.append(child)
            self._emit(
                actor=actor,
                tenant=parent.tenant,
                action="ipam.subnet.split",
                subject_id=parent.id,
                details={
                    "parent_cidr": parent.cidr,
                    "target_prefix": target_prefix,
                    "created_count": len(created),
                },
            )
            return tuple(created)

    def list_subnets(
        self,
        *,
        tenant: str | None = None,
        platform_id: str | None = None,
        site: str | None = None,
        plane: Plane | None = None,
        vlan_id: int | None = None,
        assigned_user: str | None = None,
        tag: str | None = None,
        q: str | None = None,
        user_ranges_only: bool = False,
    ) -> tuple[SubnetWithUtilization, ...]:
        self._sync_released_reservations()
        all_subnets = self._store.list_subnets()
        addresses = self._store.list_addresses()
        live_cidrs = tuple(a.value for a in self._live_subnet_allocations())
        children_count: dict[str, int] = {}
        for sub in all_subnets:
            if sub.parent_id:
                children_count[sub.parent_id] = children_count.get(sub.parent_id, 0) + 1

        needle = q.strip().lower() if q else ""
        tag_filter = tag.strip().lower() if tag else ""
        user_filter = assigned_user.strip().lower() if assigned_user else ""

        rows: list[SubnetWithUtilization] = []
        for sub in all_subnets:
            if tenant is not None and sub.tenant != tenant:
                continue
            if platform_id is not None and sub.platform_id != platform_id:
                continue
            if site is not None and sub.site != site:
                continue
            if plane is not None and sub.plane is not plane:
                continue
            if vlan_id is not None and sub.vlan_id != vlan_id:
                continue
            if user_ranges_only and sub.assigned_user is None:
                continue
            if user_filter and (sub.assigned_user or "").lower() != user_filter:
                continue
            if tag_filter and tag_filter not in sub.tags:
                continue
            if needle:
                hay = " ".join(
                    filter(
                        None,
                        [
                            sub.id,
                            sub.name,
                            sub.cidr,
                            sub.tenant,
                            sub.site,
                            sub.switch_name,
                            sub.portgroup_name,
                            sub.assigned_user,
                            str(sub.vlan_id) if sub.vlan_id is not None else None,
                            sub.description,
                            " ".join(sub.tags),
                        ],
                    )
                ).lower()
                if needle not in hay:
                    continue
            util = compute_subnet_utilization(sub, addresses, live_allocated_cidrs=live_cidrs)
            rows.append(
                SubnetWithUtilization(
                    subnet=sub,
                    utilization=util,
                    child_count=children_count.get(sub.id, 0),
                )
            )
        return tuple(rows)

    def get_subnet(self, subnet_id: str) -> SubnetWithUtilization:
        self._sync_released_reservations()
        sub = self._store.get_subnet(subnet_id)
        all_subnets = self._store.list_subnets()
        addresses = self._store.list_addresses()
        live_cidrs = tuple(a.value for a in self._live_subnet_allocations())
        child_count = sum(1 for s in all_subnets if s.parent_id == sub.id)
        return SubnetWithUtilization(
            subnet=sub,
            utilization=compute_subnet_utilization(sub, addresses, live_allocated_cidrs=live_cidrs),
            child_count=child_count,
        )

    def calculate_and_plan(
        self, cidr: str, *, split_prefix: int | None = None
    ) -> tuple[SubnetCalculation, tuple[PlannedSplitBlock, ...]]:
        """Run the SolarWinds-style IP Subnetting & Planning calculator."""
        calc = calculate_subnet(cidr)
        blocks: tuple[PlannedSplitBlock, ...] = ()
        if split_prefix is not None:
            blocks = plan_subnet_split(calc.cidr, split_prefix, self._store.list_subnets())
        return calc, blocks

    # ------------------------------------------------------------------ strict provisioning

    def resolve_subnet_for_user(
        self,
        *,
        tenant: str,
        user: str,
        site: str,
        plane: Plane,
        prefix_length: int,
        used_subnets: Sequence[IpNetwork],
        pool_networks: Sequence[IpNetwork] = (),
        max_prefix_length: int | None = None,
        aliases: Sequence[str] = (),
    ) -> ResolvedUserSubnet:
        """Strictly select a free subnet inside ``user``'s assigned tagged IP range.

        Fail closed (decision A1, Invariant 1):
        * If ``user`` has no assigned tagged IP range matching ``(tenant, site, plane)``,
          raises :class:`PolicyDeniedError` with ``code="user_ip_range_required"``.
        * If every assigned range is full or incompatible with ``/prefix_length`` / site pools,
          raises :class:`ConflictError` with ``code="user_ip_range_exhausted"``.
        """
        user_keys = {user.strip().lower()} | {a.strip().lower() for a in aliases if a and a.strip()}
        candidates: list[IpamSubnet] = []
        for sub in self._store.list_subnets():
            if sub.assigned_user is None or sub.is_supernet:
                continue
            if sub.assigned_user.lower() not in user_keys:
                continue
            if sub.tenant is not None and sub.tenant != tenant:
                continue
            if sub.site is not None and sub.site != site:
                continue
            if sub.plane is not None and sub.plane is not plane:
                continue
            candidates.append(sub)

        if not candidates:
            raise PolicyDeniedError(
                f"user {user!r} in tenant {tenant!r} has no assigned tagged IP range for "
                f"plane {plane.value!r} at site {site!r}; assign a tagged IP range in "
                "Virtualization -> IPAM before provisioning",
                code="user_ip_range_required",
                details={
                    "user": user,
                    "tenant": tenant,
                    "site": site,
                    "plane": plane.value,
                },
            )

        # Prefer plane-specific ranges first, then deterministic CIDR order
        candidates.sort(key=lambda s: (0 if s.plane is plane else 1, s.cidr, s.id))
        # Candidate prefix lengths: if a user's range is smaller or equal to the requested
        # default prefix (e.g. a /24 assigned to a user on a /20 pool), carve smaller subnets
        # (up to the site pool's allowed max_prefix_length, e.g. /27 or /28) so one user range
        # can host multiple segments while still strictly staying inside their tagged range.
        upper = max_prefix_length if max_prefix_length is not None else prefix_length
        for user_range in candidates:
            user_net = ipaddress.ip_network(user_range.cidr, strict=True)
            if pool_networks and not any(
                user_net.version == p.version and user_net.subnet_of(p)  # type: ignore[arg-type]
                for p in pool_networks
            ):
                continue
            if user_net.prefixlen >= prefix_length and upper > user_net.prefixlen:
                prefixes_to_try = [
                    p
                    for p in (
                        min(upper, max(prefix_length, user_net.prefixlen + 4)),
                        upper,
                        prefix_length,
                    )
                    if user_net.prefixlen <= p <= upper
                ]
            else:
                prefixes_to_try = [prefix_length]
                if upper > prefix_length:
                    prefixes_to_try.append(min(upper, prefix_length + 3))
                    if upper not in prefixes_to_try:
                        prefixes_to_try.append(upper)
            for cand_prefix in dict.fromkeys(prefixes_to_try):
                chosen = first_free_subnet(user_net, cand_prefix, used_subnets)
                if chosen is not None:
                    return ResolvedUserSubnet(subnet=chosen, user_range=user_range)

        raise ConflictError(
            f"assigned tagged IP range(s) for user {user!r} on plane {plane.value!r} "
            f"cannot allocate a free /{prefix_length} subnet",
            code="user_ip_range_exhausted",
            details={
                "user": user,
                "tenant": tenant,
                "site": site,
                "plane": plane.value,
                "prefix_length": prefix_length,
                "assigned_ranges": [c.cidr for c in candidates],
            },
        )

    def record_provisioned_allocations(
        self,
        *,
        tenant: str,
        user: str,
        site: str,
        reservation_id: str,
        allocations: Sequence[Allocation],
        topology: Topology,
        matched_ranges: dict[str, IpamSubnet],
    ) -> tuple[IpamAddress, ...]:
        """Track concrete per-component IPs carved from the user's tagged IP range(s)."""
        with self._lock:
            now = self._clock.now()
            created: list[IpamAddress] = []
            # Map segment purpose -> attached nodes (deterministic order)
            segment_nodes_map: dict[str, list[str]] = {}
            for link in topology.links:
                eps = sorted({ep.node for ep in link.endpoints})
                segment_nodes_map.setdefault(link.id, []).extend(eps)
                for ep_node in eps:
                    segment_nodes_map.setdefault(ep_node, []).extend(
                        [other for other in eps if other != ep_node]
                    )

            for alloc in allocations:
                if alloc.kind is not AllocationKind.SUBNET:
                    continue
                net = ipaddress.ip_network(alloc.value, strict=False)
                user_range = matched_ranges.get(alloc.purpose)
                base_tags = list(user_range.tags) if user_range is not None else []
                base_tags.extend(
                    [
                        f"user:{user.lower()}",
                        f"reservation:{reservation_id.lower()}",
                        f"site:{site.lower()}",
                    ]
                )
                if alloc.plane is not None:
                    base_tags.append(f"plane:{alloc.plane.value}")
                norm_tags = normalize_tags(base_tags)

                targets = sorted(set(segment_nodes_map.get(alloc.purpose, ())))
                if not targets:
                    targets = [alloc.purpose]
                for idx, comp_id in enumerate(targets, start=1):
                    # Pick deterministic host IP inside the allocated subnet (.10, .11, ...)
                    host_offset = min(max(1, net.num_addresses - 2), 9 + idx)
                    ip_str = str(net.network_address + host_offset)
                    existing = self._store.find_address_by_ip(ip_str)
                    addr_id = (
                        existing.id
                        if existing is not None
                        else self._ids.new_id(IdPrefix.IPAM_ADDRESS)
                    )
                    first_seen = existing.first_seen_at if existing is not None else now
                    rec = IpamAddress(
                        id=addr_id,
                        ip=ip_str,
                        subnet_id=user_range.id if user_range is not None else None,
                        tenant=tenant,
                        status=IpAddressStatus.RESERVED,
                        hostname=comp_id,
                        asset_kind="reservation",
                        asset_id=f"{reservation_id}:{comp_id}",
                        asset_name=comp_id,
                        platform_id=user_range.platform_id if user_range is not None else None,
                        switch_name=user_range.switch_name if user_range is not None else None,
                        portgroup_name=alloc.purpose,
                        vlan_id=user_range.vlan_id if user_range is not None else None,
                        reservation_id=reservation_id,
                        component_id=comp_id,
                        assigned_user=user,
                        tags=norm_tags,
                        description=f"Provisioned component {comp_id} in {alloc.value}",
                        first_seen_at=first_seen,
                        last_seen_at=now,
                        updated_at=now,
                    )
                    self._store.put_address(rec)
                    created.append(rec)
            return tuple(created)

    def assign_user_ranges_from_site(
        self,
        *,
        actor: str,
        tenant: str,
        user: str,
        site: Any,
        tags: Sequence[str] = (),
    ) -> tuple[IpamSubnet, ...]:
        """Carve one non-overlapping tagged IP range per plane pool of ``site`` for ``user``."""
        with self._lock:
            created: list[IpamSubnet] = []
            existing_user_nets = [
                ipaddress.ip_network(s.cidr, strict=True)
                for s in self._store.list_subnets()
                if s.assigned_user is not None and not s.is_supernet
            ]
            for pool in site.network.ip_pools:
                if not pool.serves(tenant):
                    continue
                pool_net = pool.network
                # Pick a clean slice inside the pool leaving plenty of room for multiple users
                if pool_net.prefixlen <= 16:
                    slice_prefix = min(pool.prefix_bounds[0], max(pool_net.prefixlen + 4, 20))
                elif pool_net.prefixlen <= 20:
                    slice_prefix = min(pool.prefix_bounds[0], max(pool_net.prefixlen + 4, 24))
                else:
                    slice_prefix = pool.prefix_bounds[0]
                chosen = first_free_subnet(pool_net, slice_prefix, existing_user_nets)
                if chosen is None:
                    raise ConflictError(
                        f"cannot carve a /{slice_prefix} user IP range from pool {pool.name}",
                        code="pool_exhausted",
                    )
                existing_user_nets.append(chosen)
                sub = self.create_subnet(
                    actor=actor,
                    name=f"{user} {pool.plane.value} range ({site.name})",
                    cidr=str(chosen),
                    tenant=tenant,
                    site=site.name,
                    plane=pool.plane,
                    assigned_user=user,
                    tags=normalize_tags(
                        [
                            *tags,
                            f"user:{user.lower()}",
                            f"plane:{pool.plane.value}",
                            f"site:{site.name.lower()}",
                        ]
                    ),
                    description=f"Tagged {pool.plane.value} IP range assigned to {user}",
                )
                created.append(sub)
            return tuple(created)

    # ------------------------------------------------------------------ IP Address Tracker & Search

    def search_addresses(
        self,
        *,
        tenant: str | None = None,
        platform_id: str | None = None,
        subnet_id: str | None = None,
        status: IpAddressStatus | None = None,
        vlan_id: int | None = None,
        assigned_user: str | None = None,
        tag: str | None = None,
        reservation_id: str | None = None,
        q: str | None = None,
    ) -> tuple[IpamAddress, ...]:
        self._sync_released_reservations()
        needle = q.strip().lower() if q else ""
        tag_filter = tag.strip().lower() if tag else ""
        user_filter = assigned_user.strip().lower() if assigned_user else ""
        subnet_net = None
        if subnet_id is not None:
            sub = self._store.get_subnet(subnet_id)
            subnet_net = ipaddress.ip_network(sub.cidr, strict=True)

        out: list[IpamAddress] = []
        for rec in self._store.list_addresses():
            if tenant is not None and rec.tenant != tenant:
                continue
            if platform_id is not None and rec.platform_id != platform_id:
                continue
            if subnet_net is not None:
                addr = ipaddress.ip_address(rec.ip)
                if addr.version != subnet_net.version or addr not in subnet_net:
                    continue
            if status is not None and rec.status is not status:
                continue
            if vlan_id is not None and rec.vlan_id != vlan_id:
                continue
            if reservation_id is not None and rec.reservation_id != reservation_id:
                continue
            if user_filter and (rec.assigned_user or "").lower() != user_filter:
                continue
            if tag_filter and tag_filter not in rec.tags:
                continue
            if needle:
                hay = " ".join(
                    filter(
                        None,
                        [
                            rec.ip,
                            rec.mac_address,
                            rec.hostname,
                            rec.asset_kind,
                            rec.asset_id,
                            rec.asset_name,
                            rec.switch_name,
                            rec.portgroup_name,
                            str(rec.vlan_id) if rec.vlan_id is not None else None,
                            rec.reservation_id,
                            rec.component_id,
                            rec.assigned_user,
                            rec.description,
                            " ".join(rec.tags),
                        ],
                    )
                ).lower()
                if needle not in hay:
                    continue
            out.append(rec)
        return tuple(out)

    def update_address(
        self,
        address_id: str,
        *,
        actor: str,
        status: IpAddressStatus | None = None,
        hostname: str | None = ...,  # type: ignore[assignment]
        assigned_user: str | None = ...,  # type: ignore[assignment]
        tags: Sequence[str] | None = None,
        description: str | None = None,
    ) -> IpamAddress:
        with self._lock:
            current = self._store.get_address(address_id)
            next_user = current.assigned_user if assigned_user is ... else assigned_user
            next_tags = list(current.tags if tags is None else tags)
            if next_user is not None:
                next_tags.append(f"user:{next_user.lower()}")
            updated = current.evolve(
                status=current.status if status is None else status,
                hostname=current.hostname if hostname is ... else hostname,
                assigned_user=next_user,
                tags=normalize_tags(next_tags),
                description=current.description if description is None else description,
                updated_at=self._clock.now(),
            )
            self._store.put_address(updated)
            self._emit(
                actor=actor,
                tenant=updated.tenant,
                action="ipam.address.update",
                subject_id=updated.id,
                details={
                    "ip": updated.ip,
                    "status": updated.status.value,
                    "assigned_user": updated.assigned_user,
                    "tags": list(updated.tags),
                },
            )
            return updated

    # ------------------------------------------------------------ Discovery Scanner & Conflicts

    def scan_virtualization(self, *, actor: str, platform_id: str | None = None) -> IpamScanRun:
        """Read-only IPAM discovery and conflict scan across monitored virtualization platforms."""
        with self._lock:
            started_at = self._clock.now()
            self._sync_released_reservations()
            platforms = (
                self._virtualization.list_platform_snapshots(platform_id=platform_id)
                if self._virtualization is not None
                else ()
            )
            all_subnets = list(self._store.list_subnets())
            subnets_discovered = 0
            seen_ips_by_platform: dict[str, set[str]] = {}
            claimants_by_ip: dict[tuple[str, str], list[ConflictClaimant]] = {}

            for pv in platforms:
                snap = pv.snapshot
                if snap is None:
                    continue
                seen_ips_by_platform[pv.platform_id] = set()

                # 1. Auto-discover subnets declared on port groups
                existing_cidrs = {s.cidr for s in all_subnets}
                for pg in snap.portgroups:
                    if not pg.subnet_cidr:
                        continue
                    try:
                        canonical = normalize_cidr(pg.subnet_cidr)
                    except Exception:
                        continue
                    if canonical not in existing_cidrs:
                        now = self._clock.now()
                        auto_tags = [f"switch:{pg.switch_name.lower()}"]
                        if pg.vlan_id is not None:
                            auto_tags.append(f"vlan:{pg.vlan_id}")
                        if pg.reservation_id is not None:
                            auto_tags.append(f"reservation:{pg.reservation_id.lower()}")
                        sub = IpamSubnet(
                            id=self._ids.new_id(IdPrefix.IPAM_SUBNET),
                            name=f"{pg.name} ({pv.platform_name})",
                            cidr=canonical,
                            platform_id=pv.platform_id,
                            site=pv.linked_site,
                            vlan_id=pg.vlan_id,
                            switch_name=pg.switch_name,
                            portgroup_name=pg.name,
                            tags=normalize_tags(auto_tags),
                            description=f"Auto-discovered from port group {pg.name}",
                            auto_discovered=True,
                            created_at=now,
                            updated_at=now,
                            created_by=actor,
                        )
                        self._store.put_subnet(sub)
                        all_subnets.append(sub)
                        existing_cidrs.add(canonical)
                        subnets_discovered += 1

                # 2. Scan ESXi host VMkernel NICs
                for host in snap.hosts:
                    for vmk in host.vmknics:
                        if not vmk.ip_address:
                            continue
                        try:
                            ip_str = normalize_ip(vmk.ip_address)
                        except Exception:
                            continue
                        seen_ips_by_platform[pv.platform_id].add(ip_str)
                        claimant = ConflictClaimant(
                            asset_kind="host_vmk",
                            asset_id=f"{host.name}:{vmk.device}",
                            asset_name=f"{host.name} ({vmk.device})",
                            mac_address=vmk.mac_address or None,
                            platform_id=pv.platform_id,
                            portgroup_name=vmk.portgroup,
                            vlan_id=vmk.vlan_id,
                        )
                        claimants_by_ip.setdefault((pv.platform_id, ip_str), []).append(claimant)
                        self._upsert_discovered_ip(
                            ip_str=ip_str,
                            platform_id=pv.platform_id,
                            all_subnets=all_subnets,
                            mac_address=vmk.mac_address or None,
                            hostname=host.name,
                            asset_kind="host_vmk",
                            asset_id=f"{host.name}:{vmk.device}",
                            asset_name=f"{host.name} ({vmk.device})",
                            switch_name=vmk.switch_name,
                            portgroup_name=vmk.portgroup,
                            vlan_id=vmk.vlan_id,
                            reservation_id=None,
                            extra_tags=["asset:esxi-host", *(f"svc:{s}" for s in vmk.services)],
                        )

                # 3. Scan VM NICs (provisioned and unmanaged)
                for vm in snap.vms:
                    for nic in vm.nics:
                        for raw_ip in nic.ip_addresses:
                            try:
                                ip_str = normalize_ip(raw_ip)
                            except Exception:
                                continue
                            seen_ips_by_platform[pv.platform_id].add(ip_str)
                            claimant = ConflictClaimant(
                                asset_kind="vm",
                                asset_id=vm.moid,
                                asset_name=vm.name,
                                mac_address=nic.mac_address or None,
                                platform_id=pv.platform_id,
                                portgroup_name=nic.portgroup,
                                vlan_id=nic.vlan_id,
                                reservation_id=vm.reservation_id,
                            )
                            claimants_by_ip.setdefault((pv.platform_id, ip_str), []).append(
                                claimant
                            )
                            extra_tags = [
                                "asset:provisioned-vm"
                                if vm.reservation_id
                                else "asset:unmanaged-vm"
                            ]
                            if vm.reservation_id:
                                extra_tags.append(f"reservation:{vm.reservation_id.lower()}")
                            self._upsert_discovered_ip(
                                ip_str=ip_str,
                                platform_id=pv.platform_id,
                                all_subnets=all_subnets,
                                mac_address=nic.mac_address or None,
                                hostname=vm.name,
                                asset_kind="vm",
                                asset_id=vm.moid,
                                asset_name=vm.name,
                                switch_name=nic.switch_name,
                                portgroup_name=nic.portgroup,
                                vlan_id=nic.vlan_id,
                                reservation_id=vm.reservation_id,
                                extra_tags=extra_tags,
                            )

                # 4. Mark vanished USED IPs on this platform as TRANSIENT
                now = self._clock.now()
                for addr in self._store.list_addresses():
                    if (
                        addr.platform_id == pv.platform_id
                        and addr.status is IpAddressStatus.USED
                        and addr.ip not in seen_ips_by_platform[pv.platform_id]
                    ):
                        self._store.put_address(
                            addr.evolve(status=IpAddressStatus.TRANSIENT, updated_at=now)
                        )

            # 5. Detect IP conflicts (duplicate IPs + unmanaged VM on reserved/user range)
            conflicts_detected = self._detect_ip_conflicts(claimants_by_ip, all_subnets)
            conflicts_detected += self._recompute_subnet_conflicts()

            all_addrs = self._store.list_addresses()
            completed_at = self._clock.now()
            run = IpamScanRun(
                id=self._ids.new_id(IdPrefix.IPAM_SCAN),
                platform_id=platform_id,
                actor=actor,
                started_at=started_at,
                completed_at=completed_at,
                platforms_scanned=len([p for p in platforms if p.snapshot is not None]),
                subnets_discovered=subnets_discovered,
                ips_scanned=sum(len(s) for s in seen_ips_by_platform.values()),
                ips_used=sum(1 for a in all_addrs if a.status is IpAddressStatus.USED),
                ips_reserved=sum(1 for a in all_addrs if a.status is IpAddressStatus.RESERVED),
                ips_transient=sum(1 for a in all_addrs if a.status is IpAddressStatus.TRANSIENT),
                conflicts_detected=conflicts_detected,
            )
            self._store.put_scan(run)
            self._emit(
                actor=actor,
                tenant=None,
                action="ipam.scan",
                subject_id=run.id,
                details={
                    "platforms_scanned": run.platforms_scanned,
                    "ips_scanned": run.ips_scanned,
                    "conflicts_detected": run.conflicts_detected,
                },
            )
            return run

    def _upsert_discovered_ip(
        self,
        *,
        ip_str: str,
        platform_id: str,
        all_subnets: Sequence[IpamSubnet],
        mac_address: str | None,
        hostname: str | None,
        asset_kind: str,
        asset_id: str,
        asset_name: str,
        switch_name: str | None,
        portgroup_name: str | None,
        vlan_id: int | None,
        reservation_id: str | None,
        extra_tags: Sequence[str],
    ) -> IpamAddress:
        now = self._clock.now()
        best_sub = self._best_subnet_for_ip(ip_str, all_subnets)
        existing = self._store.find_address_by_ip(ip_str, platform_id=platform_id)
        if existing is None:
            existing = self._store.find_address_by_ip(ip_str)
        merged_tags = list(existing.tags) if existing is not None else []
        merged_tags.extend(extra_tags)
        if best_sub is not None:
            merged_tags.extend(best_sub.tags)
        if vlan_id is not None:
            merged_tags.append(f"vlan:{vlan_id}")
        assigned_user = (
            existing.assigned_user
            if existing is not None and existing.assigned_user is not None
            else (best_sub.assigned_user if best_sub is not None else None)
        )
        tenant = (
            existing.tenant
            if existing is not None and existing.tenant is not None
            else (best_sub.tenant if best_sub is not None else None)
        )
        rec = IpamAddress(
            id=existing.id if existing is not None else self._ids.new_id(IdPrefix.IPAM_ADDRESS),
            ip=ip_str,
            subnet_id=best_sub.id
            if best_sub is not None
            else (existing.subnet_id if existing else None),
            tenant=tenant,
            status=IpAddressStatus.USED,
            mac_address=mac_address or (existing.mac_address if existing else None),
            hostname=hostname or (existing.hostname if existing else None),
            asset_kind=asset_kind,
            asset_id=asset_id,
            asset_name=asset_name,
            platform_id=platform_id,
            switch_name=switch_name,
            portgroup_name=portgroup_name,
            vlan_id=vlan_id,
            reservation_id=reservation_id or (existing.reservation_id if existing else None),
            instance_id=existing.instance_id if existing else None,
            component_id=existing.component_id if existing else None,
            assigned_user=assigned_user,
            tags=normalize_tags(merged_tags),
            description=existing.description if existing else "",
            first_seen_at=existing.first_seen_at if existing else now,
            last_seen_at=now,
            updated_at=now,
        )
        return self._store.put_address(rec)

    def _detect_ip_conflicts(
        self,
        claimants_by_ip: dict[tuple[str, str], list[ConflictClaimant]],
        all_subnets: Sequence[IpamSubnet],
    ) -> int:
        now = self._clock.now()
        existing_open = {
            (c.kind, c.ip, c.platform_id): c
            for c in self._store.list_conflicts()
            if c.status is ConflictStatus.OPEN
        }
        detected = 0

        for (plat_id, ip_str), claimants in sorted(claimants_by_ip.items()):
            # Distinct asset IDs claiming the same IP on the same platform
            unique_assets = {cl.asset_id: cl for cl in claimants}
            best_sub = self._best_subnet_for_ip(ip_str, all_subnets)
            if len(unique_assets) > 1:
                detected += 1
                key = (ConflictKind.DUPLICATE_IP, ip_str, plat_id)
                prior = existing_open.get(key)
                conflict = IpamConflict(
                    id=prior.id if prior else self._ids.new_id(IdPrefix.IPAM_CONFLICT),
                    ip=ip_str,
                    subnet_id=best_sub.id if best_sub else None,
                    platform_id=plat_id,
                    tenant=best_sub.tenant if best_sub else None,
                    kind=ConflictKind.DUPLICATE_IP,
                    severity="critical",
                    status=ConflictStatus.OPEN,
                    claimants=tuple(
                        sorted(unique_assets.values(), key=lambda c: (c.asset_kind, c.asset_id))
                    ),
                    detail=(
                        f"Duplicate IP {ip_str} claimed by {len(unique_assets)} assets: "
                        + ", ".join(sorted(c.asset_name for c in unique_assets.values()))
                    ),
                    detected_at=prior.detected_at if prior else now,
                )
                self._store.put_conflict(conflict)
                addr = self._store.find_address_by_ip(ip_str, platform_id=plat_id)
                if addr is not None and addr.status is not IpAddressStatus.CONFLICT:
                    self._store.put_address(
                        addr.evolve(status=IpAddressStatus.CONFLICT, updated_at=now)
                    )

            # Unmanaged VM using an IP inside a user-assigned tagged range
            if best_sub is not None and best_sub.assigned_user is not None:
                unmanaged = [
                    cl
                    for cl in unique_assets.values()
                    if cl.asset_kind == "vm" and cl.reservation_id is None
                ]
                if unmanaged:
                    detected += 1
                    key = (ConflictKind.UNMANAGED_ON_RESERVED, ip_str, plat_id)
                    prior = existing_open.get(key)
                    conflict = IpamConflict(
                        id=prior.id if prior else self._ids.new_id(IdPrefix.IPAM_CONFLICT),
                        ip=ip_str,
                        subnet_id=best_sub.id,
                        platform_id=plat_id,
                        tenant=best_sub.tenant,
                        kind=ConflictKind.UNMANAGED_ON_RESERVED,
                        severity="warning",
                        status=ConflictStatus.OPEN,
                        claimants=tuple(unmanaged),
                        detail=(
                            f"Unmanaged VM {', '.join(c.asset_name for c in unmanaged)} uses "
                            f"{ip_str} inside range {best_sub.cidr} assigned to "
                            f"{best_sub.assigned_user}"
                        ),
                        detected_at=prior.detected_at if prior else now,
                    )
                    self._store.put_conflict(conflict)
                    addr = self._store.find_address_by_ip(ip_str, platform_id=plat_id)
                    if addr is not None:
                        self._store.put_address(
                            addr.evolve(status=IpAddressStatus.CONFLICT, updated_at=now)
                        )
        return detected

    def _recompute_subnet_conflicts(self) -> int:
        """Detect overlapping non-supernet subnets in the same site/platform/plane."""
        now = self._clock.now()
        leaf_subnets = [s for s in self._store.list_subnets() if not s.is_supernet]
        existing_open = {
            (c.kind, c.ip): c
            for c in self._store.list_conflicts()
            if c.status is ConflictStatus.OPEN and c.kind is ConflictKind.OVERLAPPING_SUBNET
        }
        detected = 0
        for idx, left in enumerate(leaf_subnets):
            l_net = ipaddress.ip_network(left.cidr, strict=True)
            for right in leaf_subnets[idx + 1 :]:
                if left.site and right.site and left.site != right.site:
                    continue
                if left.platform_id and right.platform_id and left.platform_id != right.platform_id:
                    continue
                if left.plane and right.plane and left.plane is not right.plane:
                    continue
                r_net = ipaddress.ip_network(right.cidr, strict=True)
                if l_net.version == r_net.version and l_net.overlaps(r_net):
                    pair_label = f"{left.cidr} <-> {right.cidr}"
                    detected += 1
                    prior = existing_open.get((ConflictKind.OVERLAPPING_SUBNET, pair_label))
                    conflict = IpamConflict(
                        id=prior.id if prior else self._ids.new_id(IdPrefix.IPAM_CONFLICT),
                        ip=pair_label,
                        subnet_id=left.id,
                        platform_id=left.platform_id or right.platform_id,
                        tenant=left.tenant or right.tenant,
                        kind=ConflictKind.OVERLAPPING_SUBNET,
                        severity="warning",
                        status=ConflictStatus.OPEN,
                        claimants=(
                            ConflictClaimant(
                                asset_kind="subnet",
                                asset_id=left.id,
                                asset_name=f"{left.name} ({left.cidr})",
                                platform_id=left.platform_id,
                                portgroup_name=left.portgroup_name,
                                vlan_id=left.vlan_id,
                                assigned_user=left.assigned_user,
                            ),
                            ConflictClaimant(
                                asset_kind="subnet",
                                asset_id=right.id,
                                asset_name=f"{right.name} ({right.cidr})",
                                platform_id=right.platform_id,
                                portgroup_name=right.portgroup_name,
                                vlan_id=right.vlan_id,
                                assigned_user=right.assigned_user,
                            ),
                        ),
                        detail=(
                            f"Subnets {left.name} ({left.cidr}) and {right.name} ({right.cidr}) "
                            "overlap"
                        ),
                        detected_at=prior.detected_at if prior else now,
                    )
                    self._store.put_conflict(conflict)
        return detected

    def list_conflicts(
        self,
        *,
        status: ConflictStatus | None = None,
        platform_id: str | None = None,
        tenant: str | None = None,
    ) -> tuple[IpamConflict, ...]:
        items = []
        for c in self._store.list_conflicts():
            if status is not None and c.status is not status:
                continue
            if platform_id is not None and c.platform_id != platform_id:
                continue
            if tenant is not None and c.tenant != tenant:
                continue
            items.append(c)
        return tuple(items)

    def resolve_conflict(
        self,
        conflict_id: str,
        *,
        actor: str,
        action: ConflictResolutionAction,
        note: str = "",
    ) -> IpamConflict:
        with self._lock:
            current = self._store.get_conflict(conflict_id)
            now = self._clock.now()
            next_status = (
                ConflictStatus.IGNORED
                if action is ConflictResolutionAction.IGNORE
                else ConflictStatus.RESOLVED
            )
            resolved = current.evolve(
                status=next_status,
                resolution_action=action,
                resolution_note=note or f"Resolved via {action.value}",
                resolved_by=actor,
                resolved_at=now,
            )
            self._store.put_conflict(resolved)
            # Clear CONFLICT flag on the tracked IP address when resolved
            if current.kind in {
                ConflictKind.DUPLICATE_IP,
                ConflictKind.UNMANAGED_ON_RESERVED,
            }:
                addr = self._store.find_address_by_ip(current.ip, platform_id=current.platform_id)
                if addr is not None and addr.status is IpAddressStatus.CONFLICT:
                    target_status = (
                        IpAddressStatus.AVAILABLE
                        if action is ConflictResolutionAction.RELEASE_STALE
                        else IpAddressStatus.USED
                    )
                    self._store.put_address(addr.evolve(status=target_status, updated_at=now))
            self._emit(
                actor=actor,
                tenant=current.tenant,
                action="ipam.conflict.resolve",
                subject_id=conflict_id,
                details={"action": action.value, "status": next_status.value},
            )
            return resolved

    # ------------------------------------------------------------------ Virtual Networks & Summary

    def list_virtual_networks(
        self,
        *,
        platform_id: str | None = None,
        switch_type: str | None = None,
        vlan_id: int | None = None,
        q: str | None = None,
    ) -> VirtualNetworksReport:
        """Aggregate monitored vSwitches, Distributed Switches, Port Groups, and VLANs."""
        platforms = (
            self._virtualization.list_platform_snapshots(platform_id=platform_id)
            if self._virtualization is not None
            else ()
        )
        all_subnets = self._store.list_subnets()
        all_addresses = self._store.list_addresses()
        subnet_by_cidr = {s.cidr: s for s in all_subnets}

        needle = q.strip().lower() if q else ""
        switches: list[VirtualSwitchRow] = []
        portgroups: list[VirtualPortGroupRow] = []
        vlan_acc: dict[int, dict[str, Any]] = {}

        def _touch_vlan(vid: int) -> dict[str, Any]:
            return vlan_acc.setdefault(
                vid,
                {
                    "platforms": set(),
                    "switches": set(),
                    "portgroups": set(),
                    "subnets": set(),
                    "vms": 0,
                    "ips": 0,
                    "tags": set(),
                },
            )

        for pv in platforms:
            snap = pv.snapshot
            if snap is None:
                continue
            for sw in snap.switches:
                if switch_type and sw.switch_type.value != switch_type:
                    continue
                if needle:
                    hay = (
                        f"{sw.name} {sw.datacenter} {sw.switch_type.value} {pv.platform_name}"
                    ).lower()
                    if needle not in hay:
                        continue
                switches.append(
                    VirtualSwitchRow(
                        platform_id=pv.platform_id,
                        platform_name=pv.platform_name,
                        simulated=pv.simulated,
                        datacenter=sw.datacenter,
                        name=sw.name,
                        switch_type=sw.switch_type.value,
                        version=sw.version,
                        mtu=sw.mtu,
                        uplinks=sw.uplinks,
                        hosts=sw.hosts,
                        portgroup_count=sw.portgroup_count,
                        connected_vms=sw.connected_vms,
                        vlan_ranges=sw.vlan_ranges,
                    )
                )

            for pg in snap.portgroups:
                if switch_type and pg.switch_type.value != switch_type:
                    continue
                if vlan_id is not None and pg.vlan_id != vlan_id:
                    continue
                matched_sub = subnet_by_cidr.get(pg.subnet_cidr) if pg.subnet_cidr else None
                if matched_sub is None:
                    matched_sub = next(
                        (
                            s
                            for s in all_subnets
                            if s.portgroup_name == pg.name
                            and (s.platform_id is None or s.platform_id == pv.platform_id)
                        ),
                        None,
                    )
                pg_tags = matched_sub.tags if matched_sub is not None else ()
                if needle:
                    hay = " ".join(
                        filter(
                            None,
                            [
                                pg.name,
                                pg.switch_name,
                                pg.datacenter,
                                pg.subnet_cidr,
                                str(pg.vlan_id) if pg.vlan_id is not None else None,
                                pg.vlan_range,
                                pv.platform_name,
                                " ".join(pg_tags),
                            ],
                        )
                    ).lower()
                    if needle not in hay:
                        continue
                portgroups.append(
                    VirtualPortGroupRow(
                        platform_id=pv.platform_id,
                        platform_name=pv.platform_name,
                        simulated=pv.simulated,
                        datacenter=pg.datacenter,
                        name=pg.name,
                        switch_name=pg.switch_name,
                        switch_type=pg.switch_type.value,
                        vlan_id=pg.vlan_id,
                        vlan_range=pg.vlan_range,
                        vlan_mode=pg.vlan_mode.value,
                        subnet_cidr=pg.subnet_cidr or (matched_sub.cidr if matched_sub else None),
                        subnet_id=matched_sub.id if matched_sub else None,
                        port_count=pg.port_count,
                        connected_vms=pg.connected_vms,
                        hosts=pg.hosts,
                        reservation_id=pg.reservation_id,
                        tags=pg_tags,
                    )
                )
                if pg.vlan_id is not None:
                    entry = _touch_vlan(pg.vlan_id)
                    entry["platforms"].add(pv.platform_id)
                    entry["switches"].add(pg.switch_name)
                    entry["portgroups"].add(pg.name)
                    if pg.subnet_cidr:
                        entry["subnets"].add(pg.subnet_cidr)
                    elif matched_sub is not None:
                        entry["subnets"].add(matched_sub.cidr)
                    entry["vms"] += pg.connected_vms
                    entry["tags"].update(pg_tags)

        for sub in all_subnets:
            if sub.vlan_id is None:
                continue
            if (
                platform_id is not None
                and sub.platform_id is not None
                and sub.platform_id != platform_id
            ):
                continue
            if vlan_id is not None and sub.vlan_id != vlan_id:
                continue
            entry = _touch_vlan(sub.vlan_id)
            if sub.platform_id:
                entry["platforms"].add(sub.platform_id)
            if sub.switch_name:
                entry["switches"].add(sub.switch_name)
            if sub.portgroup_name:
                entry["portgroups"].add(sub.portgroup_name)
            entry["subnets"].add(sub.cidr)
            entry["tags"].update(sub.tags)

        for addr in all_addresses:
            if addr.vlan_id is not None and addr.vlan_id in vlan_acc:
                vlan_acc[addr.vlan_id]["ips"] += 1

        vlans = tuple(
            VlanSummaryRow(
                vlan_id=vid,
                platform_ids=tuple(sorted(info["platforms"])),
                switches=tuple(sorted(info["switches"])),
                portgroups=tuple(sorted(info["portgroups"])),
                subnets=tuple(sorted(info["subnets"])),
                connected_vms=info["vms"],
                tracked_ips=info["ips"],
                tags=tuple(sorted(info["tags"])),
            )
            for vid, info in sorted(vlan_acc.items())
        )

        return VirtualNetworksReport(
            standard_switch_count=sum(
                1 for s in switches if s.switch_type == SwitchType.STANDARD.value
            ),
            distributed_switch_count=sum(
                1 for s in switches if s.switch_type == SwitchType.DISTRIBUTED.value
            ),
            portgroup_count=len(portgroups),
            vlan_count=len(vlans),
            switches=tuple(switches),
            portgroups=tuple(portgroups),
            vlans=vlans,
        )

    def summary(self, *, platform_id: str | None = None, tenant: str | None = None) -> IpamSummary:
        self._sync_released_reservations()
        subnets = self.list_subnets(platform_id=platform_id, tenant=tenant)
        addresses = self.search_addresses(platform_id=platform_id, tenant=tenant)
        conflicts = self.list_conflicts(
            status=ConflictStatus.OPEN, platform_id=platform_id, tenant=tenant
        )
        networks = (
            self.list_virtual_networks(platform_id=platform_id)
            if tenant is None
            else VirtualNetworksReport()
        )
        scans = self._store.list_scans(limit=1)
        top_utilized = tuple(
            sorted(
                (s for s in subnets if not s.subnet.is_supernet),
                key=lambda s: (-s.utilization.utilization_percent, s.subnet.cidr),
            )[:5]
        )
        return IpamSummary(
            total_subnets=len(subnets),
            supernet_count=sum(1 for s in subnets if s.subnet.is_supernet),
            user_range_count=sum(1 for s in subnets if s.subnet.assigned_user is not None),
            tracked_ips=len(addresses),
            used_ips=sum(1 for a in addresses if a.status is IpAddressStatus.USED),
            reserved_ips=sum(1 for a in addresses if a.status is IpAddressStatus.RESERVED),
            transient_ips=sum(1 for a in addresses if a.status is IpAddressStatus.TRANSIENT),
            conflict_ips=sum(1 for a in addresses if a.status is IpAddressStatus.CONFLICT),
            open_conflicts=len(conflicts),
            switches=networks.standard_switch_count,
            dswitches=networks.distributed_switch_count,
            portgroups=networks.portgroup_count,
            vlans=networks.vlan_count,
            last_scan=scans[0] if scans else None,
            top_utilized=top_utilized,
        )
