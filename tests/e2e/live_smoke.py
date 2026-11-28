"""The vCenter smoke scenario and its opt-in gate (task T18; amendment A1).

``run_smoke`` provisions one small template on an ESXi (vCenter + distributed switch) site
through the API composition root's services and fully deprovisions it. It is only ever
pointed at a real vCenter by ``test_live_vcenter_smoke.py``, which is skipped unless
:func:`live_vcenter_gate` approves; ``test_live_smoke_rehearsal.py`` runs the very same
function against the in-repo fake vCenter on every test run, so the logic is exercised
without infrastructure.

Cleanup guarantee: whatever fails after the reservation exists, the ``finally`` block tears
the range down through the lifecycle (which acts only on resources recorded for *this*
reservation and on objects the adapter can prove it owns) or releases the held reservation,
and then asserts nothing owned by the reservation remains at the provider. If something does
remain, the failure names it and says what an operator must do by hand; nothing is ever
deleted outside the reservation.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from cyberrange.api import Services
from cyberrange.api.sites import load_inventory_checked
from cyberrange.domain import RangeState, TimeWindow
from cyberrange.inventory import ReservationState
from cyberrange.providers.esxi import env_var_names

OPT_IN = "CYBERRANGE_LIVE_VCENTER"
SITES_VAR = "CYBERRANGE_ESXI_REAL_SITES"
INVENTORY_VAR = "CYBERRANGE_INVENTORY_FILE"
TEMPLATE_VAR = "CYBERRANGE_LIVE_TEMPLATE"
DEFAULT_TEMPLATE = "inline-dut"
TENANT = "tenant-a"
ACTOR = "live-smoke"


@dataclass(frozen=True)
class Gate:
    ok: bool
    reason: str
    site: str | None = None


def live_vcenter_gate(environ: Mapping[str, str]) -> Gate:
    """Whether the live smoke test may run, and if not, the first thing missing.

    Every condition must hold: the explicit opt-in variable, exactly one site named in
    ``CYBERRANGE_ESXI_REAL_SITES`` (the blast radius is one vCenter site), an inventory file
    in which that site is an ESXi site, that site's credential variables, and the optional
    ``pyVmomi`` extra. Nothing here contacts a vCenter."""
    if environ.get(OPT_IN) != "1":
        return Gate(False, f"live vCenter smoke test not opted in (set {OPT_IN}=1)")
    sites = sorted({s.strip() for s in environ.get(SITES_VAR, "").split(",") if s.strip()})
    if len(sites) != 1:
        return Gate(False, f"{SITES_VAR} must name exactly one vCenter site, got {len(sites)}")
    (site,) = sites
    inventory_file = environ.get(INVENTORY_VAR, "")
    if not inventory_file or not Path(inventory_file).is_file():
        return Gate(False, f"{INVENTORY_VAR} must point at the inventory YAML", site)
    try:
        inventory = load_inventory_checked(Path(inventory_file).read_text("utf-8"))
        config = inventory.site(site).esxi
    except Exception as exc:  # unknown site, parse failure: report the kind, never contents
        return Gate(
            False, f"inventory does not describe ESXi site {site!r} ({type(exc).__name__})", site
        )
    if config is None:
        return Gate(False, f"site {site!r} is not a provider: esxi site", site)
    user_var, pass_var = env_var_names(config.vcenter.credentials)
    missing = [v for v in (user_var, pass_var) if not environ.get(v)]
    if missing:
        return Gate(False, f"credential variables not set: {', '.join(missing)}", site)
    if importlib.util.find_spec("pyVmomi") is None:
        return Gate(False, "the pyVmomi extra is not installed (pip install '.[esxi]')", site)
    return Gate(True, "opted in", site)


class SmokeSkipped(Exception):
    """The environment cannot run the smoke scenario yet (nothing was provisioned)."""


@dataclass
class SmokeReport:
    reservation_id: str
    range_id: str | None = None
    provisioned_state: str | None = None
    owned_kinds: tuple[str, ...] = ()
    torn_down_state: str | None = None
    leftovers: tuple[str, ...] = ()
    steps: list[str] = field(default_factory=list)


def run_smoke(
    services: Services,
    *,
    site: str,
    template: str = DEFAULT_TEMPLATE,
    require_collector_plan: bool = True,
    before_provision: Callable[[Services, str], None] | None = None,
) -> SmokeReport:
    """Provision ``template`` on the first site, assert it is active and reconciles clean,
    tear it down, and prove nothing is left. Raises ``AssertionError`` on any deviation (after
    cleaning up, with any objects that could not be removed attached to the error as notes) and
    :class:`SmokeSkipped` if the compiler does not plan the collector VM
    (``require_collector_plan``; nothing is provisioned in that case)."""
    s = services
    topology, report = s.templates.instantiate_validated(template, {}, tenant=TENANT)
    assert report.ok, f"template {template} does not validate: {report.codes}"
    revision = s.revisions.approve(s.revisions.submit(topology, actor=ACTOR).id, actor=ACTOR)
    start = s.clock.now() + timedelta(minutes=1)
    window = TimeWindow(start=start, end=start + timedelta(hours=2))
    compiled = s.compiler.compile(revision, window=window, actor=ACTOR)
    s.reservations.approve(compiled.reservation.id, actor=ACTOR)
    out = SmokeReport(reservation_id=compiled.reservation.id)
    out.steps.append("compiled")
    try:
        # A mixed inventory could place the range on another (mock) site and pass vacuously.
        assert compiled.plan.site == site, (
            f"the plan was placed on {compiled.plan.site!r}, not the opted-in site {site!r}"
        )
        collector_planned = any(
            st.operation == "compute.vm.clone" and st.target == "collector"
            for st in compiled.plan.steps
        )
        if require_collector_plan and not collector_planned:
            raise SmokeSkipped(
                "the compiler did not plan the collector VM clone; the ESXi "
                "telemetry adapter would have nothing to attach to"
            )
        if before_provision is not None:
            before_provision(s, compiled.reservation.id)
        provisioned = s.lifecycle.provision(compiled.plan, actor=ACTOR)
        out.range_id = provisioned.range.id
        out.provisioned_state = provisioned.state.value
        out.steps.append("provisioned")
        assert provisioned.state is RangeState.ACTIVE, (
            f"range ended {provisioned.state.value}: "
            f"{[a.detail for a in provisioned.workflow.operator_actions]}"
        )
        owned = s.provider.inventory(compiled.reservation.id, owned_only=True)
        out.owned_kinds = tuple(sorted({r.kind for r in owned}))
        assert {"vm", "portgroup"} <= set(out.owned_kinds) or "segment" in out.owned_kinds, (
            f"provisioning created no VM and network: {out.owned_kinds}"
        )
        reconciled = s.lifecycle.reconcile(provisioned.range.id)
        assert not reconciled.missing, f"recorded resources are absent: {reconciled.missing}"
        out.steps.append("verified")
        torn = s.lifecycle.teardown(provisioned.range.id, actor=ACTOR)
        out.torn_down_state = torn.state.value
        out.steps.append("torn_down")
        assert torn.state is RangeState.ARCHIVED and torn.reconciliation.clean, (
            f"teardown ended {torn.state.value}: "
            f"{[a.detail for a in torn.workflow.operator_actions]}"
        )
    except BaseException as exc:
        out.leftovers = _clean_up(s, out)
        if out.leftovers:
            note = _leftover_note(out)
            exc.add_note(note)
            exc.leftovers = out.leftovers  # type: ignore[attr-defined]
        raise
    out.leftovers = _clean_up(s, out)
    assert not out.leftovers, _leftover_note(out)
    return out


def _leftover_note(out: SmokeReport) -> str:
    return (
        "LEFTOVERS: objects created by this smoke test could not be removed; remove them by "
        f"hand in vCenter (they are named for reservation {out.reservation_id}): "
        f"{list(out.leftovers)}"
    )


def _clean_up(s: Services, out: SmokeReport) -> tuple[str, ...]:
    """Make sure nothing the smoke test created survives; return what does."""
    problems: list[str] = []
    try:
        if out.range_id is not None:
            if s.lifecycle.range_state(out.range_id) not in (RangeState.ARCHIVED,):
                s.lifecycle.teardown(out.range_id, actor=ACTOR)
        elif s.reservations.get(out.reservation_id).state is ReservationState.HELD:
            s.reservations.release(out.reservation_id, actor=ACTOR, reason="smoke cleanup")
    except Exception as exc:  # report, with the code, rather than hide a failed cleanup
        problems.append(f"cleanup raised {type(exc).__name__}: {getattr(exc, 'code', '')}")
    left = s.provider.inventory(out.reservation_id, owned_only=True)
    problems += [f"{r.kind}:{r.name}" for r in left]
    if s.allocations.list(reservation_id=out.reservation_id):
        problems.append("allocations still held")
    return tuple(problems)
