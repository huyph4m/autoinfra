"""The normalized command vocabulary (plan §4.4, §5.1).

Every command an adapter can be asked to run is an :class:`OperationSpec`: a stable dotted
name, the adapter family it belongs to, the lifecycle phase it falls under, its effect on
provider state, its parameters, and the command that undoes it (its *compensation*). The
compiler emits these names; adapters translate them to provider calls. The vocabulary is
closed: an operation that is not listed here is rejected by every adapter.

Universal operations (``lifecycle.*``) are implemented by every adapter of every family.
Family operations are implemented by adapters of that family, and only those an adapter
lists in its capability manifest.

Parameters common to all family operations: ``hints`` (provider-specific placement
scalars, mirroring ``ProviderBinding.hints``) and, on creating operations, ``labels``.
"""

from __future__ import annotations

from collections.abc import Iterable

from cyberrange.adapters.model import Effect, LifecyclePhase, OperationName
from cyberrange.domain import AdapterFamily, DomainModel, NotFoundError

P = LifecyclePhase
E = Effect


class OperationSpec(DomainModel):
    """Definition of one normalized command."""

    name: OperationName
    family: AdapterFamily | None
    """``None`` for the universal ``lifecycle.*`` operations."""
    phase: LifecyclePhase
    effect: Effect
    targeted: bool
    """True if the request must name a ``target`` (or a ``resource_id``)."""
    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    compensation: OperationName | None = None
    """The operation, on the same target, that undoes this one."""
    summary: str = ""

    @property
    def universal(self) -> bool:
        return self.family is None

    @property
    def parameters(self) -> frozenset[str]:
        return self.required | self.optional

    @property
    def handler_name(self) -> str:
        """Name of the adapter method that implements this operation."""
        return "do_" + self.name.replace(".", "_")


def _op(
    name: str,
    family: AdapterFamily | None,
    phase: LifecyclePhase,
    effect: Effect,
    summary: str,
    *,
    required: Iterable[str] = (),
    optional: Iterable[str] = (),
    compensation: str | None = None,
    targeted: bool = True,
) -> OperationSpec:
    extra = set(optional)
    if family is not None:
        extra.add("hints")
        if effect is Effect.CREATE:
            extra.add("labels")
    return OperationSpec(
        name=name,
        family=family,
        phase=phase,
        effect=effect,
        targeted=targeted,
        required=frozenset(required),
        optional=frozenset(extra),
        compensation=compensation,
        summary=summary,
    )


_C = AdapterFamily.COMPUTE
_N = AdapterFamily.NETWORK
_L = AdapterFamily.PHYSICAL_LAB
_A = AdapterFamily.ACCESS
_T = AdapterFamily.TRAFFIC_ATTACK
_M = AdapterFamily.TELEMETRY

_UNIVERSAL = (
    _op(
        "lifecycle.discover",
        None,
        P.DISCOVER,
        E.READ,
        "Report the adapter's capabilities, supported operations and manifest digest.",
        targeted=False,
    ),
    _op(
        "lifecycle.validate_placement",
        None,
        P.VALIDATE_PLACEMENT,
        E.READ,
        "Check that the requirements can be met at this site before anything is reserved.",
        optional=("requirements", "hints"),
        targeted=False,
    ),
    _op(
        "lifecycle.observe",
        None,
        P.OBSERVE,
        E.READ,
        "Emit health, per-resource progress and limits for the context.",
        targeted=False,
    ),
    _op(
        "lifecycle.stop",
        None,
        P.STOP,
        E.MUTATE,
        "Safe stop: halt everything running under the context. Removes nothing, keeps "
        "results, and succeeds when nothing is running.",
        optional=("reason",),
        targeted=False,
    ),
    _op(
        "lifecycle.export_artifacts",
        None,
        P.EXPORT_ARTIFACTS,
        E.READ,
        "Export references to every native artifact produced under the context.",
        targeted=False,
    ),
    _op(
        "lifecycle.cleanup",
        None,
        P.CLEANUP,
        E.DESTROY,
        "Remove everything this adapter still holds for the context's reservation and "
        "return a cleanup receipt listing it. ``resource_ids`` restricts cleanup to those "
        "provider resources (each must belong to the reservation). Like every call it is "
        "idempotent: a succeeded cleanup repeated with the same key returns the old receipt "
        "and removes nothing, so each teardown or reconcile pass needs a fresh key.",
        optional=("resource_ids",),
        targeted=False,
    ),
)

_COMPUTE = (
    _op(
        "compute.vm.create",
        _C,
        P.RESERVE,
        E.CREATE,
        "Create a VM from an image.",
        required=("image",),
        optional=("cpu", "memory_mb", "disk_gb", "os"),
        compensation="compute.workload.delete",
    ),
    _op(
        "compute.vm.clone",
        _C,
        P.RESERVE,
        E.CREATE,
        "Clone a VM from an approved template.",
        required=("template",),
        optional=("cpu", "memory_mb", "disk_gb", "os", "linked"),
        compensation="compute.workload.delete",
    ),
    _op(
        "compute.container.create",
        _C,
        P.RESERVE,
        E.CREATE,
        "Create a container, optionally on a named container-host VM of the same range.",
        required=("image",),
        optional=("host", "cpu", "memory_mb", "os"),
        compensation="compute.workload.delete",
    ),
    _op(
        "compute.workload.configure",
        _C,
        P.CONFIGURE,
        E.MUTATE,
        "Reconfigure CPU, memory, disk or declarative settings of a workload.",
        optional=("cpu", "memory_mb", "disk_gb", "settings"),
    ),
    _op(
        "compute.workload.customize_os",
        _C,
        P.CONFIGURE,
        E.MUTATE,
        "Run custom node in-OS customization (pre-script or AI agent) after VM creation.",
        required=("mode", "definition_id", "definition_version", "definition_digest"),
        optional=("os_family", "interpreter", "plan_digest"),
    ),
    _op(
        "compute.workload.snapshot",
        _C,
        P.CONFIGURE,
        E.CREATE,
        "Take a named snapshot of a workload (the reset checkpoint).",
        required=("snapshot",),
        optional=("include_memory",),
        compensation="compute.snapshot.delete",
    ),
    _op(
        "compute.workload.revert",
        _C,
        P.CONFIGURE,
        E.MUTATE,
        "Revert a workload to a named snapshot.",
        required=("snapshot",),
    ),
    _op(
        "compute.snapshot.delete",
        _C,
        P.RELEASE,
        E.DESTROY,
        "Remove a named snapshot of a workload.",
        required=("snapshot",),
    ),
    _op(
        "compute.workload.power_on",
        _C,
        P.START,
        E.MUTATE,
        "Power a workload on.",
        compensation="compute.workload.power_off",
    ),
    _op(
        "compute.workload.power_cycle",
        _C,
        P.START,
        E.MUTATE,
        "Power a workload off and on again.",
    ),
    _op(
        "compute.workload.suspend",
        _C,
        P.PAUSE,
        E.MUTATE,
        "Suspend a running workload. Its resources, addresses and port bindings are kept.",
        compensation="compute.workload.resume",
    ),
    _op(
        "compute.workload.resume",
        _C,
        P.START,
        E.MUTATE,
        "Resume a suspended workload with the resources, addresses and port bindings it "
        "had. A workload that is already running is left as it is.",
        compensation="compute.workload.suspend",
    ),
    _op("compute.workload.power_off", _C, P.STOP, E.MUTATE, "Power a workload off."),
    _op(
        "compute.workload.delete",
        _C,
        P.RELEASE,
        E.DESTROY,
        "Delete a workload together with its snapshots and port bindings.",
    ),
)

_NETWORK = (
    _op(
        "network.segment.create",
        _N,
        P.RESERVE,
        E.CREATE,
        "Create an isolated L2 segment (a VLAN port group on a provider switch).",
        optional=("vlan", "vni", "cidr", "vrf", "plane", "isolated"),
        compensation="network.segment.delete",
    ),
    _op(
        "network.port.bind",
        _N,
        P.RESERVE,
        E.CREATE,
        "Attach a workload port to a segment.",
        required=("workload", "port", "segment"),
        optional=("address", "mac"),
        compensation="network.port.unbind",
    ),
    _op(
        "network.route.add",
        _N,
        P.CONFIGURE,
        E.CREATE,
        "Add a route on a segment.",
        required=("segment", "destination"),
        optional=("next_hop", "vrf"),
        compensation="network.route.remove",
    ),
    _op(
        "network.acl.apply",
        _N,
        P.CONFIGURE,
        E.CREATE,
        "Apply a default-deny ACL (declarative allow/deny rules) to a segment.",
        required=("segment", "rules"),
        optional=("default_action",),
        compensation="network.acl.remove",
    ),
    _op(
        "network.nat.add",
        _N,
        P.CONFIGURE,
        E.CREATE,
        "Add a NAT rule on a segment.",
        required=("segment", "source", "translated"),
        optional=("destination", "ports", "kind"),
        compensation="network.nat.remove",
    ),
    _op(
        "network.mirror.create",
        _N,
        P.CONFIGURE,
        E.CREATE,
        "Mirror a segment's traffic to a workload port (TAP/SPAN): a mirror session, or a "
        "promiscuous attachment where sessions are not permitted.",
        required=("source_segment", "destination_workload", "destination_port"),
        optional=("mode", "direction"),
        compensation="network.mirror.delete",
    ),
    _op("network.mirror.delete", _N, P.RELEASE, E.DESTROY, "Remove a mirror configuration."),
    _op("network.nat.remove", _N, P.RELEASE, E.DESTROY, "Remove a NAT rule."),
    _op("network.acl.remove", _N, P.RELEASE, E.DESTROY, "Remove an ACL."),
    _op("network.route.remove", _N, P.RELEASE, E.DESTROY, "Remove a route."),
    _op("network.port.unbind", _N, P.RELEASE, E.DESTROY, "Detach a workload port."),
    _op(
        "network.segment.delete",
        _N,
        P.RELEASE,
        E.DESTROY,
        "Delete a segment together with its routes, ACLs, NAT rules and mirror sessions "
        "(listed as released). Refused while workload ports or physical interfaces are "
        "still bound to it.",
    ),
)

_PHYSICAL = (
    _op(
        "physical.device.reserve",
        _L,
        P.RESERVE,
        E.CREATE,
        "Reserve a physical device (DUT, generator) for the range.",
        compensation="physical.device.release",
    ),
    _op(
        "physical.cabling.validate",
        _L,
        P.VALIDATE_PLACEMENT,
        E.READ,
        "Compare expected cabling (device, interface, peer) with what the lab reports.",
        required=("expected",),
        targeted=False,
    ),
    _op(
        "physical.interface.map",
        _L,
        P.CONFIGURE,
        E.CREATE,
        "Map a reserved device's interface to a range segment.",
        required=("device", "interface", "segment"),
        compensation="physical.interface.unmap",
    ),
    _op(
        "physical.pdu.power_on",
        _L,
        P.START,
        E.MUTATE,
        "Switch a reserved device's PDU outlet on.",
        compensation="physical.pdu.power_off",
    ),
    _op("physical.pdu.power_cycle", _L, P.START, E.MUTATE, "Power-cycle a reserved device."),
    _op("physical.pdu.power_off", _L, P.STOP, E.MUTATE, "Switch a device's PDU outlet off."),
    _op("physical.interface.unmap", _L, P.RELEASE, E.DESTROY, "Remove an interface mapping."),
    _op(
        "physical.device.release",
        _L,
        P.RELEASE,
        E.DESTROY,
        "Release a reserved device and its interface mappings.",
    ),
)

_ACCESS = (
    _op(
        "access.grant.issue",
        _A,
        P.RESERVE,
        E.CREATE,
        "Issue an individual, time-bound access grant for the reservation.",
        required=("principal", "routes", "expires_at"),
        optional=("protocol", "kind", "dns", "bandwidth_mbps"),
        compensation="access.grant.revoke",
    ),
    _op(
        "access.tunnel.create",
        _A,
        P.RESERVE,
        E.CREATE,
        "Create a per-POC site-to-site tunnel from an approved route matrix.",
        required=("route_matrix", "expires_at"),
        optional=("vrf", "mtu", "nat"),
        compensation="access.tunnel.delete",
    ),
    _op(
        "access.route.assign",
        _A,
        P.CONFIGURE,
        E.CREATE,
        "Assign an exact route to a grant or tunnel.",
        required=("grant", "prefix"),
        compensation="access.route.withdraw",
    ),
    _op(
        "access.dns.publish",
        _A,
        P.CONFIGURE,
        E.CREATE,
        "Publish a private DNS record for the range.",
        required=("record", "address"),
        optional=("zone",),
        compensation="access.dns.withdraw",
    ),
    _op(
        "access.session.disconnect",
        _A,
        P.STOP,
        E.MUTATE,
        "Disconnect the active sessions of a grant.",
        optional=("quarantine",),
    ),
    _op("access.dns.withdraw", _A, P.RELEASE, E.DESTROY, "Withdraw a private DNS record."),
    _op("access.route.withdraw", _A, P.RELEASE, E.DESTROY, "Withdraw an assigned route."),
    _op("access.grant.revoke", _A, P.RELEASE, E.DESTROY, "Revoke an access grant."),
    _op("access.tunnel.delete", _A, P.RELEASE, E.DESTROY, "Tear a site-to-site tunnel down."),
)

_TRAFFIC = (
    _op(
        "stimulus.engine.attach",
        _T,
        P.RESERVE,
        E.CREATE,
        "Attach a traffic or emulation engine to the range (ports, agents, role mapping).",
        optional=("ports", "roles", "agents", "targets"),
        compensation="stimulus.engine.detach",
    ),
    _op(
        "stimulus.profile.configure",
        _T,
        P.CONFIGURE,
        E.MUTATE,
        "Bind an approved profile reference and its budgets to an attached engine. "
        "Identifiers and declarative field specs only, never payloads.",
        required=("profile",),
        optional=(
            "profile_version",
            "mode",
            "seed",
            "rate_pps",
            "duration_seconds",
            "volume_bytes",
            "source_role",
            "destination_role",
            "targets",
            "technique_ids",
            "adversary_profile",
            "planner",
            "streams",
            "snapshot_receipt_id",
        ),
    ),
    _op(
        "stimulus.run.start",
        _T,
        P.START,
        E.MUTATE,
        "Start the configured stimulus.",
        compensation="stimulus.run.stop",
    ),
    _op("stimulus.run.resume", _T, P.START, E.MUTATE, "Resume a paused stimulus."),
    _op("stimulus.run.pause", _T, P.PAUSE, E.MUTATE, "Pause a running stimulus."),
    _op(
        "stimulus.run.stop",
        _T,
        P.STOP,
        E.MUTATE,
        "Stop a stimulus, keeping the results gathered so far.",
        optional=("reason",),
    ),
    _op(
        "stimulus.results.export",
        _T,
        P.EXPORT_ARTIFACTS,
        E.READ,
        "Export normalized results and native artifact references of an engine.",
    ),
    _op(
        "stimulus.engine.detach",
        _T,
        P.RELEASE,
        E.DESTROY,
        "Detach an engine and run its tool-side cleanup.",
    ),
)

_TELEMETRY = (
    _op(
        "telemetry.collector.attach",
        _M,
        P.RESERVE,
        E.CREATE,
        "Attach a collector to the range's evidence plane.",
        compensation="telemetry.collector.detach",
    ),
    _op(
        "telemetry.source.configure",
        _M,
        P.CONFIGURE,
        E.CREATE,
        "Configure a telemetry source on a collector: syslog, endpoint, flow or pcap, with "
        "its correlation metadata.",
        required=("collector", "kind"),
        optional=("node", "segment", "filter", "correlation"),
        compensation="telemetry.source.remove",
    ),
    _op(
        "telemetry.collection.start",
        _M,
        P.START,
        E.MUTATE,
        "Start collecting on a collector.",
        compensation="telemetry.collection.stop",
    ),
    _op("telemetry.collection.pause", _M, P.PAUSE, E.MUTATE, "Pause collection."),
    _op("telemetry.collection.stop", _M, P.STOP, E.MUTATE, "Stop collection; data is kept."),
    _op(
        "telemetry.artifacts.export",
        _M,
        P.EXPORT_ARTIFACTS,
        E.READ,
        "Export references to what a collector gathered.",
    ),
    _op("telemetry.source.remove", _M, P.RELEASE, E.DESTROY, "Remove a telemetry source."),
    _op(
        "telemetry.collector.detach",
        _M,
        P.RELEASE,
        E.DESTROY,
        "Detach a collector and its sources. Anything not yet exported is exported first.",
    ),
)

OPERATIONS: dict[str, OperationSpec] = {
    spec.name: spec
    for spec in (*_UNIVERSAL, *_COMPUTE, *_NETWORK, *_PHYSICAL, *_ACCESS, *_TRAFFIC, *_TELEMETRY)
}
"""Every normalized command, by name, in lifecycle order within each family."""

UNIVERSAL_OPERATIONS: tuple[str, ...] = tuple(spec.name for spec in _UNIVERSAL)
"""Operations every adapter must implement."""

DISCOVER = "lifecycle.discover"
VALIDATE_PLACEMENT = "lifecycle.validate_placement"
OBSERVE = "lifecycle.observe"
STOP = "lifecycle.stop"
EXPORT_ARTIFACTS = "lifecycle.export_artifacts"
CLEANUP = "lifecycle.cleanup"


def is_operation(name: str) -> bool:
    return name in OPERATIONS


def get_operation(name: str) -> OperationSpec:
    """The spec of a normalized command; unknown names raise ``NotFoundError``."""
    spec = OPERATIONS.get(name)
    if spec is None:
        raise NotFoundError(
            f"{name!r} is not a normalized adapter operation", code="unknown_operation"
        )
    return spec


def operations_for(family: AdapterFamily, *, include_universal: bool = False) -> tuple[str, ...]:
    """Names of the operations of ``family``, in definition (lifecycle) order."""
    names = tuple(name for name, spec in OPERATIONS.items() if spec.family is family)
    return (*UNIVERSAL_OPERATIONS, *names) if include_universal else names


def compensation_for(name: str) -> str | None:
    """The operation that undoes ``name`` on the same target, if it creates or starts
    something."""
    return get_operation(name).compensation
