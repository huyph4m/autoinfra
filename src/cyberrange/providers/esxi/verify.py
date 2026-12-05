"""Network verification for the vCenter provisioning path (task T57; invariants 6 and 11).

The IaC engine, not the adapter, creates port groups and machines on the IaC path, so the
platform checks its work twice:

* **before apply**, on the engine's own plan (:func:`verify_plan`, run by
  :class:`PlanVerifiedEngine` between the engine's ``plan`` and ``apply``): a plan that breaks
  a rule fails the run before anything exists;
* **after apply**, on the inventory read back from vCenter (:func:`verify_inventory`, run by
  the adapters after every IaC step and on demand): what exists is what the rules allow.

The rules, each a stable code:

``port_group_shared``
    A range network is its own distributed port group named for the reservation. A planned
    or existing port group that is not named ``cr-<reservation>-...``, that already exists
    under that name outside the reservation, or whose VLAN another port group already uses,
    is shared.
``vlan_outside_pool``
    The VLAN must lie in the site's range VLAN pool (the distributed switch's ``range_vlans``)
    and, when the allocation is known, be the VLAN allocated to that network (T05).
``planes_merged``
    A network belongs to exactly one plane (management, control, lab_data, access, evidence).
    Two planes may not share a port group or a VLAN, a network with no or several planes is
    refused, and a network's plane must be the one the compiler assigned.
``uplink_not_approved`` / ``route_not_approved``
    An uplink, or a route, needs an approved egress rule: one of the approved topology's
    allowances, itself usable under the egress policy (no default route, no broad prefix),
    covering the destination. With no approved rule there is no uplink and no route.
``switch_change_forbidden``
    The distributed switch and its uplinks are never created, changed or removed.

Everything is judged from facts the engine plan and the inventory state; nothing is read from
a definition's text. A check that cannot be made (a missing VLAN, an unreadable plane) fails
closed.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cyberrange.adapters import ProviderResource
from cyberrange.domain import EgressRule, Plane
from cyberrange.inventory import IdRange
from cyberrange.policy.bundle import EgressSettings
from cyberrange.policy.egress import EgressContext, allowance_problems

if TYPE_CHECKING:
    from cyberrange.iac.engine import PlannedChange

PORT_GROUP_SHARED = "port_group_shared"
VLAN_OUTSIDE_POOL = "vlan_outside_pool"
PLANES_MERGED = "planes_merged"
UPLINK_NOT_APPROVED = "uplink_not_approved"
ROUTE_NOT_APPROVED = "route_not_approved"
SWITCH_CHANGE_FORBIDDEN = "switch_change_forbidden"

NETWORK_VERIFICATION_CODES: tuple[str, ...] = (
    PORT_GROUP_SHARED,
    VLAN_OUTSIDE_POOL,
    PLANES_MERGED,
    UPLINK_NOT_APPROVED,
    ROUTE_NOT_APPROVED,
    SWITCH_CHANGE_FORBIDDEN,
)

_PLANES = frozenset(p.value for p in Plane)
_SEGMENT_KINDS = frozenset({"segment", "portgroup"})
_SWITCH_KINDS = frozenset({"switch", "vds", "uplink_portgroup"})


@dataclass(frozen=True)
class Finding:
    """One rule a plan or an inventory breaks. ``subject`` names the object (never a value)."""

    code: str
    subject: str
    message: str

    def to_detail(self) -> str:
        return f"{self.code}: {self.subject}"


@dataclass(frozen=True)
class NetworkPolicy:
    """What the checks judge against; every part is supplied by the site's composition.

    ``vlans`` is the site's range VLAN pool. ``allocated_vlan(reservation, network)`` returns
    the VLAN the T05 pool allocated to a network, or ``None`` when unknown (the pool check
    still applies). ``approved_egress(reservation)`` returns the approved topology's egress
    allowances; the default approves none."""

    vlans: tuple[IdRange, ...]
    egress_settings: EgressSettings = field(default_factory=EgressSettings)
    approved_egress: Callable[[str], Sequence[EgressRule]] = lambda _reservation: ()
    allocated_vlan: Callable[[str, str], int | None] = lambda _reservation, _network: None
    tenant: str = "unscoped"

    def in_pool(self, vlan: object) -> bool:
        return (
            isinstance(vlan, int)
            and not isinstance(vlan, bool)
            and any(vlan in rng for rng in self.vlans)
        )


def _prefix(reservation: str) -> str:
    return f"cr-{reservation}-"


def _plane_findings(
    subject: str, plane: object, expected: str | None, allowed: frozenset[str] = _PLANES
) -> list[Finding]:
    if not isinstance(plane, str) or plane not in allowed:
        return [
            Finding(
                PLANES_MERGED,
                subject,
                "a network must belong to exactly one known plane (planes are never merged)",
            )
        ]
    if expected is not None and plane != expected:
        return [
            Finding(
                PLANES_MERGED, subject, "the network's plane is not the plane the plan assigned"
            )
        ]
    return []


def _egress_covers(
    policy: NetworkPolicy, reservation: str, node: str | None, destination: str | None
) -> bool:
    """True when an approved allowance (usable under the egress policy) covers the uplink
    (no destination) or the destination prefix."""
    context = EgressContext(tenant=policy.tenant)
    for rule in policy.approved_egress(reservation):
        if rule.source_node is not None and node is not None and rule.source_node != node:
            continue
        if allowance_problems(rule, policy.egress_settings, context):
            continue
        if destination is None:
            return True
        try:
            wanted = ipaddress.ip_network(destination, strict=True)
        except ValueError:
            return False
        if wanted.version == rule.destination.version and wanted.subnet_of(rule.destination):  # type: ignore[arg-type]
            return True
    return False


def _uplink_findings(
    policy: NetworkPolicy,
    reservation: str,
    node: str | None,
    subject: str,
    attrs: Mapping[str, Any],
) -> list[Finding]:
    found: list[Finding] = []
    if attrs.get("uplink") not in (None, False) and not _egress_covers(
        policy, reservation, node, None
    ):
        found.append(
            Finding(UPLINK_NOT_APPROVED, subject, "an uplink needs an approved egress rule")
        )
    destination = attrs.get("destination")
    if destination is not None and not _egress_covers(policy, reservation, node, str(destination)):
        found.append(
            Finding(
                ROUTE_NOT_APPROVED, subject, "a route needs an approved egress rule covering it"
            )
        )
    return found


def _owned_segments(
    inventory: Iterable[ProviderResource], reservation: str
) -> list[ProviderResource]:
    return [r for r in inventory if r.kind == "portgroup" and r.reservation_id == reservation]


def verify_plan(
    *,
    reservation: str,
    node: str,
    changes: Sequence[PlannedChange],
    inventory: Sequence[ProviderResource],
    policy: NetworkPolicy,
    expected_plane: str | None = None,
    expected_vlan: int | None = None,
) -> list[Finding]:
    """The findings against an engine plan, before it is applied. ``inventory`` is vCenter's
    current view (every reservation); ``expected_*`` come from the compiler's segment."""
    found: list[Finding] = []
    prefix = _prefix(reservation)
    existing_by_name = {r.name: r for r in inventory if r.kind == "portgroup"}
    vlan_users: dict[int, list[str]] = {}
    for row in inventory:
        vlan = row.attributes.get("vlan")
        if row.kind == "portgroup" and isinstance(vlan, int):
            vlan_users.setdefault(vlan, []).append(row.name)
    planned_names: list[str] = []
    planes: dict[int, set[str]] = {}
    for change in changes:
        subject = f"{change.kind}:{change.name}"
        attrs = change.attributes
        if change.kind in _SWITCH_KINDS:
            found.append(
                Finding(
                    SWITCH_CHANGE_FORBIDDEN,
                    subject,
                    "the distributed switch and its uplinks are never changed by a range",
                )
            )
            continue
        if change.action == "delete":
            continue
        found.extend(_uplink_findings(policy, reservation, node, subject, attrs))
        if change.kind not in _SEGMENT_KINDS:
            continue
        name = attrs.get("name", change.name)
        name = name if isinstance(name, str) else change.name
        subject = f"portgroup:{name}"
        if not name.startswith(prefix):
            found.append(
                Finding(
                    PORT_GROUP_SHARED,
                    subject,
                    "a range port group is named for its reservation; this one is not",
                )
            )
        if name in planned_names:
            found.append(Finding(PORT_GROUP_SHARED, subject, "one port group planned twice"))
        planned_names.append(name)
        present = existing_by_name.get(name)
        if change.action == "create" and present is not None:
            found.append(
                Finding(PORT_GROUP_SHARED, subject, "a port group of that name already exists")
            )
        elif present is not None and present.reservation_id != reservation:
            found.append(
                Finding(PORT_GROUP_SHARED, subject, "the port group belongs to another owner")
            )
        vlan = attrs.get("vlan")
        if not policy.in_pool(vlan):
            found.append(
                Finding(VLAN_OUTSIDE_POOL, subject, "the VLAN is missing or outside the range pool")
            )
        else:
            assert isinstance(vlan, int)
            allocated = policy.allocated_vlan(reservation, node)
            wanted = expected_vlan if expected_vlan is not None else allocated
            if wanted is not None and vlan != wanted:
                found.append(
                    Finding(
                        VLAN_OUTSIDE_POOL,
                        subject,
                        "the VLAN is not the one allocated to this network",
                    )
                )
            others = [n for n in vlan_users.get(vlan, ()) if n != name]
            if others:
                found.append(
                    Finding(PORT_GROUP_SHARED, subject, "another port group already uses that VLAN")
                )
            plane = attrs.get("plane")
            found.extend(_plane_findings(subject, plane, expected_plane))
            if isinstance(plane, str):
                planes.setdefault(vlan, set()).add(plane)
    for vlan, used in sorted(planes.items()):
        if len(used) > 1:
            found.append(Finding(PLANES_MERGED, f"vlan:{vlan}", "two planes would share one VLAN"))
    return found


def verify_inventory(
    *,
    reservation: str,
    inventory: Sequence[ProviderResource],
    policy: NetworkPolicy,
    expected_planes: Mapping[str, str] | None = None,
) -> list[Finding]:
    """The findings against what exists for ``reservation`` (read back from vCenter).

    ``expected_planes`` maps a network (segment) name to the plane the compiler assigned."""
    found: list[Finding] = []
    prefix = _prefix(reservation)
    mine = _owned_segments(inventory, reservation)
    by_vlan: dict[int, list[ProviderResource]] = {}
    for row in inventory:
        vlan = row.attributes.get("vlan")
        if row.kind == "portgroup" and isinstance(vlan, int):
            by_vlan.setdefault(vlan, []).append(row)
    for pg in sorted(mine, key=lambda r: r.name):
        subject = f"portgroup:{pg.name}"
        if not pg.name.startswith(prefix):
            found.append(
                Finding(
                    PORT_GROUP_SHARED,
                    subject,
                    "a range port group is not named for its reservation",
                )
            )
        vlan = pg.attributes.get("vlan")
        if not policy.in_pool(vlan):
            found.append(
                Finding(VLAN_OUTSIDE_POOL, subject, "the VLAN is missing or outside the range pool")
            )
        else:
            assert isinstance(vlan, int)
            sharers = [r.name for r in by_vlan.get(vlan, ()) if r.id != pg.id]
            if sharers:
                found.append(
                    Finding(PORT_GROUP_SHARED, subject, "another port group uses the same VLAN")
                )
            segment = pg.attributes.get("segment")
            allocated = (
                policy.allocated_vlan(reservation, segment) if isinstance(segment, str) else None
            )
            if allocated is not None and allocated != vlan:
                found.append(
                    Finding(
                        VLAN_OUTSIDE_POOL,
                        subject,
                        "the VLAN is not the one allocated to this network",
                    )
                )
        expected = None
        segment = pg.attributes.get("segment")
        if expected_planes is not None and isinstance(segment, str):
            expected = expected_planes.get(segment)
        found.extend(_plane_findings(subject, pg.attributes.get("plane"), expected))
        found.extend(_uplink_findings(policy, reservation, None, subject, pg.attributes))
    planes_by_vlan: dict[int, set[str]] = {}
    for pg in mine:
        vlan = pg.attributes.get("vlan")
        plane = pg.attributes.get("plane")
        if isinstance(vlan, int) and isinstance(plane, str):
            planes_by_vlan.setdefault(vlan, set()).add(plane)
    for vlan, used in sorted(planes_by_vlan.items()):
        if len(used) > 1:
            found.append(Finding(PLANES_MERGED, f"vlan:{vlan}", "two planes share one VLAN"))
    mine_ids = {pg.id for pg in mine}
    shared_uplinks = {r.id for r in inventory if r.kind == "uplink_portgroup"}
    for row in inventory:
        if row.reservation_id != reservation:
            continue
        references = set(row.attributes.get("references", ()))
        if (
            row.kind in ("vm", "port_binding")
            and references & shared_uplinks
            and not _egress_covers(policy, reservation, None, None)
        ):
            found.append(
                Finding(
                    UPLINK_NOT_APPROVED,
                    f"{row.kind}:{row.name}",
                    "attached to an uplink without an approved egress rule",
                )
            )
        if row.kind == "port_binding":
            target = row.attributes.get("portgroup")
            if isinstance(target, str) and target not in mine_ids and target not in shared_uplinks:
                found.append(
                    Finding(
                        PORT_GROUP_SHARED,
                        f"port_binding:{row.name}",
                        "a NIC is bound to a port group outside the reservation",
                    )
                )
    return sorted(set(found), key=lambda f: (f.code, f.subject, f.message))
