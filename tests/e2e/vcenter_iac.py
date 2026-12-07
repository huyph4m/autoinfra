"""The vCenter-under-IaC provisioning path and its assertions (task T57).

``run_iac_path`` launches a scenario whose machine and switch are node definitions, suspends,
resumes, resets and tears it down through the API composition root's services, asserting at
every step what vCenter shows. ``test_vcenter_iac_path.py`` runs it on every test run against
the in-repo fake vCenter and the simulated engine; ``test_live_vcenter_iac.py`` runs the very
same function, and so the very same assertions, against an owner-configured vCenter with the
live engine - only when the owner has opted in (see ``docs/runbooks/vcenter.md``).

Cleanup guarantee, as in ``live_smoke``: whatever fails after the reservation exists, the
``finally`` block tears the range down through the lifecycle (which acts only on what the
reservation's receipts record). Objects in the configured area that carry no reservation tag
are reported and never touched.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from cyberrange.api import Services
from cyberrange.catalog.vsphere_starters import vsphere_starter_packages
from cyberrange.domain import RangeState, TimeWindow, Topology
from cyberrange.inventory import ReservationState
from cyberrange.providers.esxi import verify_inventory
from cyberrange.providers.esxi.verify import NetworkPolicy

TENANT = "tenant-a"
ACTOR = "iac-path"
IMAGE = {"name": "app-server", "version": "2.1"}
ALLOWED_KINDS = frozenset(
    {"folder", "resource_pool", "vm", "portgroup", "port_binding", "snapshot", "mirror_session"}
)


def topology_document(implementation: str, template: str) -> dict[str, Any]:
    pins = {p.manifest.id: p.manifest.pin() for p in vsphere_starter_packages(implementation)}  # type: ignore[arg-type]
    return {
        "schema_version": 1,
        "name": "vcenter-iac-path",
        "tenant": TENANT,
        "nodes": [
            {
                "id": "box",
                "type": "vm",
                "role": "endpoint",
                "definition": pins["vm"].to_data(),
                "image": IMAGE,
                "config": {"hostname": "box", "template": template},
                "ports": [{"id": "eth0", "type": "data"}],
            },
            {
                "id": "sw",
                "type": "switch",
                "role": "forwarding",
                "definition": pins["switch"].to_data(),
                "config": {"hostname": "sw"},
                "ports": [{"id": "eth0", "type": "data"}],
            },
        ],
        "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["box:eth0", "sw:eth0"]}],
    }


@dataclass
class PathReport:
    reservation_id: str
    range_id: str | None = None
    steps: list[str] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)
    foreign_before: tuple[str, ...] = ()
    foreign_after: tuple[str, ...] = ()
    leftovers: tuple[str, ...] = ()


def _rows(services: Services, reservation_id: str, kind: str) -> list[Any]:
    return [
        r
        for r in services.provider.inventory(reservation_id, owned_only=True)
        if r.kind == kind and r.reservation_id == reservation_id
    ]


def _power(services: Services, reservation_id: str) -> str:
    (vm,) = [r for r in _rows(services, reservation_id, "vm") if r.name == "box"]
    return str(vm.attributes.get("power"))


def run_iac_path(
    services: Services,
    *,
    site: str,
    implementation: str = "simulated",
    template: str = "app-server:2.1",
    client: Any = None,
) -> PathReport:
    """Launch, suspend, resume, reset, tear down; assert vCenter's truth after each step."""
    s = services
    client = client or s.sites[site].client
    config = client.config
    report = PathReport(reservation_id="-")
    report.foreign_before = tuple(sorted(r.id for r in client.foreign_objects()))

    topology = Topology.parse(topology_document(implementation, template))
    revision = s.revisions.approve(s.revisions.submit(topology, actor=ACTOR).id, actor=ACTOR)
    start = s.clock.now() + timedelta(minutes=1)
    window = TimeWindow(start=start, end=start + timedelta(hours=2))
    compiled = s.compiler.compile(revision, window=window, actor=ACTOR)
    s.reservations.approve(compiled.reservation.id, actor=ACTOR)
    rid = compiled.reservation.id
    report.reservation_id = rid
    try:
        assert compiled.plan.site == site
        bound = {st.realisation.node for st in compiled.plan.steps if st.realisation is not None}
        assert bound == {"box", "sw"}, f"the plan binds {bound}, expected both definitions"

        provisioned = s.lifecycle.provision(compiled.plan, actor=ACTOR)
        report.range_id = provisioned.range.id
        assert provisioned.state is RangeState.ACTIVE, (
            f"range ended {provisioned.state.value}: "
            f"{[a.detail for a in provisioned.workflow.operator_actions]}"
        )
        report.steps.append("launched")

        # what vCenter shows: the machine and the port group, tagged, inside the configured area
        folders = _rows(s, rid, "folder")
        pools = _rows(s, rid, "resource_pool")
        assert len(folders) == 1 and len(pools) == 1
        (vm,) = [r for r in _rows(s, rid, "vm") if r.name == "box"]
        assert vm.reservation_id == rid and vm.attributes.get("annotation") == rid
        assert vm.parent_id == folders[0].id
        assert _power(s, rid) == "on"
        (pg,) = _rows(s, rid, "portgroup")
        assert pg.name == f"cr-{rid}-sw"
        assert any(
            vlan_in(pg.attributes.get("vlan"), rng) for rng in config.distributed_switch.range_vlans
        )
        assert [b.name for b in _rows(s, rid, "port_binding")] == ["box:eth0"]
        # nothing outside the owner's configured area: only these kinds, only for this
        # reservation (the folder and pool are the ones the adapter scaffolded under the
        # configured range folder and pool; the VLAN was checked against the range above)
        owned_kinds = {r.kind for r in s.provider.inventory(rid, owned_only=True)}
        assert owned_kinds <= ALLOWED_KINDS, owned_kinds - ALLOWED_KINDS
        findings = verify_inventory(
            reservation=rid,
            inventory=client.inventory(),
            policy=NetworkPolicy(vlans=config.distributed_switch.range_vlans, tenant=TENANT),
        )
        assert findings == [], [f.code for f in findings]
        report.steps.append("verified")

        rng = provisioned.range.id
        suspended = s.lifecycle.suspend(rng, actor=ACTOR)
        assert suspended.state is RangeState.SUSPENDED, suspended.state
        assert _power(s, rid) == "suspended"
        resumed = s.lifecycle.resume(rng, actor=ACTOR)
        assert resumed.state is RangeState.ACTIVE, resumed.state
        assert _power(s, rid) == "on"
        reset = s.lifecycle.reset_operation(rng, actor=ACTOR)
        assert reset.state is RangeState.ACTIVE, reset.state
        assert _power(s, rid) == "on"
        report.steps.append("suspended_resumed_reset")

        torn = s.lifecycle.teardown(rng, actor=ACTOR)
        report.states["torn_down"] = torn.state.value
        assert torn.state is RangeState.ARCHIVED and torn.reconciliation.clean, (
            torn.reconciliation,
            f"teardown ended {torn.state.value}: "
            f"{[a.detail for a in torn.workflow.operator_actions]}",
        )
        report.steps.append("torn_down")
    except BaseException as exc:
        report.leftovers = _clean_up(s, report)
        if report.leftovers:
            exc.add_note(f"LEFTOVERS named for reservation {rid}: {list(report.leftovers)}")
        raise
    report.leftovers = _clean_up(s, report)
    assert not report.leftovers, f"LEFTOVERS named for reservation {rid}: {report.leftovers}"
    report.foreign_after = tuple(sorted(r.id for r in client.foreign_objects()))
    assert report.foreign_after == report.foreign_before, (
        "objects without a reservation tag changed: they are reported, never touched"
    )
    return report


def vlan_in(vlan: object, rng: Any) -> bool:
    return isinstance(vlan, int) and rng.first <= vlan <= rng.last


def _clean_up(s: Services, out: PathReport) -> tuple[str, ...]:
    problems: list[str] = []
    try:
        if out.range_id is not None:
            if s.lifecycle.range_state(out.range_id) is not RangeState.ARCHIVED:
                s.lifecycle.teardown(out.range_id, actor=ACTOR)
        elif s.reservations.get(out.reservation_id).state is ReservationState.HELD:
            s.reservations.release(out.reservation_id, actor=ACTOR, reason="path cleanup")
    except Exception as exc:
        problems.append(f"cleanup raised {type(exc).__name__}: {getattr(exc, 'code', '')}")
    left = s.provider.inventory(out.reservation_id, owned_only=True)
    problems += [f"{r.kind}:{r.name}" for r in left if r.reservation_id == out.reservation_id]
    if s.allocations.list(reservation_id=out.reservation_id):
        problems.append("allocations still held")
    return tuple(problems)


# ------------------------------------------------------------------------------ the opt-in gate

OPT_IN = "CYBERRANGE_LIVE_VCENTER_IAC"
CONNECTION_VAR = "CYBERRANGE_LIVE_VCENTER_CONNECTION"
CONNECTION_VERSION_VAR = "CYBERRANGE_LIVE_VCENTER_CONNECTION_VERSION"
HOLDING_VAR = "CYBERRANGE_LIVE_HOLDING_NETWORK"
TEMPLATE_VAR = "CYBERRANGE_LIVE_IAC_TEMPLATE"


@dataclass(frozen=True)
class IacGate:
    ok: bool
    reason: str
    site: str | None = None


def live_iac_gate(environ: Mapping[str, str]) -> IacGate:
    """Whether the live IaC run may happen, and if not, the first thing missing. Every
    condition of the live vCenter smoke gate holds (its own opt-in, exactly one site, the
    inventory, the credential variables, pyVmomi), plus this run's opt-in, the IaC runner's
    live configuration (``CYBERRANGE_LIVE_IAC``, SHA-pinned binaries, the connection gate), the
    saved vCenter connection the gate allows, the owner's holding network and template. Nothing
    here contacts a vCenter or starts a binary."""
    from cyberrange.iac import LiveEngineDisabledError
    from cyberrange.iac.live import LiveSettings

    from .live_smoke import live_vcenter_gate

    if environ.get(OPT_IN) != "1":
        return IacGate(False, f"live vCenter IaC run not opted in (set {OPT_IN}=1)")
    base = live_vcenter_gate(environ)
    if not base.ok:
        return IacGate(False, base.reason, base.site)
    try:
        settings = LiveSettings.from_environment(environ)
    except LiveEngineDisabledError as exc:
        return IacGate(False, f"live IaC engines not configured: {exc.message}", base.site)
    connection = environ.get(CONNECTION_VAR, "")
    if connection not in settings.allowed_connections:
        return IacGate(
            False, f"{CONNECTION_VAR} must name a connection the live IaC gate allows", base.site
        )
    for variable in (HOLDING_VAR, TEMPLATE_VAR):
        if not environ.get(variable):
            return IacGate(False, f"{variable} is not set", base.site)
    return IacGate(True, "opted in", base.site)
