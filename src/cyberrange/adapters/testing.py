"""Test support for packages that use adapters (not used by production code paths).

Builders for a deterministic mock site (``make_env``), workload contexts
(``make_context``), requests (``req``), manifest approval by a stand-in security approver
(``approve``), per-family resource scenarios, and ready-made conformance subjects for the
mock adapters (``subject_factory``). Other packages' tests (compiler, workflow, stimulus,
providers) import these instead of re-building the mock world.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from cyberrange.adapters import AdapterRequest, CapabilityManifest, WorkloadContext
from cyberrange.adapters.conformance import ConformanceSubject
from cyberrange.adapters.mock import (
    FaultMode,
    MockAdapter,
    MockProvider,
    MockSite,
    build_mock_adapters,
)
from cyberrange.adapters.model import HealthStatus
from cyberrange.domain import (
    AdapterFamily,
    ApprovalRecord,
    FixedClock,
    IdPrefix,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
)

SITE = "lab-1"
RES_A = "res_000001"
RES_B = "res_000002"
COR_A = "cor_000001"
COR_B = "cor_000002"


def approve(manifest: CapabilityManifest, clock: FixedClock, ids: Any) -> CapabilityManifest:
    """Seal and approve ``manifest`` as a test security approver would."""
    record = ApprovalRecord(
        approval_id=ids.new_id(IdPrefix.APPROVAL),
        approver="sec-lead",
        approver_role=Role.SECURITY_APPROVER,
        decided_at=clock.now(),
        subject_hash=manifest.content_hash(),
    )
    return manifest.approved_by(record)


def make_context(
    clock: FixedClock,
    reservation_id: str = RES_A,
    correlation_id: str = COR_A,
    *,
    site: str = SITE,
    tenant: str = "tenant-a",
    hours: float = 4,
    **overrides: Any,
) -> WorkloadContext:
    data: dict[str, Any] = {
        "reservation_id": reservation_id,
        "tenant": tenant,
        "correlation_id": correlation_id,
        "site": site,
        "actor": "workflow-engine",
        "families": list(AdapterFamily),
        "issued_at": clock.now(),
        "expires_at": clock.now() + timedelta(hours=hours),
        "credentials": {"provider_api": "secret://lab-1/mock/api-token"},
    }
    data.update(overrides)
    return WorkloadContext.parse(data)


def req(op: str, key: str, target: str | None = None, **parameters: Any) -> AdapterRequest:
    return AdapterRequest.parse(
        {"operation": op, "idempotency_key": key, "target": target, "parameters": parameters}
    )


@dataclass
class Env:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    provider: MockProvider
    site: MockSite
    ctx_a: WorkloadContext
    ctx_b: WorkloadContext


def make_env(**build: Any) -> Env:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    provider = MockProvider(site=SITE, ids=ids)
    site = build_mock_adapters(
        provider,
        clock=clock,
        ids=ids,
        audit=audit,
        approve=lambda m: approve(m, clock, ids),
        **build,
    )
    for n in (1, 2, 3):
        provider.add_device(
            f"dut-{n}",
            interfaces=["eth1", "eth2"],
            cabling={"eth1": f"sw-{n}:1", "eth2": f"sw-{n}:2"},
        )
    return Env(
        clock=clock,
        ids=ids,
        audit=audit,
        provider=provider,
        site=site,
        ctx_a=make_context(clock, RES_A, COR_A),
        ctx_b=make_context(clock, RES_B, COR_B),
    )


def _vlan(ctx: WorkloadContext) -> int:
    return 100 + int(ctx.reservation_id.split("_")[1])


def _device(ctx: WorkloadContext) -> str:
    return f"dut-{int(ctx.reservation_id.split('_')[1])}"


def compute_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    return (
        req("compute.vm.clone", "c.web", "web", template="ubuntu-22.04", cpu=2, memory_mb=2048),
        req("compute.vm.create", "c.db", "db", image="postgres-16"),
        req("compute.container.create", "c.app", "app", image="nginx-1.27", host="web"),
        req("compute.workload.configure", "c.web.cfg", "web", cpu=4),
        req("compute.workload.snapshot", "c.web.snap", "web", snapshot="base"),
    )


def network_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    return (
        req("network.segment.create", "n.lan", "lan", vlan=_vlan(ctx), cidr="10.0.1.0/24"),
        req("network.segment.create", "n.mon", "mon", cidr="10.0.9.0/24"),
        req("network.port.bind", "n.web0", "web:eth0", workload="web", port="eth0", segment="lan"),
        req("network.route.add", "n.rt", "lan-rt", segment="lan", destination="10.0.2.0/24"),
        req(
            "network.acl.apply",
            "n.acl",
            "lan-acl",
            segment="lan",
            rules=[{"action": "allow", "protocol": "tcp", "port": 443}],
        ),
        req(
            "network.nat.add",
            "n.nat",
            "lan-nat",
            segment="lan",
            source="10.0.1.0/24",
            translated="192.0.2.0/24",
        ),
        req(
            "network.mirror.create",
            "n.tap",
            "lan-tap",
            source_segment="lan",
            destination_workload="ids",
            destination_port="mon0",
        ),
    )


def physical_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    device = _device(ctx)
    return (
        req("physical.device.reserve", "p.dut", device),
        req(
            "physical.interface.map",
            "p.map",
            f"{device}-eth1",
            device=device,
            interface="eth1",
            segment="lan",
        ),
    )


def telemetry_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    return (
        req("telemetry.collector.attach", "t.col", "col"),
        req(
            "telemetry.source.configure",
            "t.sys",
            "syslog-web",
            collector="col",
            kind="syslog",
            node="web",
        ),
        req("telemetry.source.configure", "t.flow", "flow-lan", collector="col", kind="flow"),
    )


_SITE_OBJECTS: dict[AdapterFamily, tuple[str, str]] = {
    AdapterFamily.COMPUTE: ("vm", "site-template-vm"),
    AdapterFamily.NETWORK: ("segment", "site-uplink"),
    AdapterFamily.PHYSICAL_LAB: ("device", "site-spare-dut"),
    AdapterFamily.TELEMETRY: ("collector", "site-collector"),
}


def subject_factory(
    family: AdapterFamily, adapter_cls: type[MockAdapter] | None = None
) -> Callable[[], ConformanceSubject]:
    """Conformance subjects for the mock adapters, judged on provider truth.

    ``adapter_cls`` replaces the family's mock adapter class (same provider, same approved
    manifest); the broken sample adapters in the tests use it, so they are judged with
    exactly the construction the correct mocks pass with.
    """

    def make() -> ConformanceSubject:
        env = make_env()
        site = env.site
        default: MockAdapter = {a.family: a for a in site.adapters}[family]  # type: ignore[assignment]
        adapter = (
            default
            if adapter_cls is None
            else adapter_cls(
                provider=env.provider,
                manifest=default.manifest,
                clock=env.clock,
                ids=env.ids,
                audit=env.audit,
            )
        )

        def prep_vms(ctx: WorkloadContext) -> None:
            for name in ("web", "ids"):
                site.compute.call(
                    ctx, "compute.vm.clone", f"prep.{name}", target=name, template="t1"
                ).raise_for_status()

        def prep_segment(ctx: WorkloadContext) -> None:
            site.network.call(
                ctx, "network.segment.create", "prep.lan", target="lan"
            ).raise_for_status()

        def seed() -> None:
            kind, name = _SITE_OBJECTS[family]
            env.provider.add(kind=kind, name=name, running=True)

        def timeout_next(operation: str) -> None:
            env.provider.faults.inject(FaultMode.TIMEOUT, operation=operation)

        def break_api() -> None:
            env.provider.set_health("provider_api", HealthStatus.UNHEALTHY)

        common: dict[str, Any] = {
            "adapter": adapter,
            "clock": env.clock,
            "context": env.ctx_a,
            "other_context": env.ctx_b,
            "inventory": env.provider.inventory,
            "seed_unowned": seed,
            "inject_timeout": timeout_next,
            "make_unhealthy": break_api,
        }
        if family is AdapterFamily.COMPUTE:
            return ConformanceSubject(
                scenario=compute_scenario,
                start=req("compute.workload.power_on", "c.web.on", "web"),
                **common,
            )
        if family is AdapterFamily.NETWORK:
            return ConformanceSubject(scenario=network_scenario, prepare=prep_vms, **common)
        if family is AdapterFamily.PHYSICAL_LAB:
            return ConformanceSubject(
                scenario=physical_scenario,
                start=lambda ctx: req("physical.pdu.power_on", "p.on", _device(ctx)),
                prepare=prep_segment,
                **common,
            )
        if family is AdapterFamily.TELEMETRY:
            return ConformanceSubject(
                scenario=telemetry_scenario,
                start=req("telemetry.collection.start", "t.start", "col"),
                prepare=prep_vms,
                **common,
            )
        raise KeyError(family)

    return make
