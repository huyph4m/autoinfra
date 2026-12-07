"""Read models and bounded poll-stream store for virtualization monitoring (task T76; A4.4).

Per decision D21, a monitored vCenter (or simulated hypervisor) is always called a
**virtualization platform**, never a "tenant".

Covers:
* Asset summary rollups (overall, per platform type, per platform, and visibility-scoped
  provisioned VMs).
* Assets tree (``platform_type -> platform -> datacenter -> cluster -> host`` with status dots
  and counts).
* Platform detail, host rows, datastore rows, and lightweight VM rows for O(1)-store-call paging
  at 10,000 VMs.
* Bounded, time-ordered, text-screened alarms and events with error/warning/info counters.
* Monotonic poll-completion SSE stream store (``VirtualizationStreamStore``, in-memory and
  sqlite) enforcing strict A4.4 / invariant 16 tenant isolation.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    FrozenMap,
    InstanceId,
    InvariantViolationError,
    Name,
    ScenarioId,
    UtcDatetime,
    VirtualizationPlatformId,
)
from cyberrange.providers.esxi import (
    AlarmSeverity,
    EventLevel,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    screen_monitor_text,
)
from cyberrange.virtualization.models import (
    PlatformKind,
    PlatformStatus,
    VirtualizationPlatform,
    _check_safe_string,
)

MAX_AGGREGATED_ALARMS = 200
MAX_AGGREGATED_EVENTS = 1000
DEFAULT_MAX_VIRT_STREAM_EVENTS = 1000


class VirtualizationDataStatus(StrEnum):
    """Explicit readiness / freshness state for virtualization summary panels (A4.4, A4.5)."""

    OK = "ok"
    STALE = "stale"
    UNREACHABLE = "unreachable"
    NO_PLATFORMS = "no_platforms"
    MONITORING_OFF = "monitoring_off"
    NO_DATA = "no_data"


class AssetTreeStatusDot(StrEnum):
    """Status dot token matching the T69 ``TreeView`` status palette."""

    OK = "ok"
    WARNING = "warning"
    DANGER = "danger"
    INFO = "info"
    NEUTRAL = "neutral"


class AssetTreeNodeType(StrEnum):
    """Hierarchy level of an Assets tree node (amendment A4.4)."""

    PLATFORM_TYPE = "platform_type"
    PLATFORM = "platform"
    DATACENTER = "datacenter"
    CLUSTER = "cluster"
    HOST = "host"


# -- Summary read models --------------------------------------------------------------


class AssetSummaryRollup(DomainModel):
    """Aggregated capacity and asset counts computed directly from platform snapshots (T76 c1)."""

    platform_count: NonNegativeInt = 0
    vcenter_count: NonNegativeInt = 0
    simulated_count: NonNegativeInt = 0
    datacenter_count: NonNegativeInt = 0
    cluster_count: NonNegativeInt = 0
    resource_pool_count: NonNegativeInt = 0
    host_count: NonNegativeInt = 0
    clustered_host_count: NonNegativeInt = 0
    standalone_host_count: NonNegativeInt = 0
    connected_host_count: NonNegativeInt = 0
    datastore_count: NonNegativeInt = 0
    vm_count: NonNegativeInt = 0
    running_vm_count: NonNegativeInt = 0
    physical_cores: NonNegativeInt = 0
    cpu_capacity_mhz: NonNegativeInt = 0
    cpu_used_mhz: NonNegativeInt = 0
    cpu_usage_percent: float = 0.0
    memory_capacity_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    memory_usage_percent: float = 0.0
    storage_capacity_bytes: NonNegativeInt = 0
    storage_used_bytes: NonNegativeInt = 0
    storage_free_bytes: NonNegativeInt = 0
    storage_used_percent: float = 0.0
    last_poll_at: UtcDatetime | None = None
    last_good_poll_at: UtcDatetime | None = None


class PlatformTypeSummary(DomainModel):
    """Per-platform-type section of the Asset Summary panel (``vcenter`` vs ``simulated``)."""

    kind: PlatformKind
    label: str = Field(min_length=1, max_length=64)
    simulated: bool
    summary: AssetSummaryRollup


class PlatformAssetSummary(DomainModel):
    """Per-platform asset summary rollup (T76 c1)."""

    platform_id: VirtualizationPlatformId
    name: str = Field(min_length=1, max_length=100)
    kind: PlatformKind
    simulated: bool
    status: PlatformStatus
    has_data: bool
    reserved_vcpu: NonNegativeInt = 0
    reserved_memory_mb: NonNegativeInt = 0
    reserved_storage_gb: NonNegativeInt = 0
    summary: AssetSummaryRollup


class ProvisionedVmsRollup(DomainModel):
    """Visibility-scoped provisioned VM counters (safe for both admins and tenant users)."""

    vm_count: NonNegativeInt = 0
    running_vm_count: NonNegativeInt = 0
    powered_off_vm_count: NonNegativeInt = 0
    suspended_vm_count: NonNegativeInt = 0
    running_vcpu: NonNegativeInt = 0
    running_memory_mb: NonNegativeInt = 0
    running_storage_used_bytes: NonNegativeInt = 0
    running_storage_provisioned_bytes: NonNegativeInt = 0


class VirtualizationSummary(DomainModel):
    """Response model for ``GET /virtualization/summary`` (A4.4, T76 c1, c5).

    For tenant users holding ``virtualization.view``, ``overall`` is ``None`` and
    ``by_platform_type`` / ``by_platform`` are empty ``()`` so zero host, cluster, datastore,
    or platform figures are exposed (invariant 16).
    """

    scope: Literal["platform", "tenant"]
    tenant: Name | None = None
    monitoring_enabled: bool
    has_platforms: bool
    has_data: bool
    simulated: bool
    status: VirtualizationDataStatus
    last_seq: NonNegativeInt = 0
    overall: AssetSummaryRollup | None = None
    by_platform_type: tuple[PlatformTypeSummary, ...] = ()
    by_platform: tuple[PlatformAssetSummary, ...] = ()
    provisioned_vms: ProvisionedVmsRollup = Field(default_factory=ProvisionedVmsRollup)


# -- Tree read models -----------------------------------------------------------------


class AssetTreeNode(DomainModel):
    """One hierarchical node in the Virtualization Assets tree (amendment A4.4)."""

    id: str = Field(min_length=1, max_length=600)
    label: str = Field(min_length=1, max_length=256)
    node_type: AssetTreeNodeType
    status: AssetTreeStatusDot
    status_label: str = Field(min_length=1, max_length=64)
    simulated: bool = False
    kind: PlatformKind | None = None
    platform_id: VirtualizationPlatformId | None = None
    datacenter: str | None = None
    cluster: str | None = None
    host: str | None = None
    host_count: NonNegativeInt = 0
    vm_count: NonNegativeInt = 0
    running_vm_count: NonNegativeInt = 0
    children: tuple[AssetTreeNode, ...] = ()


class VirtualizationTree(DomainModel):
    """Complete Assets tree for ``GET /virtualization/tree``."""

    monitoring_enabled: bool
    has_platforms: bool
    nodes: tuple[AssetTreeNode, ...] = ()


# -- Detail, host, datastore & fast VM row models -------------------------------------


class PlatformHostItem(DomainModel):
    """One ESXi host enriched with its owning virtualization platform metadata."""

    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    host: MonitorHost

    @property
    def standalone(self) -> bool:
        return not self.host.cluster


class PlatformDatastoreItem(DomainModel):
    """One datastore enriched with its owning virtualization platform metadata."""

    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    datastore: MonitorDatastore


class PlatformDetail(DomainModel):
    """Detailed read-only view of one virtualization platform for ``GET /platforms/{id}``."""

    platform: VirtualizationPlatform
    has_data: bool
    partial: bool = False
    datacenters: tuple[str, ...] = ()
    resource_pool_count: NonNegativeInt = 0
    cluster_count: NonNegativeInt = 0
    host_count: NonNegativeInt = 0
    clustered_host_count: NonNegativeInt = 0
    standalone_host_count: NonNegativeInt = 0
    connected_host_count: NonNegativeInt = 0
    datastore_count: NonNegativeInt = 0
    vm_count: NonNegativeInt = 0
    running_vm_count: NonNegativeInt = 0
    physical_cores: NonNegativeInt = 0
    cpu_capacity_mhz: NonNegativeInt = 0
    cpu_used_mhz: NonNegativeInt = 0
    cpu_usage_percent: float = 0.0
    memory_capacity_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    memory_usage_percent: float = 0.0
    storage_capacity_bytes: NonNegativeInt = 0
    storage_used_bytes: NonNegativeInt = 0
    storage_free_bytes: NonNegativeInt = 0
    storage_used_percent: float = 0.0
    reserved_vcpu: NonNegativeInt = 0
    reserved_memory_mb: NonNegativeInt = 0
    reserved_storage_gb: NonNegativeInt = 0
    range_folder: str | None = None
    clusters: tuple[MonitorCluster, ...] = ()
    hosts: tuple[MonitorHost, ...] = ()
    datastores: tuple[MonitorDatastore, ...] = ()
    issue_counts: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VmListRow:
    """Lightweight pre-validated VM row enabling fast sorting/paging across 10,000+ VMs."""

    platform_id: VirtualizationPlatformId
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    vm: MonitorVm
    managed: bool
    instance_id: InstanceId | None = None
    instance_title: str | None = None
    instance_state: str | None = None
    tenant: Name | None = None
    owner: Name | None = None
    scenario_id: ScenarioId | None = None
    scenario_title: str | None = None


# -- Alarms & events read models ------------------------------------------------------


class EventCounters(DomainModel):
    """Severity counters for the Events & Alarms panel header (amendment A4.4)."""

    error: NonNegativeInt = 0
    warning: NonNegativeInt = 0
    info: NonNegativeInt = 0
    total: NonNegativeInt = 0


class AlarmCounters(DomainModel):
    """Triggered alarm counters by severity."""

    error: NonNegativeInt = 0
    warning: NonNegativeInt = 0
    total: NonNegativeInt = 0


class PlatformAlarmItem(DomainModel):
    """One bounded, text-screened triggered alarm tagged with its platform."""

    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    alarm_key: str = ""
    entity_kind: str = Field(min_length=1, max_length=64)
    entity_name: str = Field(min_length=1, max_length=256)
    name: str = Field(min_length=1, max_length=500)
    severity: AlarmSeverity
    triggered_at: UtcDatetime

    @field_validator("platform_name", "alarm_key", "entity_kind", "entity_name", "name")
    @classmethod
    def _screen_fields(cls, value: str) -> str:
        if not value:
            return value
        return _check_safe_string(
            screen_monitor_text(value, max_length=500),
            field_name="alarm_text",
            max_length=500,
        )


class PlatformEventItem(DomainModel):
    """One bounded, time-ordered, text-screened event tagged with its platform."""

    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    event_id: str = ""
    occurred_at: UtcDatetime
    level: EventLevel
    entity_kind: str = ""
    entity_name: str = ""
    message: str = Field(max_length=500)

    @field_validator("platform_name", "event_id", "entity_kind", "entity_name", "message")
    @classmethod
    def _screen_fields(cls, value: str) -> str:
        if not value:
            return value
        return _check_safe_string(
            screen_monitor_text(value, max_length=500),
            field_name="event_text",
            max_length=500,
        )


class EventsSnapshotResult(DomainModel):
    """Bounded, time-ordered alarms and events for the selected scope before pagination."""

    alarms: tuple[PlatformAlarmItem, ...] = ()
    alarm_counters: AlarmCounters = Field(default_factory=AlarmCounters)
    events: tuple[PlatformEventItem, ...] = ()
    counters: EventCounters = Field(default_factory=EventCounters)


# -- Poll SSE stream models & store ---------------------------------------------------


class VirtualizationPollStreamRecord(DomainModel):
    """Internal bounded poll-stream record stored once per completed poll."""

    seq: PositiveInt
    at: UtcDatetime
    kind: Literal["poll"] = "poll"
    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: PlatformKind
    simulated: bool
    status: PlatformStatus
    succeeded: bool
    duration_ms: NonNegativeInt
    error_code: str | None = None
    visible_tenant_vm_counts: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)


class VirtualizationStreamEvent(DomainModel):
    """Viewer-scoped SSE event delivered on ``GET /virtualization/stream`` (T76 c5, c6).

    * Platform administrators receive platform poll details (``platform_name``, ``status``,
      ``succeeded``, ``duration_ms``, ``error_code``).
    * Tenant users receive **only** notifications for polls affecting their own tenant's
      provisioned VMs, with ``tenant`` and ``provisioned_vm_count`` for their own tenant and
      ``None`` for every platform-capacity/status/error field — zero cross-tenant or
      host/platform leakage (invariant 16).
    """

    seq: PositiveInt
    at: UtcDatetime
    kind: Literal["poll"] = "poll"
    platform_id: VirtualizationPlatformId
    platform_kind: PlatformKind
    simulated: bool
    platform_name: str | None = None
    status: PlatformStatus | None = None
    succeeded: bool | None = None
    duration_ms: NonNegativeInt | None = None
    error_code: str | None = None
    tenant: Name | None = None
    provisioned_vm_count: NonNegativeInt | None = None


@runtime_checkable
class VirtualizationStreamStore(Protocol):
    """Bounded monotonic sequence store for ``GET /virtualization/stream``."""

    def append_poll(
        self,
        *,
        at: Any,
        platform_id: str,
        platform_name: str,
        platform_kind: PlatformKind,
        simulated: bool,
        status: PlatformStatus,
        succeeded: bool,
        duration_ms: int,
        error_code: str | None,
        visible_tenant_vm_counts: dict[str, int],
    ) -> VirtualizationPollStreamRecord: ...

    def list_after(
        self,
        *,
        after: int = 0,
        limit: int = 500,
    ) -> tuple[VirtualizationPollStreamRecord, ...]: ...

    def last_seq(self) -> int: ...

    def delete_platform(self, platform_id: str) -> None: ...

    def close(self) -> None: ...


class InMemoryVirtualizationStreamStore:
    """Thread-safe bounded in-memory :class:`VirtualizationStreamStore`."""

    def __init__(self, *, max_events: int = DEFAULT_MAX_VIRT_STREAM_EVENTS) -> None:
        if max_events < 1:
            raise DomainValidationError(
                "max_events must be at least 1",
                code="invalid_max_events",
            )
        self._max_events = int(max_events)
        self._events: list[VirtualizationPollStreamRecord] = []
        self._seq = 0
        self._lock = threading.RLock()

    def append_poll(
        self,
        *,
        at: Any,
        platform_id: str,
        platform_name: str,
        platform_kind: PlatformKind,
        simulated: bool,
        status: PlatformStatus,
        succeeded: bool,
        duration_ms: int,
        error_code: str | None,
        visible_tenant_vm_counts: dict[str, int],
    ) -> VirtualizationPollStreamRecord:
        with self._lock:
            seq = self._seq + 1
            rec = VirtualizationPollStreamRecord.parse(
                {
                    "seq": seq,
                    "at": at,
                    "kind": "poll",
                    "platform_id": platform_id,
                    "platform_name": platform_name,
                    "platform_kind": platform_kind,
                    "simulated": simulated,
                    "status": status,
                    "succeeded": succeeded,
                    "duration_ms": duration_ms,
                    "error_code": error_code,
                    "visible_tenant_vm_counts": dict(sorted(visible_tenant_vm_counts.items())),
                }
            )
            self._seq = seq
            self._events.append(rec)
            if len(self._events) > self._max_events:
                del self._events[: len(self._events) - self._max_events]
            return rec

    def list_after(
        self,
        *,
        after: int = 0,
        limit: int = 500,
    ) -> tuple[VirtualizationPollStreamRecord, ...]:
        with self._lock:
            found = [e for e in self._events if e.seq > after]
            return tuple(found[: max(1, int(limit))])

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def delete_platform(self, platform_id: str) -> None:
        with self._lock:
            self._events = [e for e in self._events if e.platform_id != platform_id]

    def close(self) -> None:
        return None


_STREAM_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS virtualization_stream_meta (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    last_seq INTEGER NOT NULL
);
INSERT OR IGNORE INTO virtualization_stream_meta (singleton, last_seq) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS virtualization_stream_events (
    seq INTEGER PRIMARY KEY,
    platform_id TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS virt_stream_platform
    ON virtualization_stream_events (platform_id, seq);
"""


class SqliteVirtualizationStreamStore:
    """Durable bounded sqlite :class:`VirtualizationStreamStore`."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_events: int = DEFAULT_MAX_VIRT_STREAM_EVENTS,
    ) -> None:
        if max_events < 1:
            raise DomainValidationError(
                "max_events must be at least 1",
                code="invalid_max_events",
            )
        self._path = Path(path)
        self._max_events = int(max_events)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
            self._db.executescript(_STREAM_SQLITE_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _load(row: tuple[Any, ...]) -> VirtualizationPollStreamRecord:
        seq, platform_id, document = row
        try:
            rec = VirtualizationPollStreamRecord.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored virtualization stream event {seq} is corrupt",
                code="virtualization_stream_corrupt",
                details={"seq": seq},
            ) from exc
        if (rec.seq, rec.platform_id) != (seq, platform_id):
            raise InvariantViolationError(
                f"stored virtualization stream event {seq} does not match indexed columns",
                code="virtualization_stream_corrupt",
                details={"seq": seq},
            )
        return rec

    def append_poll(
        self,
        *,
        at: Any,
        platform_id: str,
        platform_name: str,
        platform_kind: PlatformKind,
        simulated: bool,
        status: PlatformStatus,
        succeeded: bool,
        duration_ms: int,
        error_code: str | None,
        visible_tenant_vm_counts: dict[str, int],
    ) -> VirtualizationPollStreamRecord:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                meta_seq = int(
                    self._db.execute(
                        "SELECT last_seq FROM virtualization_stream_meta WHERE singleton = 1"
                    ).fetchone()[0]
                )
                max_row = int(
                    self._db.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM virtualization_stream_events"
                    ).fetchone()[0]
                )
                seq = max(meta_seq, max_row) + 1
                rec = VirtualizationPollStreamRecord.parse(
                    {
                        "seq": seq,
                        "at": at,
                        "kind": "poll",
                        "platform_id": platform_id,
                        "platform_name": platform_name,
                        "platform_kind": platform_kind,
                        "simulated": simulated,
                        "status": status,
                        "succeeded": succeeded,
                        "duration_ms": duration_ms,
                        "error_code": error_code,
                        "visible_tenant_vm_counts": dict(sorted(visible_tenant_vm_counts.items())),
                    }
                )
                self._db.execute(
                    "UPDATE virtualization_stream_meta SET last_seq = ? WHERE singleton = 1",
                    (seq,),
                )
                self._db.execute(
                    "INSERT INTO virtualization_stream_events (seq, platform_id, document) "
                    "VALUES (?, ?, ?)",
                    (rec.seq, rec.platform_id, rec.model_dump_json()),
                )
                if rec.seq > self._max_events:
                    self._db.execute(
                        "DELETE FROM virtualization_stream_events WHERE seq <= ?",
                        (rec.seq - self._max_events,),
                    )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return rec

    def list_after(
        self,
        *,
        after: int = 0,
        limit: int = 500,
    ) -> tuple[VirtualizationPollStreamRecord, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, platform_id, document FROM virtualization_stream_events "
                "WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (int(after), max(1, int(limit))),
            ).fetchall()
        return tuple(self._load(r) for r in rows)

    def last_seq(self) -> int:
        with self._lock:
            meta_seq = int(
                self._db.execute(
                    "SELECT last_seq FROM virtualization_stream_meta WHERE singleton = 1"
                ).fetchone()[0]
            )
            max_row = int(
                self._db.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM virtualization_stream_events"
                ).fetchone()[0]
            )
        return max(meta_seq, max_row)

    def delete_platform(self, platform_id: str) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "DELETE FROM virtualization_stream_events WHERE platform_id = ?",
                    (platform_id,),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
