"""Read-only rule-based virtualization issue evaluator (task T76; amendment A4.4).

Evaluates all 10 rules of amendment A4.4 against the latest stored platform records, snapshots,
provisioned/unmanaged VM enrichments, and live ``virtualization_issue_thresholds`` from
Settings. Read-only: zero state is mutated, no acknowledgements exist (A4.9), and an issue clears
immediately when its underlying condition clears on the next poll or live threshold change.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from pydantic import Field, NonNegativeInt, field_validator

from cyberrange.domain import (
    DomainModel,
    FrozenMap,
    InstanceId,
    Name,
    VirtualizationPlatformId,
)
from cyberrange.providers.esxi import (
    HostConnectionState,
    MonitorDatastore,
    MonitorHost,
    VmPowerState,
    VmToolsStatus,
    compute_percent,
    screen_monitor_text,
)
from cyberrange.virtualization.models import (
    STALE_MISSED_POLLS_THRESHOLD,
    EnrichedVm,
    PlatformKind,
    PlatformOverview,
    PlatformStatus,
    _check_safe_string,
)

ACTIVE_INSTANCE_STATES: frozenset[str] = frozenset({"active", "expiring"})


class IssueCode(StrEnum):
    """Stable machine-readable codes for the 10 read-only issue rules of amendment A4.4."""

    PLATFORM_UNREACHABLE = "platform_unreachable"
    PLATFORM_STALE = "platform_stale"
    HOST_DISCONNECTED = "host_disconnected"
    HOST_IN_MAINTENANCE = "host_in_maintenance"
    HOST_CPU_HIGH = "host_cpu_high"
    HOST_MEMORY_HIGH = "host_memory_high"
    DATASTORE_SPACE_LOW = "datastore_space_low"
    VM_POWERED_OFF_IN_ACTIVE_INSTANCE = "vm_powered_off_in_active_instance"
    VM_TOOLS_NOT_RUNNING = "vm_tools_not_running"
    UNMANAGED_VM_IN_RANGE_FOLDER = "unmanaged_vm_in_range_folder"


class IssueSeverity(StrEnum):
    """Severity of a read-only virtualization monitoring issue (amendment A4.4)."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class IssueSubjectKind(StrEnum):
    """Monitored object kind affected by an issue."""

    PLATFORM = "platform"
    HOST = "host"
    DATASTORE = "datastore"
    VM = "vm"


class IssueThresholds(DomainModel):
    """Effective warning thresholds read live from ``virtualization_issue_thresholds``."""

    host_cpu_percent: int = Field(default=90, ge=1, le=100)
    host_memory_percent: int = Field(default=90, ge=1, le=100)
    datastore_used_percent: int = Field(default=85, ge=1, le=100)

    @classmethod
    def from_setting(cls, raw: Any) -> IssueThresholds:
        if raw is None:
            return cls()
        if isinstance(raw, IssueThresholds):
            return raw
        if isinstance(raw, Mapping):
            return cls(
                host_cpu_percent=int(raw.get("host_cpu_percent", 90)),
                host_memory_percent=int(raw.get("host_memory_percent", 90)),
                datastore_used_percent=int(raw.get("datastore_used_percent", 85)),
            )
        return cls(
            host_cpu_percent=int(getattr(raw, "host_cpu_percent", 90)),
            host_memory_percent=int(getattr(raw, "host_memory_percent", 90)),
            datastore_used_percent=int(getattr(raw, "datastore_used_percent", 85)),
        )


class IssueRuleSpec(DomainModel):
    """Catalog metadata for one read-only issue rule."""

    code: IssueCode
    severity: IssueSeverity
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=300)


ISSUE_RULES: tuple[IssueRuleSpec, ...] = (
    IssueRuleSpec(
        code=IssueCode.PLATFORM_UNREACHABLE,
        severity=IssueSeverity.ERROR,
        title="Platform unreachable",
        description="A read-only poll of the virtualization platform failed.",
    ),
    IssueRuleSpec(
        code=IssueCode.PLATFORM_STALE,
        severity=IssueSeverity.WARNING,
        title="Platform telemetry stale",
        description="Two consecutive polls of the virtualization platform were missed.",
    ),
    IssueRuleSpec(
        code=IssueCode.HOST_DISCONNECTED,
        severity=IssueSeverity.ERROR,
        title="Host disconnected",
        description="An ESXi host is disconnected or not responding in vCenter.",
    ),
    IssueRuleSpec(
        code=IssueCode.HOST_IN_MAINTENANCE,
        severity=IssueSeverity.INFO,
        title="Host in maintenance mode",
        description="An ESXi host is currently in maintenance mode.",
    ),
    IssueRuleSpec(
        code=IssueCode.HOST_CPU_HIGH,
        severity=IssueSeverity.WARNING,
        title="Host CPU usage high",
        description="ESXi host CPU utilization exceeds the configured threshold in Settings.",
    ),
    IssueRuleSpec(
        code=IssueCode.HOST_MEMORY_HIGH,
        severity=IssueSeverity.WARNING,
        title="Host memory usage high",
        description="ESXi host memory utilization exceeds the configured threshold in Settings.",
    ),
    IssueRuleSpec(
        code=IssueCode.DATASTORE_SPACE_LOW,
        severity=IssueSeverity.WARNING,
        title="Datastore space low",
        description="Datastore used space exceeds the configured threshold in Settings.",
    ),
    IssueRuleSpec(
        code=IssueCode.VM_POWERED_OFF_IN_ACTIVE_INSTANCE,
        severity=IssueSeverity.WARNING,
        title="Provisioned VM powered off in active instance",
        description="A provisioned VM is powered off while its owning instance is active.",
    ),
    IssueRuleSpec(
        code=IssueCode.VM_TOOLS_NOT_RUNNING,
        severity=IssueSeverity.INFO,
        title="VM guest tools not running",
        description="A running provisioned VM reports guest tools not running or not installed.",
    ),
    IssueRuleSpec(
        code=IssueCode.UNMANAGED_VM_IN_RANGE_FOLDER,
        severity=IssueSeverity.WARNING,
        title="Unmanaged VM in range folder",
        description="A VM without a reservation tag sits inside the configured cyber-range folder.",
    ),
)

_RULE_ORDER: dict[IssueCode, int] = {spec.code: idx for idx, spec in enumerate(ISSUE_RULES)}
_SEVERITY_ORDER: dict[IssueSeverity, int] = {
    IssueSeverity.ERROR: 0,
    IssueSeverity.WARNING: 1,
    IssueSeverity.INFO: 2,
}


class VirtualizationIssue(DomainModel):
    """One active read-only issue occurrence on a monitored subject."""

    code: IssueCode
    severity: IssueSeverity
    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    subject_kind: IssueSubjectKind
    subject_id: str = Field(min_length=1, max_length=256)
    subject_name: str = Field(min_length=1, max_length=256)
    datacenter: str | None = None
    cluster: str | None = None
    host: str | None = None
    folder_path: str | None = None
    instance_id: InstanceId | None = None
    instance_title: str | None = None
    tenant: Name | None = None
    observed_value: float | int | str | None = None
    threshold_value: float | int | None = None
    detail: str = Field(min_length=1, max_length=320)

    @field_validator("platform_name", "subject_id", "subject_name")
    @classmethod
    def _safe_req(cls, value: str) -> str:
        return _check_safe_string(value, field_name="issue_subject", max_length=256)

    @field_validator("datacenter", "cluster", "host", "instance_title")
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_string(value, field_name="issue_context", max_length=256)

    @field_validator("folder_path")
    @classmethod
    def _safe_folder(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_string(value, field_name="folder_path", max_length=1024)

    @field_validator("detail")
    @classmethod
    def _safe_detail(cls, value: str) -> str:
        return _check_safe_string(value, field_name="detail", max_length=320)


class IssueRuleSummary(DomainModel):
    """Per-rule count and affected objects for the Potential Issues panel (amendment A4.4)."""

    code: IssueCode
    severity: IssueSeverity
    title: str
    description: str
    count: NonNegativeInt = 0
    items: tuple[VirtualizationIssue, ...] = ()


class IssuesReport(DomainModel):
    """Complete read-only issue evaluation report for the selected scope."""

    thresholds: IssueThresholds
    total_issues: NonNegativeInt = 0
    counts_by_severity: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)
    rules: tuple[IssueRuleSummary, ...] = ()
    items: tuple[VirtualizationIssue, ...] = ()


def _effective_host_cpu(h: MonitorHost) -> float:
    if h.cpu_usage_percent > 0.0 or h.cpu_capacity_mhz == 0:
        return round(float(h.cpu_usage_percent), 2)
    return compute_percent(h.cpu_used_mhz, h.cpu_capacity_mhz)


def _effective_host_mem(h: MonitorHost) -> float:
    if h.memory_usage_percent > 0.0 or h.memory_total_mb == 0:
        return round(float(h.memory_usage_percent), 2)
    return compute_percent(h.memory_used_mb, h.memory_total_mb)


def _effective_datastore_used(d: MonitorDatastore) -> float:
    if d.used_percent > 0.0 or d.capacity_bytes == 0:
        return round(float(d.used_percent), 2)
    return compute_percent(d.used_bytes, d.capacity_bytes)


def _in_range_folder(folder_path: str, range_folder: str | None) -> bool:
    if not range_folder:
        return False
    norm = range_folder.rstrip("/")
    if not norm:
        return False
    return folder_path == norm or folder_path.startswith(f"{norm}/")


def evaluate_issues(
    *,
    overviews: Sequence[PlatformOverview],
    enriched_vms: Sequence[EnrichedVm],
    thresholds: IssueThresholds,
    datacenter: str | None = None,
    cluster: str | None = None,
    host: str | None = None,
    code: IssueCode | None = None,
    severity: IssueSeverity | None = None,
) -> IssuesReport:
    """Deterministically evaluate all 10 A4.4 read-only issue rules over the selected scope."""
    found: list[VirtualizationIssue] = []
    vms_by_platform: dict[str, list[EnrichedVm]] = {}
    for evm in enriched_vms:
        vms_by_platform.setdefault(evm.platform_id, []).append(evm)

    sub_platform_scoped = datacenter is not None or cluster is not None or host is not None

    for ov in overviews:
        platform = ov.platform
        pid = platform.id
        pname = platform.name
        pkind = platform.kind
        psim = platform.simulated

        # 1 & 2. Platform-level rules (enabled platforms when not narrowed below platform).
        if platform.enabled and not sub_platform_scoped:
            poll_failed = platform.status in (
                PlatformStatus.UNREACHABLE,
                PlatformStatus.AUTH_FAILED,
            ) or (platform.missed_polls >= 1 and platform.last_error_code is not None)
            if poll_failed:
                reason = platform.last_error_code or platform.status.value
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.PLATFORM_UNREACHABLE,
                        severity=IssueSeverity.ERROR,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.PLATFORM,
                        subject_id=pid,
                        subject_name=pname,
                        observed_value=reason,
                        detail=screen_monitor_text(
                            f"Poll failed for {pname} ({reason}).", max_length=300
                        ),
                    )
                )
            if (
                platform.status is PlatformStatus.STALE
                or platform.missed_polls >= STALE_MISSED_POLLS_THRESHOLD
            ):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.PLATFORM_STALE,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.PLATFORM,
                        subject_id=pid,
                        subject_name=pname,
                        observed_value=int(platform.missed_polls),
                        threshold_value=STALE_MISSED_POLLS_THRESHOLD,
                        detail=screen_monitor_text(
                            f"{pname} missed {platform.missed_polls} consecutive polls.",
                            max_length=300,
                        ),
                    )
                )

        snap_rec = ov.snapshot_record
        if snap_rec is None:
            continue
        snap = snap_rec.snapshot

        # Build host->cluster lookup for datastore host-scoping if a single host is selected.
        host_clusters_for_selected_host: set[str] = set()
        host_dcs_for_selected_host: set[str] = set()
        if host is not None:
            for h_obj in snap.hosts:
                if h_obj.name == host:
                    if h_obj.cluster:
                        host_clusters_for_selected_host.add(h_obj.cluster)
                    if h_obj.datacenter:
                        host_dcs_for_selected_host.add(h_obj.datacenter)

        # 3, 4, 5, 6. Host-level rules.
        for h in snap.hosts:
            if datacenter is not None and h.datacenter != datacenter:
                continue
            if cluster is not None and (h.cluster or "") != cluster:
                continue
            if host is not None and h.name != host:
                continue

            h_dc = h.datacenter or None
            h_cl = h.cluster or None

            if h.connection_state in (
                HostConnectionState.DISCONNECTED,
                HostConnectionState.NOT_RESPONDING,
            ):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.HOST_DISCONNECTED,
                        severity=IssueSeverity.ERROR,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.HOST,
                        subject_id=h.name,
                        subject_name=h.name,
                        datacenter=h_dc,
                        cluster=h_cl,
                        host=h.name,
                        observed_value=h.connection_state.value,
                        detail=screen_monitor_text(
                            f"Host {h.name} is {h.connection_state.value.replace('_', ' ')}.",
                            max_length=300,
                        ),
                    )
                )

            if h.maintenance_mode:
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.HOST_IN_MAINTENANCE,
                        severity=IssueSeverity.INFO,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.HOST,
                        subject_id=h.name,
                        subject_name=h.name,
                        datacenter=h_dc,
                        cluster=h_cl,
                        host=h.name,
                        observed_value="maintenance",
                        detail=screen_monitor_text(
                            f"Host {h.name} is in maintenance mode.",
                            max_length=300,
                        ),
                    )
                )

            cpu_pct = _effective_host_cpu(h)
            if cpu_pct > float(thresholds.host_cpu_percent):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.HOST_CPU_HIGH,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.HOST,
                        subject_id=h.name,
                        subject_name=h.name,
                        datacenter=h_dc,
                        cluster=h_cl,
                        host=h.name,
                        observed_value=cpu_pct,
                        threshold_value=thresholds.host_cpu_percent,
                        detail=screen_monitor_text(
                            f"Host {h.name} CPU usage is {cpu_pct:.1f}% "
                            f"(threshold {thresholds.host_cpu_percent}%).",
                            max_length=300,
                        ),
                    )
                )

            mem_pct = _effective_host_mem(h)
            if mem_pct > float(thresholds.host_memory_percent):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.HOST_MEMORY_HIGH,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.HOST,
                        subject_id=h.name,
                        subject_name=h.name,
                        datacenter=h_dc,
                        cluster=h_cl,
                        host=h.name,
                        observed_value=mem_pct,
                        threshold_value=thresholds.host_memory_percent,
                        detail=screen_monitor_text(
                            f"Host {h.name} memory usage is {mem_pct:.1f}% "
                            f"(threshold {thresholds.host_memory_percent}%).",
                            max_length=300,
                        ),
                    )
                )

        # 7. Datastore rule.
        for ds in snap.datastores:
            if datacenter is not None and ds.datacenter != datacenter:
                continue
            if cluster is not None and cluster not in ds.clusters:
                continue
            if host is not None:
                if host_clusters_for_selected_host:
                    if not (set(ds.clusters) & host_clusters_for_selected_host):
                        continue
                elif host_dcs_for_selected_host:
                    if ds.datacenter not in host_dcs_for_selected_host:
                        continue
                else:
                    continue

            used_pct = _effective_datastore_used(ds)
            if used_pct > float(thresholds.datastore_used_percent):
                ds_cl = ds.clusters[0] if len(ds.clusters) == 1 else None
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.DATASTORE_SPACE_LOW,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.DATASTORE,
                        subject_id=ds.name,
                        subject_name=ds.name,
                        datacenter=ds.datacenter or None,
                        cluster=ds_cl,
                        observed_value=used_pct,
                        threshold_value=thresholds.datastore_used_percent,
                        detail=screen_monitor_text(
                            f"Datastore {ds.name} is {used_pct:.1f}% full "
                            f"(threshold {thresholds.datastore_used_percent}%).",
                            max_length=300,
                        ),
                    )
                )

        # 8, 9, 10. VM rules.
        for evm in vms_by_platform.get(pid, ()):
            vm = evm.vm
            if datacenter is not None and vm.datacenter != datacenter:
                continue
            if cluster is not None and (vm.cluster or "") != cluster:
                continue
            if host is not None and (vm.host or "") != host:
                continue

            v_dc = vm.datacenter or None
            v_cl = vm.cluster or None
            v_host = vm.host or None

            if (
                evm.managed
                and vm.power_state is VmPowerState.POWERED_OFF
                and evm.instance_state in ACTIVE_INSTANCE_STATES
            ):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.VM_POWERED_OFF_IN_ACTIVE_INSTANCE,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.VM,
                        subject_id=vm.moid,
                        subject_name=vm.name,
                        datacenter=v_dc,
                        cluster=v_cl,
                        host=v_host,
                        folder_path=vm.folder_path,
                        instance_id=evm.instance_id,
                        instance_title=evm.instance_title,
                        tenant=evm.tenant,
                        observed_value=vm.power_state.value,
                        detail=screen_monitor_text(
                            f"Provisioned VM {vm.name} is powered off in active instance "
                            f"{evm.instance_title or evm.instance_id}.",
                            max_length=300,
                        ),
                    )
                )

            if (
                evm.managed
                and vm.power_state is VmPowerState.POWERED_ON
                and vm.tools_status is not VmToolsStatus.RUNNING
            ):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.VM_TOOLS_NOT_RUNNING,
                        severity=IssueSeverity.INFO,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.VM,
                        subject_id=vm.moid,
                        subject_name=vm.name,
                        datacenter=v_dc,
                        cluster=v_cl,
                        host=v_host,
                        folder_path=vm.folder_path,
                        instance_id=evm.instance_id,
                        instance_title=evm.instance_title,
                        tenant=evm.tenant,
                        observed_value=vm.tools_status.value,
                        detail=screen_monitor_text(
                            f"Running provisioned VM {vm.name} reports guest tools "
                            f"{vm.tools_status.value.replace('_', ' ')}.",
                            max_length=300,
                        ),
                    )
                )

            if vm.reservation_id is None and _in_range_folder(vm.folder_path, ov.range_folder):
                found.append(
                    VirtualizationIssue(
                        code=IssueCode.UNMANAGED_VM_IN_RANGE_FOLDER,
                        severity=IssueSeverity.WARNING,
                        platform_id=pid,
                        platform_name=pname,
                        platform_kind=pkind,
                        simulated=psim,
                        subject_kind=IssueSubjectKind.VM,
                        subject_id=vm.moid,
                        subject_name=vm.name,
                        datacenter=v_dc,
                        cluster=v_cl,
                        host=v_host,
                        folder_path=vm.folder_path,
                        observed_value=vm.folder_path,
                        detail=screen_monitor_text(
                            f"Unmanaged VM {vm.name} without a reservation tag sits in "
                            f"{vm.folder_path}.",
                            max_length=300,
                        ),
                    )
                )

    filtered = [
        issue
        for issue in found
        if (code is None or issue.code is code) and (severity is None or issue.severity is severity)
    ]
    ordered = tuple(
        sorted(
            filtered,
            key=lambda i: (
                _SEVERITY_ORDER[i.severity],
                _RULE_ORDER[i.code],
                i.platform_name.lower(),
                i.subject_name.lower(),
                i.subject_id,
            ),
        )
    )

    by_code: dict[IssueCode, list[VirtualizationIssue]] = {spec.code: [] for spec in ISSUE_RULES}
    for issue in ordered:
        by_code[issue.code].append(issue)

    rule_summaries: list[IssueRuleSummary] = []
    for spec in ISSUE_RULES:
        if code is not None and spec.code is not code:
            continue
        if severity is not None and spec.severity is not severity:
            continue
        items_for_rule = tuple(by_code[spec.code])
        rule_summaries.append(
            IssueRuleSummary(
                code=spec.code,
                severity=spec.severity,
                title=spec.title,
                description=spec.description,
                count=len(items_for_rule),
                items=items_for_rule,
            )
        )

    sev_counts = {
        IssueSeverity.ERROR.value: sum(1 for i in ordered if i.severity is IssueSeverity.ERROR),
        IssueSeverity.WARNING.value: sum(1 for i in ordered if i.severity is IssueSeverity.WARNING),
        IssueSeverity.INFO.value: sum(1 for i in ordered if i.severity is IssueSeverity.INFO),
    }

    return IssuesReport(
        thresholds=thresholds,
        total_issues=len(ordered),
        counts_by_severity=sev_counts,
        rules=tuple(rule_summaries),
        items=ordered,
    )
