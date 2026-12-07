"""Deterministic site selection (plan §4.3 step 2).

A site is a candidate when it satisfies every constraint the topology implies: it offers
the adapter families the topology needs, meets the required isolation tier, has free
compute capacity, is not under maintenance for the window, has every required physical
device free with a matching control class and enough throughput, and - on a vCenter site
(amendment A1) - can fit each VM on a single cluster with a datastore that has room
(T05 review nit 8: capacity is accounted per site, not per cluster, so placement must
check the per-cluster/per-datastore fit itself).

Every site is scored the same way and the candidates - accepted or rejected, each with
its reasons - are recorded on the :class:`~cyberrange.compiler.model.SitePlacement`. The
chosen site is the lexicographically smallest accepted one, so the choice is
deterministic. If none is accepted the compiler raises ``no_suitable_site`` with the
per-site reasons.
"""

from __future__ import annotations

from collections.abc import Mapping

from cyberrange.compiler.model import SiteCandidate, SitePlacement, WorkloadPlacement
from cyberrange.compiler.realize import (
    collector_capacity,
    device_kind,
    device_of,
    is_collector,
    is_compute,
    is_physical,
    node_capacity,
    node_family,
)
from cyberrange.domain import AdapterFamily, ResourceKind, Topology
from cyberrange.inventory import Capacity, Inventory, Site, SiteAvailability


def required_families(
    topology: Topology, *, needs_access: bool = False
) -> frozenset[AdapterFamily]:
    """Adapter families the topology needs realised."""
    families = {node_family(n) for n in topology.nodes}
    if topology.links:
        families.add(AdapterFamily.NETWORK)
    if needs_access:
        families.add(AdapterFamily.ACCESS)
    return frozenset(families)


def required_isolation_tier(topology: Topology) -> int:
    return max((n.placement.min_isolation_tier or 0 for n in topology.nodes), default=0)


def total_compute(topology: Topology, site: Site | None = None) -> Capacity:
    """The compute demand of ``topology``. On an ESXi ``site`` the collector VMs the compiler
    clones count too (a mock collector is a record and costs nothing)."""
    total = Capacity()
    for node in topology.nodes:
        total = total.plus(node_capacity(node))
        if site is not None and site.esxi is not None and is_collector(node):
            total = total.plus(collector_capacity(node))
    return total


def _pinned_sites(topology: Topology) -> frozenset[str]:
    return frozenset(n.placement.site for n in topology.nodes if n.placement.site is not None)


def _link_bandwidth(topology: Topology, node_id: str) -> int:
    return max(
        (link.bandwidth_mbps or 0 for link in topology.links_for(node_id)),
        default=0,
    )


def _fit_workloads(site: Site, topology: Topology) -> tuple[list[WorkloadPlacement], list[str]]:
    """Pack each compute workload onto one cluster + one datastore (vCenter sites).

    Returns ``(placements, reasons)``; a non-empty ``reasons`` means the site cannot host
    every workload. Mock sites have no clusters, so placement is site-level and the list
    is empty.
    """
    if site.esxi is None:
        return [], []
    clusters = site.esxi.clusters  # sorted by name
    free_cpu = {c.name: c.vcpu for c in clusters}
    free_mem = {c.name: c.memory_mb for c in clusters}
    free_disk = {d.name: d.free_gb for d in site.esxi.datastores}
    placements: list[WorkloadPlacement] = []
    reasons: list[str] = []
    workloads = (n for n in topology.nodes if is_compute(n) or is_collector(n))
    for node in sorted(workloads, key=lambda n: n.id):
        demand = collector_capacity(node) if is_collector(node) else node_capacity(node)
        placed = False
        for cluster in clusters:
            if free_cpu[cluster.name] < demand.vcpu or free_mem[cluster.name] < demand.memory_mb:
                continue
            for store in site.esxi.datastores_for(cluster.name):
                if free_disk[store.name] >= demand.storage_gb:
                    free_cpu[cluster.name] -= demand.vcpu
                    free_mem[cluster.name] -= demand.memory_mb
                    free_disk[store.name] -= demand.storage_gb
                    placements.append(
                        WorkloadPlacement(node=node.id, cluster=cluster.name, datastore=store.name)
                    )
                    placed = True
                    break
            if placed:
                break
        if not placed:
            reasons.append(
                f"no single cluster and datastore fits workload {node.id!r} "
                f"({demand.vcpu} vCPU, {demand.memory_mb} MB, {demand.storage_gb} GB)"
            )
    return placements, reasons


def _evaluate(
    site: Site, topology: Topology, availability: SiteAvailability
) -> tuple[bool, tuple[str, ...], list[WorkloadPlacement]]:
    reasons: list[str] = []
    pinned = _pinned_sites(topology)
    if len(pinned) > 1:
        reasons.append(f"topology pins conflicting sites {sorted(pinned)}")
    elif pinned and site.name not in pinned:
        reasons.append(f"topology pins site {next(iter(pinned))!r}")

    # The access family is a preference, not a candidacy test: a site without it is still a
    # candidate so that, if it is the only one, the T20 operation-support check rejects the
    # plan with a precise ``unsupported_operation`` instead of a bare ``no_suitable_site``;
    # ``select_site`` picks an access-capable site first whenever one is acceptable.
    missing = sorted(
        f.value
        for f in required_families(topology)
        if f not in site.adapter_families and f is not AdapterFamily.ACCESS
    )
    if missing:
        reasons.append(f"site does not offer adapter families {missing}")

    tier = required_isolation_tier(topology)
    if site.isolation_tier < tier:
        reasons.append(f"isolation tier {site.isolation_tier} below required {tier}")

    if availability.maintenance_conflict:
        reasons.append("a maintenance window overlaps the reservation window")

    demand = total_compute(topology, site)
    over = demand.exceeding(availability.free_capacity)
    if over:
        reasons.append(
            f"insufficient free capacity for {list(over)} "
            f"(need {[getattr(demand, d) for d in over]}, "
            f"free {[getattr(availability.free_capacity, d) for d in over]})"
        )

    for node in sorted((n for n in topology.nodes if is_physical(n)), key=lambda n: n.id):
        device = device_of(node)
        kind = device_kind(site, device)
        if kind is None:
            reasons.append(f"no device {device!r} at the site for node {node.id!r}")
            continue
        if not availability.is_free(kind, device):
            reasons.append(f"device {device!r} for node {node.id!r} is already reserved")
        if node.control_class is not None and kind is ResourceKind.PHYSICAL_DUT:
            dut = next((d for d in site.duts if d.id == device), None)
            if dut is not None and node.control_class not in dut.control_classes:
                reasons.append(
                    f"device {device!r} does not implement control class "
                    f"{node.control_class.value!r} for node {node.id!r}"
                )
            bandwidth = _link_bandwidth(topology, node.id)
            if (
                dut is not None
                and dut.max_throughput_mbps is not None
                and (bandwidth > dut.max_throughput_mbps)
            ):
                reasons.append(
                    f"device {device!r} throughput {dut.max_throughput_mbps} Mbps below "
                    f"the {bandwidth} Mbps required by node {node.id!r}"
                )

    placements, fit_reasons = _fit_workloads(site, topology)
    reasons.extend(fit_reasons)

    if reasons:
        return False, tuple(reasons), []
    note = (
        f"meets adapter families, isolation tier {tier}, capacity and "
        f"{sum(1 for n in topology.nodes if is_physical(n))} device(s)"
    )
    return True, (note,), placements


def select_site(
    topology: Topology,
    inventory: Inventory,
    availabilities: Mapping[str, SiteAvailability],
    access_sites: frozenset[str] | None = None,
    *,
    needs_access: bool = False,
) -> SitePlacement:
    """Choose a site deterministically, recording why each candidate was accepted or not.

    A topology that needs the access family prefers an acceptable site that declares it and
    (when ``access_sites`` is given) has an access adapter registered.

    Raises :class:`~cyberrange.compiler.errors.CompilationError` (``no_suitable_site``)
    when no site qualifies.
    """
    from cyberrange.compiler.errors import CompilationError

    candidates: list[SiteCandidate] = []
    chosen: tuple[str, list[WorkloadPlacement]] | None = None
    chosen_offers_access = False
    wants_access = needs_access or AdapterFamily.ACCESS in required_families(topology)
    for site in inventory.sites:  # already sorted by name
        availability = availabilities[site.name]
        accepted, reasons, placements = _evaluate(site, topology, availability)
        candidates.append(SiteCandidate(site=site.name, accepted=accepted, reasons=reasons))
        if not accepted:
            continue
        # ``access_sites`` are the sites where an access adapter is actually registered;
        # without it the declared family is all placement can go on.
        offers_access = (
            site.name in access_sites
            if access_sites is not None
            else AdapterFamily.ACCESS in site.adapter_families
        ) and AdapterFamily.ACCESS in site.adapter_families
        if chosen is None:
            chosen = (site.name, placements)
            chosen_offers_access = offers_access
        elif wants_access and offers_access and not chosen_offers_access:
            chosen = (site.name, placements)
            chosen_offers_access = True
    if chosen is None:
        raise CompilationError(
            "no site satisfies the topology's constraints",
            code="no_suitable_site",
            details={
                "candidates": [
                    {"site": c.site, "accepted": c.accepted, "reasons": list(c.reasons)}
                    for c in candidates
                ]
            },
        )
    site_name, placements = chosen
    provider = inventory.site(site_name).provider.value
    return SitePlacement(
        site=site_name,
        provider=provider,
        candidates=tuple(candidates),
        workloads=tuple(placements),
    )
