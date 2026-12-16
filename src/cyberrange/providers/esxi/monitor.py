"""Read-only vCenter monitoring readers: deterministic fake and lazy pyVmomi reader (task T74).

Implements :class:`~cyberrange.providers.esxi.monitor_models.VSphereMonitorReader` for
amendment A4.4 without mutating vCenter:

* :class:`FakeVSphereMonitorReader` — deterministic in-memory reader for default composition
  and tests. Supports direct planting of every A4.4 object (clusters, hosts, datastores, VMs,
  templates, alarms, events) or sharing an existing :class:`FakeVSphereClient`.
* :class:`PyVmomiMonitorReader` — real vCenter reader importing ``pyVmomi`` / ``pyVim``
  lazily inside ``providers/esxi`` only, reading inventory through
  ``PropertyCollector.RetrievePropertiesEx`` / ``ContinueRetrievePropertiesEx`` in bounded
  pages under an injected :class:`~cyberrange.domain.Clock` deadline, flagging snapshots
  ``partial=True`` when cut short by timeout, sharing an existing :class:`PyVmomiClient`
  session when provided, and exposing zero mutating methods.

Per decision D21, a vCenter is always called a virtualization platform, never a "tenant".
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import ssl
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from cyberrange.domain import (
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdPrefix,
    SecretRef,
    SystemClock,
    ensure_utc,
    is_entity_id,
)
from cyberrange.providers.esxi.client import AboutInfo, FakeVSphereClient
from cyberrange.providers.esxi.credentials import (
    CredentialResolutionError,
    VSphereCredentials,
    env_var_names,
    resolve_vcenter_credentials,
)
from cyberrange.providers.esxi.monitor_models import (
    MAX_ENTITY_NAME_LENGTH,
    MAX_FOLDER_PATH_LENGTH,
    MAX_MONITOR_TEXT_LENGTH,
    MONITOR_AUTH_FAILED,
    MONITOR_NOT_CONNECTED,
    MONITOR_NOT_VCENTER,
    MONITOR_PYVMOMI_UNAVAILABLE,
    MONITOR_READ_FAILED,
    MONITOR_TIMEOUT,
    MONITOR_TLS_FAILED,
    MONITOR_UNREACHABLE,
    AlarmSeverity,
    EventLevel,
    HostConnectionState,
    HostPowerState,
    MonitorAlarm,
    MonitorCluster,
    MonitorDatastore,
    MonitorEvent,
    MonitorHost,
    MonitorHostVmkNic,
    MonitorPlatformMetadata,
    MonitorPortGroup,
    MonitorSwitch,
    MonitorVm,
    SwitchType,
    VlanMode,
    VmPowerState,
    VmToolsStatus,
    VSphereMonitorError,
    VSphereMonitorSnapshot,
    compute_percent,
    screen_monitor_text,
    split_monitor_endpoint,
    validate_monitor_endpoint,
)
from cyberrange.providers.esxi.pyvmomi_client import FIELD_RESERVATION, PyVmomiClient

DEFAULT_MONITOR_PAGE_SIZE = 100
MAX_MONITOR_PAGE_SIZE = 1000
DEFAULT_MONITOR_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_MONITOR_ALARMS = 100
DEFAULT_MAX_MONITOR_EVENTS = 100
MAX_MONITOR_BOUND = 1000
_MAX_PARENT_DEPTH = 64

#: Explicit allow-list of every vSphere API / session call the monitoring reader may invoke.
#: Zero mutating operations exist on this list.
READ_ONLY_VSPHERE_CALLS: frozenset[str] = frozenset(
    {
        "SmartConnect",
        "Disconnect",
        "ServiceInstance.RetrieveContent",
        "PropertyCollector.RetrievePropertiesEx",
        "PropertyCollector.ContinueRetrievePropertiesEx",
        "PropertyCollector.CancelRetrievePropertiesEx",
        "EventManager.QueryEvents",
    }
)

# Opt-in live vCenter monitoring test environment variables (criterion 6).
LIVE_MONITOR_OPT_IN = "CYBERRANGE_LIVE_VCENTER_MONITOR"
LIVE_MONITOR_ENDPOINT_VAR = "CYBERRANGE_LIVE_VCENTER_ENDPOINT"
LIVE_MONITOR_CREDENTIAL_REF_VAR = "CYBERRANGE_LIVE_VCENTER_CREDENTIAL_REF"
LIVE_MONITOR_VERIFY_TLS_VAR = "CYBERRANGE_LIVE_VCENTER_VERIFY_TLS"


def _clamp_bound(value: int, *, name: str, maximum: int = MAX_MONITOR_BOUND) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > maximum:
        raise DomainValidationError(
            f"{name} must be an integer between 1 and {maximum}",
            code=f"invalid_{name}",
        )
    return value


def _clamp_timeout(timeout_seconds: float | None, default: float) -> float:
    chosen = default if timeout_seconds is None else float(timeout_seconds)
    if chosen <= 0:
        raise DomainValidationError(
            "timeout_seconds must be positive",
            code="invalid_timeout",
        )
    return chosen


def _normalize_vcenter_datetime(value: Any) -> datetime | None:
    """Normalise a vSphere ``xsd:dateTime`` (aware or UTC-naive) to aware UTC."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return ensure_utc(value)


def _extract_reservation_id(custom_field_val: str | None, annotation_val: str | None) -> str | None:
    """Resolve a VM's cyber-range reservation tag from ``cr.reservation`` or ``annotation``.

    Non-``ReservationId`` free-text notes are ignored so arbitrary VM annotations are never
    mistaken for reservation tags or leaked as identifiers. Contradictory valid reservation
    tags fail closed to ``None`` (treated as unmanaged).
    """
    cf_clean = custom_field_val.strip() if isinstance(custom_field_val, str) else ""
    ann_clean = annotation_val.strip() if isinstance(annotation_val, str) else ""
    cf_valid = cf_clean if cf_clean and is_entity_id(cf_clean, IdPrefix.RESERVATION) else None
    ann_valid = ann_clean if ann_clean and is_entity_id(ann_clean, IdPrefix.RESERVATION) else None
    if cf_valid is not None and ann_valid is not None and cf_valid != ann_valid:
        return None
    if cf_valid is not None:
        return cf_valid
    if cf_clean:
        # Custom field cr.reservation was explicitly set to a malformed value: fail closed.
        return None
    return ann_valid


# -- deterministic in-memory fake reader ----------------------------------------------


class FakeVSphereMonitorReader:
    """Deterministic in-memory :class:`VSphereMonitorReader` for tests and default wiring.

    Tests can plant clusters, hosts, datastores, VMs, templates (which are excluded from VM
    results), triggered alarms, and events, or build a reader directly from an existing
    :class:`FakeVSphereClient` via :meth:`from_fake_client`.
    """

    def __init__(
        self,
        *,
        endpoint: str = "vcenter.simulated.internal",
        clock: Clock | None = None,
        product_version: str = "8.0.2",
        product_name: str = "VMware vCenter Server (simulated)",
        instance_uuid: str = "fake-vc-0001",
        is_vcenter: bool = True,
        datacenters: Iterable[str] = (),
        resource_pool_count: int = 0,
        clusters: Iterable[MonitorCluster] = (),
        hosts: Iterable[MonitorHost] = (),
        datastores: Iterable[MonitorDatastore] = (),
        vms: Iterable[MonitorVm] = (),
        switches: Iterable[MonitorSwitch] = (),
        portgroups: Iterable[MonitorPortGroup] = (),
        templates: Iterable[str] = (),
        alarms: Iterable[MonitorAlarm] = (),
        events: Iterable[MonitorEvent] = (),
        max_alarms: int = DEFAULT_MAX_MONITOR_ALARMS,
        max_events: int = DEFAULT_MAX_MONITOR_EVENTS,
        default_timeout_seconds: float = DEFAULT_MONITOR_TIMEOUT_SECONDS,
        fake_client: FakeVSphereClient | None = None,
    ) -> None:
        self._endpoint = validate_monitor_endpoint(endpoint)
        self._clock = clock if clock is not None else SystemClock()
        self._product_version = product_version
        self._product_name = screen_monitor_text(product_name)
        self._instance_uuid = instance_uuid
        self._is_vcenter = is_vcenter
        self._datacenters: set[str] = set(datacenters)
        self._resource_pool_count = max(0, int(resource_pool_count))
        self._clusters: list[MonitorCluster] = list(clusters)
        self._hosts: list[MonitorHost] = list(hosts)
        self._datastores: list[MonitorDatastore] = list(datastores)
        self._vms: list[MonitorVm] = list(vms)
        self._switches: list[MonitorSwitch] = list(switches)
        self._portgroups: list[MonitorPortGroup] = list(portgroups)
        self._templates: set[str] = set(templates)
        self._alarms: list[MonitorAlarm] = list(alarms)
        self._events: list[MonitorEvent] = list(events)
        self._max_alarms = _clamp_bound(max_alarms, name="max_alarms")
        self._max_events = _clamp_bound(max_events, name="max_events")
        self._default_timeout = _clamp_timeout(
            default_timeout_seconds, DEFAULT_MONITOR_TIMEOUT_SECONDS
        )
        self._fake_client = fake_client
        self._connected = False
        self._connect_error_code: str | None = None
        self._snapshot_error_code: str | None = None
        self._force_partial = False

    @classmethod
    def from_fake_client(
        cls,
        client: FakeVSphereClient,
        *,
        clock: Clock | None = None,
        max_alarms: int = DEFAULT_MAX_MONITOR_ALARMS,
        max_events: int = DEFAULT_MAX_MONITOR_EVENTS,
    ) -> FakeVSphereMonitorReader:
        """Share a :class:`FakeVSphereClient` site inventory read-only."""
        cfg = client.config
        about = client.about()
        dc = str(cfg.datacenter)
        clusters: list[MonitorCluster] = []
        hosts: list[MonitorHost] = []
        for idx, c_spec in enumerate(cfg.clusters, start=1):
            cores = max(1, int(c_spec.vcpu) // 2)
            cap_mhz = cores * 2400
            mem_mb = int(c_spec.memory_mb)
            clusters.append(
                MonitorCluster(
                    name=str(c_spec.name),
                    datacenter=dc,
                    host_count=1,
                    physical_cores=cores,
                    cpu_capacity_mhz=cap_mhz,
                    cpu_used_mhz=0,
                    cpu_usage_percent=0.0,
                    memory_capacity_mb=mem_mb,
                    memory_used_mb=0,
                    memory_usage_percent=0.0,
                )
            )
            hosts.append(
                MonitorHost(
                    name=f"esx-{idx:02d}.{client.site}.simulated",
                    datacenter=dc,
                    cluster=str(c_spec.name),
                    connection_state=HostConnectionState.CONNECTED,
                    power_state=HostPowerState.POWERED_ON,
                    maintenance_mode=False,
                    esxi_version=about.version,
                    cpu_model="Simulated Xeon Gold 6338",
                    cpu_sockets=max(1, cores // 16),
                    physical_cores=cores,
                    logical_threads=cores * 2,
                    cpu_capacity_mhz=cap_mhz,
                    cpu_used_mhz=0,
                    cpu_usage_percent=0.0,
                    memory_total_mb=mem_mb,
                    memory_used_mb=0,
                    memory_usage_percent=0.0,
                    uptime_seconds=86_400,
                    vmknics=(
                        MonitorHostVmkNic(
                            device="vmk0",
                            mac_address=f"00:50:56:a1:00:{idx:02x}",
                            ip_address=f"10.20.0.{10 + idx}",
                            prefix_length=24,
                            portgroup="Management Network",
                            switch_name="vSwitch0",
                            vlan_id=10,
                            services=("management",),
                        ),
                    ),
                )
            )
        host_names = tuple(h.name for h in hosts)
        dvs = cfg.distributed_switch
        vlan_ranges = tuple(f"{r.first}-{r.last}" for r in dvs.range_vlans)
        switches = [
            MonitorSwitch(
                name="vSwitch0",
                datacenter=dc,
                switch_type=SwitchType.STANDARD,
                version=about.version,
                mtu=1500,
                uplinks=("vmnic0", "vmnic1"),
                hosts=host_names,
                portgroup_count=1,
                connected_vms=0,
                vlan_ranges=("10",),
            ),
            MonitorSwitch(
                name=str(dvs.name),
                datacenter=dc,
                switch_type=SwitchType.DISTRIBUTED,
                version=about.version,
                mtu=1500,
                uplinks=("vmnic2", "vmnic3"),
                hosts=host_names,
                portgroup_count=1,
                connected_vms=0,
                vlan_ranges=vlan_ranges,
            ),
        ]
        portgroups = [
            MonitorPortGroup(
                name="Management Network",
                datacenter=dc,
                switch_name="vSwitch0",
                switch_type=SwitchType.STANDARD,
                vlan_id=10,
                vlan_mode=VlanMode.ACCESS,
                subnet_cidr="10.20.0.0/24",
                port_count=128,
                connected_vms=0,
                hosts=host_names,
            ),
            MonitorPortGroup(
                name=f"{dvs.name}-uplink-trunk",
                datacenter=dc,
                switch_name=str(dvs.name),
                switch_type=SwitchType.DISTRIBUTED,
                vlan_range=vlan_ranges[0] if vlan_ranges else None,
                vlan_mode=VlanMode.TRUNK if vlan_ranges else VlanMode.NONE,
                port_count=256,
                connected_vms=0,
                hosts=host_names,
            ),
        ]
        datastores: list[MonitorDatastore] = []
        for ds_spec in cfg.datastores:
            free_bytes = int(ds_spec.free_gb) * 1024 * 1024 * 1024
            cap_bytes = max(free_bytes, int(free_bytes * 1.25))
            used_bytes = cap_bytes - free_bytes
            datastores.append(
                MonitorDatastore(
                    name=str(ds_spec.name),
                    datacenter=dc,
                    datastore_type="VMFS",
                    capacity_bytes=cap_bytes,
                    free_bytes=free_bytes,
                    used_bytes=used_bytes,
                    used_percent=compute_percent(used_bytes, cap_bytes),
                    accessible=True,
                    clusters=tuple(str(c) for c in ds_spec.clusters),
                )
            )
        return cls(
            endpoint=str(cfg.vcenter.endpoint),
            clock=clock,
            product_version=about.version,
            instance_uuid=about.instance_uuid,
            is_vcenter=(about.api_type == "VirtualCenter"),
            datacenters=(dc,),
            resource_pool_count=1,
            clusters=clusters,
            hosts=hosts,
            datastores=datastores,
            switches=switches,
            portgroups=portgroups,
            max_alarms=max_alarms,
            max_events=max_events,
            fake_client=client,
        )

    # -- test planting & fault helpers (never mutate any real vCenter) ----------------

    def plant_cluster(self, cluster: MonitorCluster) -> None:
        self._clusters = [
            c
            for c in self._clusters
            if (c.datacenter, c.name) != (cluster.datacenter, cluster.name)
        ]
        self._clusters.append(cluster)

    def plant_host(self, host: MonitorHost) -> None:
        self._hosts = [
            h for h in self._hosts if (h.datacenter, h.name) != (host.datacenter, host.name)
        ]
        self._hosts.append(host)

    def plant_datastore(self, datastore: MonitorDatastore) -> None:
        self._datastores = [
            d
            for d in self._datastores
            if (d.datacenter, d.name) != (datastore.datacenter, datastore.name)
        ]
        self._datastores.append(datastore)

    def plant_vm(self, vm: MonitorVm) -> None:
        self._vms = [v for v in self._vms if v.moid != vm.moid]
        self._vms.append(vm)

    def plant_switch(self, switch: MonitorSwitch) -> None:
        self._switches = [
            s for s in self._switches if (s.datacenter, s.name) != (switch.datacenter, switch.name)
        ]
        self._switches.append(switch)

    def plant_portgroup(self, portgroup: MonitorPortGroup) -> None:
        self._portgroups = [
            pg
            for pg in self._portgroups
            if (pg.datacenter, pg.switch_name, pg.name)
            != (portgroup.datacenter, portgroup.switch_name, portgroup.name)
        ]
        self._portgroups.append(portgroup)

    def plant_template(self, name: str) -> None:
        """Plant a template name; templates are never returned as VMs in snapshots."""
        self._templates.add(name)

    def plant_alarm(self, alarm: MonitorAlarm) -> None:
        self._alarms.append(alarm)

    def plant_event(
        self,
        *,
        occurred_at: datetime,
        level: EventLevel,
        message: str,
        entity_kind: str = "",
        entity_name: str = "",
        event_id: str = "",
    ) -> MonitorEvent:
        screened = MonitorEvent(
            event_id=event_id,
            occurred_at=occurred_at,
            level=level,
            entity_kind=screen_monitor_text(entity_kind, max_length=64),
            entity_name=screen_monitor_text(entity_name, max_length=MAX_ENTITY_NAME_LENGTH),
            message=screen_monitor_text(message, max_length=MAX_MONITOR_TEXT_LENGTH),
        )
        self._events.append(screened)
        return screened

    def fail_connect(self, code: str | None) -> None:
        """Simulate a connection failure with ``code`` on subsequent :meth:`connect` calls."""
        self._connect_error_code = code

    def fail_snapshot(self, code: str | None) -> None:
        """Simulate a poll failure with ``code`` on subsequent :meth:`snapshot` calls."""
        self._snapshot_error_code = code

    def set_partial(self, partial: bool) -> None:
        """Simulate a timeout-truncated partial snapshot."""
        self._force_partial = partial

    # -- VSphereMonitorReader protocol ------------------------------------------------

    def connect(self) -> AboutInfo:
        if self._connect_error_code is not None:
            raise VSphereMonitorError(
                f"simulated vCenter connection failure ({self._connect_error_code})",
                code=self._connect_error_code,
            )
        api_type = "VirtualCenter" if self._is_vcenter else "HostAgent"
        if self._fake_client is not None:
            api_type = self._fake_client.about().api_type
        if api_type != "VirtualCenter":
            raise VSphereMonitorError(
                "endpoint is not a vCenter Server; standalone ESXi hosts are not supported",
                code=MONITOR_NOT_VCENTER,
                details={"api_type": api_type},
            )
        self._connected = True
        return AboutInfo(
            api_type="VirtualCenter",
            version=self._product_version,
            instance_uuid=self._instance_uuid,
        )

    def disconnect(self) -> None:
        self._connected = False

    def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
        _clamp_timeout(timeout_seconds, self._default_timeout)
        if not self._connected:
            raise VSphereMonitorError(
                "monitor reader is not connected to vCenter",
                code=MONITOR_NOT_CONNECTED,
            )
        if self._snapshot_error_code is not None:
            raise VSphereMonitorError(
                f"simulated vCenter snapshot failure ({self._snapshot_error_code})",
                code=self._snapshot_error_code,
            )
        now = self._clock.now()
        vms = self._collect_vms(now)
        hosts = self._reconcile_hosts(vms)
        pools = self._count_resource_pools(vms)

        sorted_alarms = sorted(
            self._alarms,
            key=lambda a: (
                -a.triggered_at.timestamp(),
                a.severity.value,
                a.entity_kind,
                a.entity_name,
                a.name,
                a.alarm_key,
            ),
        )[: self._max_alarms]
        sorted_events = sorted(
            self._events,
            key=lambda e: (
                -e.occurred_at.timestamp(),
                e.level.value,
                e.entity_kind,
                e.entity_name,
                e.event_id,
                e.message,
            ),
        )[: self._max_events]

        return VSphereMonitorSnapshot(
            platform=MonitorPlatformMetadata(
                endpoint=self._endpoint,
                api_type="VirtualCenter",
                product_version=self._product_version,
                product_name=self._product_name,
                instance_uuid=self._instance_uuid,
                polled_at=now,
                partial=self._force_partial,
                simulated=True,
            ),
            datacenters=tuple(sorted(self._datacenters)),
            resource_pool_count=pools,
            clusters=tuple(self._clusters),
            hosts=tuple(hosts),
            datastores=tuple(self._datastores),
            vms=tuple(vms),
            switches=tuple(self._switches),
            portgroups=tuple(self._portgroups),
            alarms=tuple(sorted_alarms),
            events=tuple(sorted_events),
        )

    def _collect_vms(self, now: datetime) -> list[MonitorVm]:
        by_moid: dict[str, MonitorVm] = {
            vm.moid: vm for vm in self._vms if vm.name not in self._templates
        }
        if self._fake_client is not None:
            cfg = self._fake_client.config
            dc = str(cfg.datacenter)
            default_cluster = str(cfg.clusters[0].name) if cfg.clusters else None
            default_host = self._hosts[0].name if self._hosts else None
            folders = {r.id: r.name for r in self._fake_client.inventory() if r.kind == "folder"}
            pools = {
                r.id: r.name for r in self._fake_client.inventory() if r.kind == "resource_pool"
            }
            all_rows = [*self._fake_client.inventory(), *self._fake_client.foreign_objects()]
            for row in all_rows:
                if row.kind != "vm" or row.id in by_moid:
                    continue
                attrs = row.attributes
                folder_id = str(attrs.get("folder") or row.parent_id or "")
                folder_leaf = folders.get(folder_id)
                folder_path = (
                    f"{cfg.range_folder}/{folder_leaf}" if folder_leaf else str(cfg.range_folder)
                )
                pool_id = str(attrs.get("resource_pool") or "")
                pool_name = pools.get(pool_id) or (pool_id or None)
                power = (
                    VmPowerState.POWERED_ON
                    if row.running
                    else (
                        VmPowerState.SUSPENDED
                        if attrs.get("power") == "suspended"
                        else VmPowerState.POWERED_OFF
                    )
                )
                vcpu = int(attrs.get("cpu") or 2)
                mem_mb = int(attrs.get("memory_mb") or 2048)
                storage_gb = int(attrs.get("storage_gb") or 20)
                prov_bytes = storage_gb * 1024 * 1024 * 1024
                used_bytes = prov_bytes // 2
                res_id = _extract_reservation_id(
                    row.reservation_id,
                    str(attrs.get("annotation") or ""),
                )
                by_moid[row.id] = MonitorVm(
                    moid=row.id,
                    name=row.name,
                    power_state=power,
                    folder_path=folder_path,
                    datacenter=dc,
                    cluster=str(attrs.get("cluster") or default_cluster or "") or None,
                    host=default_host,
                    resource_pool=pool_name,
                    vcpu=vcpu,
                    memory_mb=mem_mb,
                    storage_provisioned_bytes=prov_bytes,
                    storage_used_bytes=used_bytes,
                    powered_on_since=now if power is VmPowerState.POWERED_ON else None,
                    running_seconds=0 if power is VmPowerState.POWERED_ON else None,
                    guest_os_family="linuxGuest",
                    tools_status=(
                        VmToolsStatus.RUNNING
                        if power is VmPowerState.POWERED_ON
                        else VmToolsStatus.NOT_RUNNING
                    ),
                    reservation_id=res_id,  # type: ignore[arg-type]
                )
        result: list[MonitorVm] = []
        for vm in by_moid.values():
            if (
                vm.power_state is VmPowerState.POWERED_ON
                and vm.powered_on_since is not None
                and vm.running_seconds is None
            ):
                elapsed = max(0, int((now - vm.powered_on_since).total_seconds()))
                vm = vm.evolve(running_seconds=elapsed)
            result.append(vm)
        return result

    def _reconcile_hosts(self, vms: list[MonitorVm]) -> list[MonitorHost]:
        totals: dict[str, int] = {}
        running: dict[str, int] = {}
        for vm in vms:
            if vm.host:
                totals[vm.host] = totals.get(vm.host, 0) + 1
                if vm.power_state is VmPowerState.POWERED_ON:
                    running[vm.host] = running.get(vm.host, 0) + 1
        updated: list[MonitorHost] = []
        for host in self._hosts:
            counted_total = totals.get(host.name, 0)
            counted_running = running.get(host.name, 0)
            new_total = max(host.total_vms, counted_total)
            new_running = max(host.running_vms, counted_running)
            if (new_total, new_running) != (host.total_vms, host.running_vms):
                host = host.evolve(total_vms=new_total, running_vms=new_running)
            updated.append(host)
        return updated

    def _count_resource_pools(self, vms: list[MonitorVm]) -> int:
        distinct_vm_pools = {vm.resource_pool for vm in vms if vm.resource_pool}
        extra_client_pools = 0
        if self._fake_client is not None:
            extra_client_pools = sum(
                1 for r in self._fake_client.inventory() if r.kind == "resource_pool"
            )
        return max(self._resource_pool_count, len(distinct_vm_pools), extra_client_pools)


# -- lazy pyVmomi helpers & error mapping ---------------------------------------------


def _load_pyvmomi() -> tuple[Any, Any]:
    """Import ``pyVmomi.vim`` and ``pyVmomi.vmodl`` lazily (optional ``esxi`` extra)."""
    try:
        from pyVmomi import vim, vmodl
    except ModuleNotFoundError:
        raise VSphereMonitorError(
            "the optional pyVmomi package is not installed",
            code=MONITOR_PYVMOMI_UNAVAILABLE,
        ) from None
    return vim, vmodl


def _smart_connect(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    verify_tls: bool,
    ca_pem: str | None,
    timeout_seconds: float,
) -> Any:
    try:
        from pyVim.connect import SmartConnect
    except ModuleNotFoundError:
        raise VSphereMonitorError(
            "the optional pyVmomi package is not installed",
            code=MONITOR_PYVMOMI_UNAVAILABLE,
        ) from None

    if verify_tls:
        ssl_context = (
            ssl.create_default_context(cadata=ca_pem) if ca_pem else ssl.create_default_context()
        )
    else:
        ssl_context = ssl._create_unverified_context()

    return SmartConnect(
        host=host,
        port=port,
        user=user,
        pwd=password,
        sslContext=ssl_context,
        connectionPoolTimeout=max(1, int(timeout_seconds)),
    )


def _smart_disconnect(service_instance: Any) -> None:
    try:
        from pyVim.connect import Disconnect

        Disconnect(service_instance)
    except Exception:
        pass


def _is_auth_fault(item: BaseException, vim_mod: Any) -> bool:
    cls_name = type(item).__name__
    if cls_name in {"InvalidLogin", "NoPermission", "NotAuthenticated"}:
        return True
    if getattr(item, "status", None) == 401 or getattr(item, "code", None) == 401:
        return True
    if vim_mod is not None:
        fault_ns = getattr(vim_mod, "fault", None)
        for fault_name in ("InvalidLogin", "NoPermission", "NotAuthenticated"):
            fault_cls = getattr(fault_ns, fault_name, None)
            if isinstance(fault_cls, type) and isinstance(item, fault_cls):
                return True
    return False


def _classify_vsphere_exception(exc: BaseException, *, vim_mod: Any = None) -> VSphereMonitorError:
    """Map an exception to a sanitised :class:`VSphereMonitorError` without echoing ``str(exc)``."""
    if isinstance(exc, VSphereMonitorError):
        return exc

    chain: list[BaseException] = []
    curr: BaseException | None = exc
    seen: set[int] = set()
    while curr is not None and id(curr) not in seen and len(chain) < 8:
        seen.add(id(curr))
        chain.append(curr)
        curr = curr.__cause__ if curr.__cause__ is not None else curr.__context__

    for item in chain:
        if isinstance(item, VSphereMonitorError):
            return item
        if isinstance(item, CredentialResolutionError):
            return VSphereMonitorError(
                "vCenter credentials could not be resolved",
                code=item.code,
                details=dict(item.details),
            )
        if isinstance(item, CyberRangeError) and item.code in {
            "credential_unresolved",
            "secret_unresolved",
        }:
            return VSphereMonitorError(
                "vCenter credentials could not be resolved",
                code=item.code,
                details=dict(item.details),
            )

    # Order matters: ssl.SSLError and TimeoutError both subclass OSError in Python 3.12.
    for item in chain:
        if isinstance(item, ssl.SSLError):
            return VSphereMonitorError(
                "TLS certificate verification failed while connecting to vCenter",
                code=MONITOR_TLS_FAILED,
            )
    for item in chain:
        if isinstance(item, TimeoutError):
            return VSphereMonitorError(
                "vCenter monitoring request timed out",
                code=MONITOR_TIMEOUT,
            )
    for item in chain:
        if _is_auth_fault(item, vim_mod):
            return VSphereMonitorError(
                "vCenter authentication failed",
                code=MONITOR_AUTH_FAILED,
            )
    for item in chain:
        if isinstance(item, ModuleNotFoundError):
            return VSphereMonitorError(
                "the optional pyVmomi package is not installed",
                code=MONITOR_PYVMOMI_UNAVAILABLE,
            )
    for item in chain:
        if isinstance(item, (ConnectionError, OSError)):
            return VSphereMonitorError(
                "vCenter endpoint is unreachable",
                code=MONITOR_UNREACHABLE,
            )
    return VSphereMonitorError(
        "vCenter monitoring read failed",
        code=MONITOR_READ_FAILED,
        details={"fault": type(exc).__name__},
    )


def _moid_of(obj: Any) -> str:
    moid = getattr(obj, "_moId", None)
    if isinstance(moid, str) and moid:
        return moid
    return f"obj-{id(obj)}"


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return max(0, int(value))
    return default


_HOST_CONN_MAP: dict[str, HostConnectionState] = {
    "connected": HostConnectionState.CONNECTED,
    "disconnected": HostConnectionState.DISCONNECTED,
    "notResponding": HostConnectionState.NOT_RESPONDING,
}

_HOST_POWER_MAP: dict[str, HostPowerState] = {
    "poweredOn": HostPowerState.POWERED_ON,
    "poweredOff": HostPowerState.POWERED_OFF,
    "standBy": HostPowerState.STAND_BY,
    "unknown": HostPowerState.UNKNOWN,
}

_VM_POWER_MAP: dict[str, VmPowerState] = {
    "poweredOn": VmPowerState.POWERED_ON,
    "poweredOff": VmPowerState.POWERED_OFF,
    "suspended": VmPowerState.SUSPENDED,
}


def _map_tools_status(tools_running_status: Any, tools_status: Any) -> VmToolsStatus:
    running_str = str(tools_running_status) if isinstance(tools_running_status, str) else ""
    status_str = str(tools_status) if isinstance(tools_status, str) else ""

    if running_str in {"guestToolsRunning", "guestToolsExecutingScripts"}:
        return VmToolsStatus.RUNNING
    if status_str == "toolsNotInstalled":
        return VmToolsStatus.NOT_INSTALLED
    if running_str == "guestToolsNotRunning":
        return VmToolsStatus.NOT_RUNNING
    if status_str in {"toolsOk", "toolsOld"}:
        return VmToolsStatus.RUNNING
    if status_str == "toolsNotRunning":
        return VmToolsStatus.NOT_RUNNING
    return VmToolsStatus.UNKNOWN


def _map_event_level(event: Any) -> EventLevel:
    raw = getattr(event, "severity", None) or getattr(event, "category", None)
    if isinstance(raw, str):
        lowered = raw.lower()
        if lowered == "error":
            return EventLevel.ERROR
        if lowered == "warning":
            return EventLevel.WARNING
        if lowered in {"info", "information", "user"}:
            return EventLevel.INFO
    cls_name = type(event).__name__.lower()
    if "error" in cls_name or "failed" in cls_name or "bad" in cls_name:
        return EventLevel.ERROR
    if "warn" in cls_name:
        return EventLevel.WARNING
    return EventLevel.INFO


def _extract_event_entity(event: Any) -> tuple[str, str]:
    for attr, kind in (
        ("vm", "vm"),
        ("host", "host"),
        ("ds", "datastore"),
        ("computeResource", "cluster"),
        ("datacenter", "datacenter"),
    ):
        arg = getattr(event, attr, None)
        name = getattr(arg, "name", None)
        if isinstance(name, str) and name.strip():
            return kind, screen_monitor_text(name, max_length=MAX_ENTITY_NAME_LENGTH)
    return "", ""


@dataclass
class _CollectedInventory:
    """Raw PropertyCollector property bags keyed by ``_moId``."""

    objects: dict[str, Any]
    props: dict[str, dict[str, Any]]
    partial: bool


# -- real read-only pyVmomi reader ----------------------------------------------------


class PyVmomiMonitorReader:
    """Read-only :class:`VSphereMonitorReader` backed by ``pyVmomi`` ``PropertyCollector``.

    * Lazily imports ``pyVmomi`` / ``pyVim`` only inside ``providers/esxi`` on connect/read.
    * Uses ``RetrievePropertiesEx`` / ``ContinueRetrievePropertiesEx`` in bounded pages of
      ``page_size`` objects within ``timeout_seconds`` (driven by the injected ``Clock``).
    * Flags the returned snapshot ``partial=True`` whenever cut short by timeout; partial data
      is never presented as complete.
    * Shares an existing :class:`PyVmomiClient` session when ``client`` is supplied.
    * Resolves credentials transiently inside :meth:`connect` and never stores them on
      ``self``, logs them, or echoes exception messages.
    * Exposes zero mutating methods.
    """

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        credentials: Callable[[], VSphereCredentials] | None = None,
        credential_ref: SecretRef | None = None,
        username: str | None = None,
        password_resolver: Callable[[SecretRef], str] | None = None,
        env: Mapping[str, str] | None = None,
        verify_tls: bool = True,
        ca_pem: Callable[[], str] | None = None,
        client: PyVmomiClient | None = None,
        service_instance: Any | None = None,
        clock: Clock | None = None,
        page_size: int = DEFAULT_MONITOR_PAGE_SIZE,
        default_timeout_seconds: float = DEFAULT_MONITOR_TIMEOUT_SECONDS,
        max_alarms: int = DEFAULT_MAX_MONITOR_ALARMS,
        max_events: int = DEFAULT_MAX_MONITOR_EVENTS,
    ) -> None:
        if endpoint is None and client is not None:
            endpoint = str(client.config.vcenter.endpoint)
        if endpoint is None:
            raise DomainValidationError(
                "endpoint or client is required for PyVmomiMonitorReader",
                code="missing_endpoint",
            )
        self._endpoint = validate_monitor_endpoint(endpoint)
        self._credentials_fn = credentials
        self._credential_ref = credential_ref
        self._username = username
        self._password_resolver = password_resolver
        self._env_fn: Callable[[], Mapping[str, str]] = (
            (lambda: os.environ) if env is None else (lambda _e=env: _e)
        )
        self._verify_tls = verify_tls
        self._ca_pem_fn = ca_pem
        self._shared_client = client
        self._injected_si = service_instance
        self._clock = clock if clock is not None else SystemClock()
        self._page_size = _clamp_bound(page_size, name="page_size", maximum=MAX_MONITOR_PAGE_SIZE)
        self._default_timeout = _clamp_timeout(
            default_timeout_seconds, DEFAULT_MONITOR_TIMEOUT_SECONDS
        )
        self._max_alarms = _clamp_bound(max_alarms, name="max_alarms")
        self._max_events = _clamp_bound(max_events, name="max_events")

        self._si: Any = None
        self._content: Any = None
        self._about: AboutInfo | None = None
        self._product_name: str = ""
        self._owns_session = False

    def __repr__(self) -> str:
        return f"PyVmomiMonitorReader(endpoint={self._endpoint!r}, verify_tls={self._verify_tls})"

    @classmethod
    def from_client(
        cls,
        client: PyVmomiClient,
        *,
        clock: Clock | None = None,
        page_size: int = DEFAULT_MONITOR_PAGE_SIZE,
        default_timeout_seconds: float = DEFAULT_MONITOR_TIMEOUT_SECONDS,
        max_alarms: int = DEFAULT_MAX_MONITOR_ALARMS,
        max_events: int = DEFAULT_MAX_MONITOR_EVENTS,
    ) -> PyVmomiMonitorReader:
        """Create a read-only monitor reader sharing ``client``'s vCenter session."""
        return cls(
            endpoint=str(client.config.vcenter.endpoint),
            client=client,
            verify_tls=client.config.vcenter.verify_tls,
            clock=clock,
            page_size=page_size,
            default_timeout_seconds=default_timeout_seconds,
            max_alarms=max_alarms,
            max_events=max_events,
        )

    def _resolve_credentials(self) -> VSphereCredentials:
        if self._credentials_fn is not None:
            return self._credentials_fn()
        if self._credential_ref is not None:
            if self._password_resolver is not None:
                if not self._username:
                    raise VSphereMonitorError(
                        "vCenter username is required when using a secret store resolver",
                        code="credential_unresolved",
                        details={"reference": str(self._credential_ref)},
                    )
                pwd = self._password_resolver(self._credential_ref)
                return VSphereCredentials(username=self._username, password=pwd)
            environ = self._env_fn()
            if self._username:
                _user_var, pass_var = env_var_names(self._credential_ref)
                pwd = environ.get(pass_var, "")
                if not pwd:
                    raise CredentialResolutionError(
                        "vCenter password is not available in the environment",
                        code="credential_unresolved",
                        details={
                            "reference": str(self._credential_ref),
                            "expected_env": [pass_var],
                        },
                    )
                return VSphereCredentials(username=self._username, password=pwd)
            return resolve_vcenter_credentials(self._credential_ref, environ)
        raise VSphereMonitorError(
            "no vCenter credentials or shared session configured",
            code="credential_unresolved",
        )

    def connect(self) -> AboutInfo:
        """Connect (or reuse a shared session) and verify ``apiType == 'VirtualCenter'``."""
        if self._content is not None and self._about is not None:
            return self._about

        if self._injected_si is not None:
            return self._bind_session(self._injected_si, owns_session=False)

        if self._shared_client is not None:
            si = self._shared_client.service_instance
            content = self._shared_client.service_content
            if si is None and content is None:
                try:
                    self._shared_client.connect()
                except Exception as exc:
                    raise _classify_vsphere_exception(exc) from None
                si = self._shared_client.service_instance
                content = self._shared_client.service_content
            if si is not None:
                return self._bind_session(si, owns_session=False)
            if content is not None:
                return self._bind_content(content, si=None, owns_session=False)

        vim_mod: Any = None
        try:
            vim_mod, _ = _load_pyvmomi()
            creds = self._resolve_credentials()
            ca_data = self._ca_pem_fn() if (self._verify_tls and self._ca_pem_fn) else None
            host, port = split_monitor_endpoint(self._endpoint)
            si = _smart_connect(
                host=host,
                port=port,
                user=creds.username,
                password=creds.password,
                verify_tls=self._verify_tls,
                ca_pem=ca_data,
                timeout_seconds=self._default_timeout,
            )
            del creds  # never retain credentials beyond SmartConnect
        except Exception as exc:
            raise _classify_vsphere_exception(exc, vim_mod=vim_mod) from None

        return self._bind_session(si, owns_session=True)

    def connect_with(self, service_instance: Any) -> AboutInfo:
        """Bind to an already-connected ``ServiceInstance`` without resolving credentials."""
        return self._bind_session(service_instance, owns_session=False)

    def _bind_session(self, si: Any, *, owns_session: bool) -> AboutInfo:
        vim_mod: Any = None
        try:
            vim_mod, _ = _load_pyvmomi()
            retrieve = getattr(si, "RetrieveContent", None)
            content = retrieve() if callable(retrieve) else si.content
        except Exception as exc:
            if owns_session:
                _smart_disconnect(si)
            raise _classify_vsphere_exception(exc, vim_mod=vim_mod) from None
        return self._bind_content(content, si=si, owns_session=owns_session)

    def _bind_content(self, content: Any, *, si: Any, owns_session: bool) -> AboutInfo:
        try:
            raw_about = content.about
            api_type = str(getattr(raw_about, "apiType", "") or "")
            version = str(getattr(raw_about, "version", "") or "unknown")
            uuid = str(getattr(raw_about, "instanceUuid", "") or "")
            full_name = str(
                getattr(raw_about, "fullName", None) or getattr(raw_about, "name", "") or ""
            )
        except Exception as exc:
            if owns_session and si is not None:
                _smart_disconnect(si)
            raise _classify_vsphere_exception(exc) from None

        if api_type != "VirtualCenter":
            if owns_session and si is not None:
                _smart_disconnect(si)
            raise VSphereMonitorError(
                "endpoint is not a vCenter Server; standalone ESXi hosts are out of scope",
                code=MONITOR_NOT_VCENTER,
                details={"api_type": screen_monitor_text(api_type, max_length=64)},
            )

        about = AboutInfo(api_type=api_type, version=version, instance_uuid=uuid)
        self._si = si
        self._content = content
        self._about = about
        self._product_name = screen_monitor_text(full_name)
        self._owns_session = owns_session
        return about

    def disconnect(self) -> None:
        """Close the vCenter session if owned by this reader (shared sessions stay open)."""
        si = self._si
        owned = self._owns_session
        self._si = None
        self._content = None
        self._about = None
        self._owns_session = False
        if owned and si is not None:
            _smart_disconnect(si)

    def _require_connected(self) -> tuple[Any, AboutInfo]:
        if self._content is None or self._about is None:
            raise VSphereMonitorError(
                "monitor reader is not connected to vCenter",
                code=MONITOR_NOT_CONNECTED,
            )
        return self._content, self._about

    # -- snapshot collection ----------------------------------------------------------

    def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
        budget = _clamp_timeout(timeout_seconds, self._default_timeout)
        content, about = self._require_connected()
        vim, vmodl = _load_pyvmomi()
        started_at = self._clock.now()

        def timed_out() -> bool:
            return (self._clock.now() - started_at).total_seconds() >= budget

        collected = self._collect_inventory_pages(
            content=content,
            vim=vim,
            vmodl=vmodl,
            timed_out=timed_out,
        )
        partial = collected.partial

        custom_field_keys = self._read_custom_field_keys(content)
        root_moid = _moid_of(content.rootFolder)

        alarms, alarms_partial = self._extract_alarms(
            content=content,
            vim=vim,
            vmodl=vmodl,
            collected=collected,
            timed_out=timed_out,
        )
        if alarms_partial:
            partial = True

        events: list[MonitorEvent] = []
        if timed_out():
            if getattr(content, "eventManager", None) is not None:
                partial = True
        else:
            events, events_partial = self._query_recent_events(
                content=content,
                vim=vim,
                timed_out=timed_out,
            )
            if events_partial:
                partial = True

        polled_at = self._clock.now()
        return self._assemble_snapshot(
            about=about,
            polled_at=polled_at,
            partial=partial,
            root_moid=root_moid,
            custom_field_keys=custom_field_keys,
            collected=collected,
            alarms=alarms,
            events=events,
            vim=vim,
        )

    def _build_inventory_filter_spec(self, content: Any, vim: Any, vmodl: Any) -> Any:
        pc = vmodl.query.PropertyCollector

        pool_to_vm = pc.TraversalSpec(
            name="pool_to_vm",
            type=vim.ResourcePool,
            path="vm",
            skip=False,
        )
        pool_to_pool = pc.TraversalSpec(
            name="pool_to_pool",
            type=vim.ResourcePool,
            path="resourcePool",
            skip=False,
            selectSet=[
                pc.SelectionSpec(name="pool_to_pool"),
                pc.SelectionSpec(name="pool_to_vm"),
            ],
        )
        cr_to_host = pc.TraversalSpec(
            name="cr_to_host",
            type=vim.ComputeResource,
            path="host",
            skip=False,
        )
        cr_to_pool = pc.TraversalSpec(
            name="cr_to_pool",
            type=vim.ComputeResource,
            path="resourcePool",
            skip=False,
            selectSet=[pool_to_pool, pool_to_vm],
        )
        dc_to_vm_folder = pc.TraversalSpec(
            name="dc_to_vm_folder",
            type=vim.Datacenter,
            path="vmFolder",
            skip=False,
            selectSet=[pc.SelectionSpec(name="folder_to_child")],
        )
        dc_to_host_folder = pc.TraversalSpec(
            name="dc_to_host_folder",
            type=vim.Datacenter,
            path="hostFolder",
            skip=False,
            selectSet=[pc.SelectionSpec(name="folder_to_child")],
        )
        dc_to_ds_folder = pc.TraversalSpec(
            name="dc_to_ds_folder",
            type=vim.Datacenter,
            path="datastoreFolder",
            skip=False,
            selectSet=[pc.SelectionSpec(name="folder_to_child")],
        )
        folder_to_child = pc.TraversalSpec(
            name="folder_to_child",
            type=vim.Folder,
            path="childEntity",
            skip=False,
            selectSet=[
                pc.SelectionSpec(name="folder_to_child"),
                dc_to_vm_folder,
                dc_to_host_folder,
                dc_to_ds_folder,
                cr_to_host,
                cr_to_pool,
            ],
        )

        obj_spec = pc.ObjectSpec(
            obj=content.rootFolder,
            skip=False,
            selectSet=[folder_to_child],
        )
        prop_specs = [
            pc.PropertySpec(
                type=vim.Folder,
                all=False,
                pathSet=["name", "parent", "triggeredAlarmState"],
            ),
            pc.PropertySpec(
                type=vim.Datacenter,
                all=False,
                pathSet=["name", "parent", "triggeredAlarmState"],
            ),
            pc.PropertySpec(
                type=vim.ComputeResource,
                all=False,
                pathSet=[
                    "name",
                    "parent",
                    "summary",
                    "host",
                    "resourcePool",
                    "triggeredAlarmState",
                ],
            ),
            pc.PropertySpec(
                type=vim.ResourcePool,
                all=False,
                pathSet=["name", "parent", "owner"],
            ),
            pc.PropertySpec(
                type=vim.HostSystem,
                all=False,
                pathSet=["name", "parent", "summary", "triggeredAlarmState"],
            ),
            pc.PropertySpec(
                type=vim.Datastore,
                all=False,
                pathSet=["name", "parent", "summary", "host", "triggeredAlarmState"],
            ),
            pc.PropertySpec(
                type=vim.VirtualMachine,
                all=False,
                pathSet=[
                    "name",
                    "parent",
                    "resourcePool",
                    "runtime",
                    "summary",
                    "guest",
                    "customValue",
                    "config.template",
                    "config.annotation",
                    "config.hardware.numCPU",
                    "config.hardware.memoryMB",
                    "config.guestFullName",
                    "triggeredAlarmState",
                ],
            ),
        ]
        return pc.FilterSpec(objectSet=[obj_spec], propSet=prop_specs)

    def _collect_inventory_pages(
        self,
        *,
        content: Any,
        vim: Any,
        vmodl: Any,
        timed_out: Callable[[], bool],
    ) -> _CollectedInventory:
        collector = content.propertyCollector
        pc = vmodl.query.PropertyCollector
        filter_spec = self._build_inventory_filter_spec(content, vim, vmodl)
        options = pc.RetrieveOptions(maxObjects=self._page_size)

        objects: dict[str, Any] = {}
        props: dict[str, dict[str, Any]] = {}
        partial = False

        try:
            result = collector.RetrievePropertiesEx(specSet=[filter_spec], options=options)
        except Exception as exc:
            raise _classify_vsphere_exception(exc, vim_mod=vim) from None

        if result is None:
            return _CollectedInventory(objects=objects, props=props, partial=False)

        self._ingest_object_contents(getattr(result, "objects", None), objects, props)
        token = getattr(result, "token", None)

        while token:
            if timed_out():
                partial = True
                self._cancel_token(collector, token)
                break
            try:
                result = collector.ContinueRetrievePropertiesEx(token=token)
            except TimeoutError:
                partial = True
                self._cancel_token(collector, token)
                break
            except Exception as exc:
                self._cancel_token(collector, token)
                raise _classify_vsphere_exception(exc, vim_mod=vim) from None

            if result is None:
                break
            self._ingest_object_contents(getattr(result, "objects", None), objects, props)
            token = getattr(result, "token", None)

        return _CollectedInventory(objects=objects, props=props, partial=partial)

    @staticmethod
    def _ingest_object_contents(
        items: Any,
        objects: dict[str, Any],
        props: dict[str, dict[str, Any]],
    ) -> None:
        for oc in items or ():
            obj = getattr(oc, "obj", None)
            if obj is None:
                continue
            moid = _moid_of(obj)
            objects[moid] = obj
            bag = props.setdefault(moid, {})
            for prop in getattr(oc, "propSet", None) or ():
                name = getattr(prop, "name", None)
                if isinstance(name, str) and name:
                    bag[name] = getattr(prop, "val", None)

    @staticmethod
    def _cancel_token(collector: Any, token: Any) -> None:
        cancel = getattr(collector, "CancelRetrievePropertiesEx", None)
        if callable(cancel):
            with contextlib.suppress(Exception):
                cancel(token=token)

    @staticmethod
    def _read_custom_field_keys(content: Any) -> dict[str, int]:
        cfm = getattr(content, "customFieldsManager", None)
        if cfm is None:
            return {}
        fields = getattr(cfm, "field", None) or ()
        out: dict[str, int] = {}
        for f_def in fields:
            name = getattr(f_def, "name", None)
            key = getattr(f_def, "key", None)
            if isinstance(name, str) and isinstance(key, int) and not isinstance(key, bool):
                out[name] = key
        return out

    def _extract_alarms(
        self,
        *,
        content: Any,
        vim: Any,
        vmodl: Any,
        collected: _CollectedInventory,
        timed_out: Callable[[], bool],
    ) -> tuple[list[MonitorAlarm], bool]:
        raw_states: dict[str, tuple[Any, str, str]] = {}
        alarm_objects: dict[str, Any] = {}

        for moid, obj in collected.objects.items():
            bag = collected.props.get(moid, {})
            states = bag.get("triggeredAlarmState") or ()
            for state in states:
                status = str(getattr(state, "overallStatus", "") or "")
                if status not in {"red", "yellow"}:
                    continue
                state_key = str(getattr(state, "key", "") or "")
                entity_ref = getattr(state, "entity", None) or obj
                entity_moid = _moid_of(entity_ref)
                entity_obj = collected.objects.get(entity_moid, entity_ref)
                entity_kind = self._entity_kind(entity_obj, vim)
                entity_name = str(collected.props.get(entity_moid, {}).get("name") or entity_moid)
                dedup_key = state_key or f"{entity_moid}:{_moid_of(getattr(state, 'alarm', None))}"
                if dedup_key not in raw_states:
                    raw_states[dedup_key] = (state, entity_kind, entity_name)
                alarm_ref = getattr(state, "alarm", None)
                if alarm_ref is not None:
                    alarm_objects[_moid_of(alarm_ref)] = alarm_ref

        if not raw_states:
            return [], False

        alarm_names, partial = self._resolve_alarm_names(
            content=content,
            vim=vim,
            vmodl=vmodl,
            alarm_objects=alarm_objects,
            timed_out=timed_out,
        )

        alarms: list[MonitorAlarm] = []
        for dedup_key, (state, entity_kind, entity_name) in raw_states.items():
            status = str(getattr(state, "overallStatus", ""))
            severity = AlarmSeverity.ERROR if status == "red" else AlarmSeverity.WARNING
            triggered_at = _normalize_vcenter_datetime(getattr(state, "time", None))
            if triggered_at is None:
                triggered_at = self._clock.now()
            alarm_ref = getattr(state, "alarm", None)
            alarm_moid = _moid_of(alarm_ref) if alarm_ref is not None else "alarm"
            alarm_name = alarm_names.get(alarm_moid) or alarm_moid
            alarms.append(
                MonitorAlarm(
                    alarm_key=screen_monitor_text(dedup_key, max_length=MAX_ENTITY_NAME_LENGTH),
                    entity_kind=entity_kind,
                    entity_name=(
                        screen_monitor_text(entity_name, max_length=MAX_ENTITY_NAME_LENGTH)
                        or "unknown"
                    ),
                    name=screen_monitor_text(alarm_name, max_length=MAX_MONITOR_TEXT_LENGTH)
                    or alarm_moid,
                    severity=severity,
                    triggered_at=triggered_at,
                )
            )

        alarms.sort(
            key=lambda a: (
                -a.triggered_at.timestamp(),
                a.severity.value,
                a.entity_kind,
                a.entity_name,
                a.name,
                a.alarm_key,
            )
        )
        return alarms[: self._max_alarms], partial

    def _resolve_alarm_names(
        self,
        *,
        content: Any,
        vim: Any,
        vmodl: Any,
        alarm_objects: dict[str, Any],
        timed_out: Callable[[], bool],
    ) -> tuple[dict[str, str], bool]:
        if not alarm_objects:
            return {}, False
        if timed_out():
            return {}, True

        alarm_type = getattr(getattr(vim, "alarm", None), "Alarm", None)
        if alarm_type is None:
            return {}, False

        pc = vmodl.query.PropertyCollector
        collector = content.propertyCollector
        filter_spec = pc.FilterSpec(
            objectSet=[
                pc.ObjectSpec(obj=alarm_obj, skip=False)
                for _, alarm_obj in sorted(alarm_objects.items())
            ],
            propSet=[pc.PropertySpec(type=alarm_type, all=False, pathSet=["info.name"])],
        )
        options = pc.RetrieveOptions(maxObjects=self._page_size)
        names: dict[str, str] = {}
        partial = False

        try:
            result = collector.RetrievePropertiesEx(specSet=[filter_spec], options=options)
        except TimeoutError:
            return names, True
        except Exception as exc:
            raise _classify_vsphere_exception(exc, vim_mod=vim) from None

        alarm_objs: dict[str, Any] = {}
        alarm_props: dict[str, dict[str, Any]] = {}
        if result is not None:
            self._ingest_object_contents(getattr(result, "objects", None), alarm_objs, alarm_props)
            token = getattr(result, "token", None)
            while token:
                if timed_out():
                    partial = True
                    self._cancel_token(collector, token)
                    break
                try:
                    result = collector.ContinueRetrievePropertiesEx(token=token)
                except TimeoutError:
                    partial = True
                    self._cancel_token(collector, token)
                    break
                except Exception as exc:
                    self._cancel_token(collector, token)
                    raise _classify_vsphere_exception(exc, vim_mod=vim) from None
                if result is None:
                    break
                self._ingest_object_contents(
                    getattr(result, "objects", None), alarm_objs, alarm_props
                )
                token = getattr(result, "token", None)

        for moid, bag in alarm_props.items():
            raw_name = bag.get("info.name")
            if raw_name is None:
                info = bag.get("info")
                raw_name = getattr(info, "name", None)
            if isinstance(raw_name, str) and raw_name.strip():
                names[moid] = raw_name.strip()
        return names, partial

    def _query_recent_events(
        self,
        *,
        content: Any,
        vim: Any,
        timed_out: Callable[[], bool],
    ) -> tuple[list[MonitorEvent], bool]:
        event_manager = getattr(content, "eventManager", None)
        if event_manager is None:
            return [], False
        if timed_out():
            return [], True

        event_ns = getattr(vim, "event", None)
        filter_cls = getattr(event_ns, "EventFilterSpec", None)
        if filter_cls is None:
            return [], False

        try:
            filter_spec = filter_cls(maxCount=self._max_events)
        except TypeError:
            filter_spec = filter_cls()

        try:
            raw_events = event_manager.QueryEvents(filter=filter_spec) or ()
        except TimeoutError:
            return [], True
        except Exception as exc:
            raise _classify_vsphere_exception(exc, vim_mod=vim) from None

        events: list[MonitorEvent] = []
        for raw in raw_events:
            occurred_at = _normalize_vcenter_datetime(getattr(raw, "createdTime", None))
            if occurred_at is None:
                occurred_at = self._clock.now()
            level = _map_event_level(raw)
            entity_kind, entity_name = _extract_event_entity(raw)
            key = getattr(raw, "key", None)
            event_id = str(key) if key is not None and not isinstance(key, bool) else ""
            raw_msg = getattr(raw, "fullFormattedMessage", None)
            msg = screen_monitor_text(
                str(raw_msg) if raw_msg is not None else type(raw).__name__,
                max_length=MAX_MONITOR_TEXT_LENGTH,
            )
            events.append(
                MonitorEvent(
                    event_id=screen_monitor_text(event_id, max_length=64),
                    occurred_at=occurred_at,
                    level=level,
                    entity_kind=entity_kind,
                    entity_name=entity_name,
                    message=msg,
                )
            )

        events.sort(
            key=lambda e: (
                -e.occurred_at.timestamp(),
                e.level.value,
                e.entity_kind,
                e.entity_name,
                e.event_id,
                e.message,
            )
        )
        return events[: self._max_events], False

    @staticmethod
    def _entity_kind(obj: Any, vim: Any) -> str:
        checks = (
            (getattr(vim, "VirtualMachine", None), "vm"),
            (getattr(vim, "HostSystem", None), "host"),
            (getattr(vim, "Datastore", None), "datastore"),
            (getattr(vim, "ClusterComputeResource", None), "cluster"),
            (getattr(vim, "ComputeResource", None), "compute_resource"),
            (getattr(vim, "ResourcePool", None), "resource_pool"),
            (getattr(vim, "Datacenter", None), "datacenter"),
            (getattr(vim, "Folder", None), "folder"),
        )
        for vim_cls, label in checks:
            if isinstance(vim_cls, type) and isinstance(obj, vim_cls):
                return label
        return "platform"

    def _assemble_snapshot(
        self,
        *,
        about: AboutInfo,
        polled_at: datetime,
        partial: bool,
        root_moid: str,
        custom_field_keys: dict[str, int],
        collected: _CollectedInventory,
        alarms: list[MonitorAlarm],
        events: list[MonitorEvent],
        vim: Any,
    ) -> VSphereMonitorSnapshot:
        objects = collected.objects
        props = collected.props

        def parent_moid_of(moid: str) -> str | None:
            parent_ref = props.get(moid, {}).get("parent")
            if parent_ref is None:
                return None
            p_moid = _moid_of(parent_ref)
            return None if p_moid == root_moid else p_moid

        def datacenter_of(start_moid: str | None) -> str:
            curr = start_moid
            seen: set[str] = set()
            while curr is not None and curr not in seen and len(seen) < _MAX_PARENT_DEPTH:
                seen.add(curr)
                obj = objects.get(curr)
                if obj is not None and isinstance(obj, vim.Datacenter):
                    return screen_monitor_text(
                        str(props.get(curr, {}).get("name") or curr),
                        max_length=MAX_ENTITY_NAME_LENGTH,
                    )
                curr = parent_moid_of(curr)
            return ""

        def folder_path_of(start_moid: str | None) -> str:
            segments: list[str] = []
            curr = start_moid
            seen: set[str] = set()
            while curr is not None and curr not in seen and len(seen) < _MAX_PARENT_DEPTH:
                seen.add(curr)
                name = props.get(curr, {}).get("name")
                if not isinstance(name, str) or not name:
                    break
                segments.append(screen_monitor_text(name, max_length=MAX_ENTITY_NAME_LENGTH))
                curr = parent_moid_of(curr)
            if not segments:
                return "/"
            segments.reverse()
            joined = "/" + "/".join(seg.strip("/") for seg in segments if seg)
            return joined[:MAX_FOLDER_PATH_LENGTH]

        datacenters: set[str] = set()
        cluster_moids: list[str] = []
        host_moids: list[str] = []
        datastore_moids: list[str] = []
        vm_moids: list[str] = []
        resource_pool_count = 0

        for moid, obj in objects.items():
            if isinstance(obj, vim.Datacenter):
                dc_name = screen_monitor_text(
                    str(props.get(moid, {}).get("name") or moid),
                    max_length=MAX_ENTITY_NAME_LENGTH,
                )
                if dc_name:
                    datacenters.add(dc_name)
            elif isinstance(obj, vim.ClusterComputeResource):
                cluster_moids.append(moid)
            elif isinstance(obj, vim.HostSystem):
                host_moids.append(moid)
            elif isinstance(obj, vim.Datastore):
                datastore_moids.append(moid)
            elif isinstance(obj, vim.VirtualMachine):
                vm_moids.append(moid)
            elif isinstance(obj, vim.ResourcePool):
                rp_bag = props.get(moid, {})
                rp_name = str(rp_bag.get("name") or "")
                p_ref = rp_bag.get("parent")
                p_obj = objects.get(_moid_of(p_ref)) if p_ref is not None else p_ref
                is_implicit_root = (
                    rp_name == "Resources"
                    and p_obj is not None
                    and isinstance(p_obj, vim.ComputeResource)
                )
                if not is_implicit_root:
                    resource_pool_count += 1

        # Map cluster moid -> (cluster_name, datacenter)
        cluster_info_by_moid: dict[str, tuple[str, str]] = {}
        for c_moid in cluster_moids:
            c_name = screen_monitor_text(
                str(props.get(c_moid, {}).get("name") or c_moid),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            c_dc = datacenter_of(c_moid) or "default"
            cluster_info_by_moid[c_moid] = (c_name, c_dc)

        # Map host moid -> (host_name, cluster_name | None, datacenter)
        host_meta_by_moid: dict[str, tuple[str, str | None, str]] = {}
        for h_moid in host_moids:
            h_bag = props.get(h_moid, {})
            h_name = screen_monitor_text(
                str(h_bag.get("name") or h_moid),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            p_moid = parent_moid_of(h_moid)
            c_pair = cluster_info_by_moid.get(p_moid or "")
            c_name = c_pair[0] if c_pair is not None else None
            h_dc = c_pair[1] if c_pair is not None else datacenter_of(h_moid)
            host_meta_by_moid[h_moid] = (h_name, c_name, h_dc)

        # Map resource pool moid -> (pool_name, cluster_name | None, datacenter)
        pool_meta_by_moid: dict[str, tuple[str, str | None, str]] = {}
        for moid, obj in objects.items():
            if not isinstance(obj, vim.ResourcePool):
                continue
            rp_bag = props.get(moid, {})
            rp_name = screen_monitor_text(
                str(rp_bag.get("name") or moid),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            owner_ref = rp_bag.get("owner")
            owner_moid = _moid_of(owner_ref) if owner_ref is not None else parent_moid_of(moid)
            c_pair = cluster_info_by_moid.get(owner_moid or "")
            c_name = c_pair[0] if c_pair is not None else None
            rp_dc = c_pair[1] if c_pair is not None else datacenter_of(moid)
            pool_meta_by_moid[moid] = (rp_name, c_name, rp_dc)

        # Build VMs first (excluding templates) so host running/total VM counts exclude templates.
        reservation_field_key = custom_field_keys.get(FIELD_RESERVATION)
        built_vms: list[MonitorVm] = []
        host_vm_totals: dict[str, int] = {}
        host_vm_running: dict[str, int] = {}

        for v_moid in vm_moids:
            v_bag = props.get(v_moid, {})
            summary = v_bag.get("summary")
            sum_config = getattr(summary, "config", None)
            is_template = bool(
                v_bag.get("config.template") or getattr(sum_config, "template", False)
            )
            if is_template:
                continue

            v_name = screen_monitor_text(
                str(v_bag.get("name") or getattr(sum_config, "name", None) or v_moid),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            runtime = v_bag.get("runtime")
            raw_power = str(getattr(runtime, "powerState", "poweredOff") or "poweredOff")
            power_state = _VM_POWER_MAP.get(raw_power, VmPowerState.POWERED_OFF)

            parent_ref = v_bag.get("parent")
            parent_moid = _moid_of(parent_ref) if parent_ref is not None else None
            if parent_moid == root_moid:
                parent_moid = None
            folder_path = folder_path_of(parent_moid)

            host_ref = getattr(runtime, "host", None)
            host_moid = _moid_of(host_ref) if host_ref is not None else None
            host_meta = host_meta_by_moid.get(host_moid or "")
            host_name = host_meta[0] if host_meta is not None else None
            cluster_name = host_meta[1] if host_meta is not None else None

            rp_ref = v_bag.get("resourcePool")
            rp_moid = _moid_of(rp_ref) if rp_ref is not None else None
            rp_meta = pool_meta_by_moid.get(rp_moid or "")
            rp_name = rp_meta[0] if rp_meta is not None else None
            if cluster_name is None and rp_meta is not None:
                cluster_name = rp_meta[1]

            v_dc = (
                datacenter_of(parent_moid)
                or (host_meta[2] if host_meta is not None else "")
                or (rp_meta[2] if rp_meta is not None else "")
            )

            vcpu = _safe_int(
                v_bag.get("config.hardware.numCPU")
                if v_bag.get("config.hardware.numCPU") is not None
                else getattr(sum_config, "numCpu", 0)
            )
            memory_mb = _safe_int(
                v_bag.get("config.hardware.memoryMB")
                if v_bag.get("config.hardware.memoryMB") is not None
                else getattr(sum_config, "memorySizeMB", 0)
            )

            sum_storage = getattr(summary, "storage", None)
            committed = _safe_int(getattr(sum_storage, "committed", 0))
            uncommitted = _safe_int(getattr(sum_storage, "uncommitted", 0))
            storage_used_bytes = committed
            storage_provisioned_bytes = committed + uncommitted

            powered_on_since: datetime | None = None
            running_seconds: int | None = None
            if power_state is VmPowerState.POWERED_ON:
                boot_time = _normalize_vcenter_datetime(getattr(runtime, "bootTime", None))
                if boot_time is None:
                    quick_stats = getattr(summary, "quickStats", None)
                    uptime_s = getattr(quick_stats, "uptimeSeconds", None)
                    if (
                        isinstance(uptime_s, int)
                        and not isinstance(uptime_s, bool)
                        and uptime_s >= 0
                    ):
                        boot_time = polled_at - timedelta(seconds=uptime_s)
                if boot_time is not None:
                    powered_on_since = boot_time
                    running_seconds = max(0, int((polled_at - boot_time).total_seconds()))

            guest = v_bag.get("guest")
            sum_guest = getattr(summary, "guest", None)
            raw_family = (
                getattr(guest, "guestFamily", None)
                or getattr(sum_guest, "guestFamily", None)
                or v_bag.get("config.guestFullName")
                or getattr(sum_config, "guestFullName", None)
            )
            guest_os_family = (
                screen_monitor_text(str(raw_family), max_length=MAX_ENTITY_NAME_LENGTH) or None
                if raw_family
                else None
            )

            tools_running = getattr(guest, "toolsRunningStatus", None) or getattr(
                sum_guest, "toolsRunningStatus", None
            )
            tools_stat = getattr(guest, "toolsStatus", None) or getattr(
                sum_guest, "toolsStatus", None
            )
            tools_status = _map_tools_status(tools_running, tools_stat)

            custom_val: str | None = None
            if reservation_field_key is not None:
                custom_entries = (
                    v_bag.get("customValue") or getattr(summary, "customValue", None) or ()
                )
                for entry in custom_entries:
                    if getattr(entry, "key", None) == reservation_field_key:
                        val = getattr(entry, "value", None)
                        if isinstance(val, str):
                            custom_val = val
                        break
            annotation_val = v_bag.get("config.annotation")
            if annotation_val is None:
                annotation_val = getattr(sum_config, "annotation", None)
            reservation_id = _extract_reservation_id(
                custom_val,
                annotation_val if isinstance(annotation_val, str) else None,
            )

            if host_moid is not None:
                host_vm_totals[host_moid] = host_vm_totals.get(host_moid, 0) + 1
                if power_state is VmPowerState.POWERED_ON:
                    host_vm_running[host_moid] = host_vm_running.get(host_moid, 0) + 1

            built_vms.append(
                MonitorVm(
                    moid=screen_monitor_text(v_moid, max_length=128) or "vm",
                    name=v_name,
                    power_state=power_state,
                    folder_path=folder_path,
                    datacenter=v_dc,
                    cluster=cluster_name,
                    host=host_name,
                    resource_pool=rp_name,
                    vcpu=vcpu,
                    memory_mb=memory_mb,
                    storage_provisioned_bytes=storage_provisioned_bytes,
                    storage_used_bytes=storage_used_bytes,
                    powered_on_since=powered_on_since,
                    running_seconds=running_seconds,
                    guest_os_family=guest_os_family,
                    tools_status=tools_status,
                    reservation_id=reservation_id,  # type: ignore[arg-type]
                )
            )

        # Build ESXi Hosts (resilient to disconnected / missing hardware or quickStats).
        built_hosts: list[MonitorHost] = []
        hosts_by_cluster_moid: dict[str, list[MonitorHost]] = {}

        for h_moid in host_moids:
            h_bag = props.get(h_moid, {})
            h_name, c_name, h_dc = host_meta_by_moid[h_moid]
            summary = h_bag.get("summary")
            runtime = getattr(summary, "runtime", None)
            hardware = getattr(summary, "hardware", None)
            config = getattr(summary, "config", None)
            product = getattr(config, "product", None)
            quick_stats = getattr(summary, "quickStats", None)

            raw_conn = str(getattr(runtime, "connectionState", "connected") or "connected")
            conn_state = _HOST_CONN_MAP.get(raw_conn, HostConnectionState.DISCONNECTED)
            raw_power = str(getattr(runtime, "powerState", "unknown") or "unknown")
            power_state_h = _HOST_POWER_MAP.get(raw_power, HostPowerState.UNKNOWN)
            maint = bool(getattr(runtime, "inMaintenanceMode", False))

            esxi_ver = screen_monitor_text(
                str(getattr(product, "version", "") or ""),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            cpu_model = screen_monitor_text(
                str(getattr(hardware, "cpuModel", "") or ""),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            sockets = _safe_int(getattr(hardware, "numCpuPkgs", 0))
            cores = _safe_int(getattr(hardware, "numCpuCores", 0))
            threads = _safe_int(getattr(hardware, "numCpuThreads", 0))
            cpu_mhz = _safe_int(getattr(hardware, "cpuMhz", 0))
            cpu_cap_mhz = cores * cpu_mhz
            cpu_used_mhz = _safe_int(getattr(quick_stats, "overallCpuUsage", 0))
            cpu_pct = compute_percent(cpu_used_mhz, cpu_cap_mhz)

            mem_bytes = _safe_int(getattr(hardware, "memorySize", 0))
            mem_total_mb = mem_bytes // (1024 * 1024)
            mem_used_mb = _safe_int(getattr(quick_stats, "overallMemoryUsage", 0))
            mem_pct = compute_percent(mem_used_mb, mem_total_mb)

            raw_uptime = getattr(quick_stats, "uptime", None)
            uptime_seconds = (
                max(0, int(raw_uptime))
                if isinstance(raw_uptime, int)
                and not isinstance(raw_uptime, bool)
                and raw_uptime >= 0
                else None
            )

            host_model = MonitorHost(
                name=h_name,
                datacenter=h_dc,
                cluster=c_name,
                connection_state=conn_state,
                power_state=power_state_h,
                maintenance_mode=maint,
                esxi_version=esxi_ver,
                cpu_model=cpu_model,
                cpu_sockets=sockets,
                physical_cores=cores,
                logical_threads=threads,
                cpu_capacity_mhz=cpu_cap_mhz,
                cpu_used_mhz=cpu_used_mhz,
                cpu_usage_percent=cpu_pct,
                memory_total_mb=mem_total_mb,
                memory_used_mb=mem_used_mb,
                memory_usage_percent=mem_pct,
                uptime_seconds=uptime_seconds,
                running_vms=host_vm_running.get(h_moid, 0),
                total_vms=host_vm_totals.get(h_moid, 0),
            )
            built_hosts.append(host_model)
            p_moid = parent_moid_of(h_moid)
            if p_moid and p_moid in cluster_info_by_moid:
                hosts_by_cluster_moid.setdefault(p_moid, []).append(host_model)

        # Build Clusters.
        built_clusters: list[MonitorCluster] = []
        for c_moid in cluster_moids:
            c_bag = props.get(c_moid, {})
            c_name, c_dc = cluster_info_by_moid[c_moid]
            summary = c_bag.get("summary")
            usage = getattr(summary, "usageSummary", None)
            c_hosts = hosts_by_cluster_moid.get(c_moid, [])

            host_count = _safe_int(getattr(summary, "numHosts", None), default=len(c_hosts))
            if host_count == 0 and c_hosts:
                host_count = len(c_hosts)

            cores = _safe_int(getattr(summary, "numCpuCores", 0))
            if cores == 0 and c_hosts:
                cores = sum(h.physical_cores for h in c_hosts)

            cpu_cap_mhz = _safe_int(getattr(summary, "totalCpu", 0))
            if cpu_cap_mhz == 0 and c_hosts:
                cpu_cap_mhz = sum(h.cpu_capacity_mhz for h in c_hosts)

            cpu_used_mhz = sum(h.cpu_used_mhz for h in c_hosts)
            if cpu_used_mhz == 0 and usage is not None:
                cpu_used_mhz = _safe_int(getattr(usage, "cpuDemandMhz", 0))

            total_mem_bytes = _safe_int(getattr(summary, "totalMemory", 0))
            mem_cap_mb = total_mem_bytes // (1024 * 1024)
            if mem_cap_mb == 0 and c_hosts:
                mem_cap_mb = sum(h.memory_total_mb for h in c_hosts)

            mem_used_mb = sum(h.memory_used_mb for h in c_hosts)
            if mem_used_mb == 0 and usage is not None:
                mem_used_mb = _safe_int(getattr(usage, "memDemandMB", 0))

            built_clusters.append(
                MonitorCluster(
                    name=c_name,
                    datacenter=c_dc,
                    host_count=host_count,
                    physical_cores=cores,
                    cpu_capacity_mhz=cpu_cap_mhz,
                    cpu_used_mhz=cpu_used_mhz,
                    cpu_usage_percent=compute_percent(cpu_used_mhz, cpu_cap_mhz),
                    memory_capacity_mb=mem_cap_mb,
                    memory_used_mb=mem_used_mb,
                    memory_usage_percent=compute_percent(mem_used_mb, mem_cap_mb),
                )
            )

        # Build Datastores.
        built_datastores: list[MonitorDatastore] = []
        for d_moid in datastore_moids:
            d_bag = props.get(d_moid, {})
            summary = d_bag.get("summary")
            d_name = screen_monitor_text(
                str(d_bag.get("name") or getattr(summary, "name", None) or d_moid),
                max_length=MAX_ENTITY_NAME_LENGTH,
            )
            d_dc = datacenter_of(d_moid)
            ds_type = (
                screen_monitor_text(
                    str(getattr(summary, "type", "") or "UNKNOWN"),
                    max_length=64,
                )
                or "UNKNOWN"
            )
            cap_bytes = _safe_int(getattr(summary, "capacity", 0))
            free_bytes = min(cap_bytes, _safe_int(getattr(summary, "freeSpace", 0)))
            used_bytes = max(0, cap_bytes - free_bytes)
            accessible = bool(getattr(summary, "accessible", False))

            mounted_clusters: set[str] = set()
            for mount in d_bag.get("host") or ():
                host_key = getattr(mount, "key", None)
                if host_key is None:
                    continue
                h_meta = host_meta_by_moid.get(_moid_of(host_key))
                if h_meta is not None and h_meta[1]:
                    mounted_clusters.add(h_meta[1])

            built_datastores.append(
                MonitorDatastore(
                    name=d_name,
                    datacenter=d_dc,
                    datastore_type=ds_type,
                    capacity_bytes=cap_bytes,
                    free_bytes=free_bytes,
                    used_bytes=used_bytes,
                    used_percent=compute_percent(used_bytes, cap_bytes),
                    accessible=accessible,
                    clusters=tuple(sorted(mounted_clusters)),
                )
            )

        return VSphereMonitorSnapshot(
            platform=MonitorPlatformMetadata(
                endpoint=self._endpoint,
                api_type=about.api_type,
                product_version=about.version,
                product_name=self._product_name,
                instance_uuid=about.instance_uuid,
                polled_at=polled_at,
                partial=partial,
                simulated=False,
            ),
            datacenters=tuple(sorted(datacenters)),
            resource_pool_count=resource_pool_count,
            clusters=tuple(built_clusters),
            hosts=tuple(built_hosts),
            datastores=tuple(built_datastores),
            vms=tuple(built_vms),
            alarms=tuple(alarms),
            events=tuple(events),
        )


# -- opt-in live vCenter monitoring gate (criterion 6) --------------------------------


@dataclass(frozen=True)
class MonitorLiveGate:
    """Decision of :func:`live_vcenter_monitor_gate` for the opt-in live vCenter poll test."""

    ok: bool
    reason: str
    endpoint: str | None = None
    credential_ref: SecretRef | None = None
    verify_tls: bool = True


def live_vcenter_monitor_gate(environ: Mapping[str, str]) -> MonitorLiveGate:
    """Determine whether the opt-in live vCenter monitoring test may run.

    Default gates never set ``CYBERRANGE_LIVE_VCENTER_MONITOR=1``, so the live test is
    always skipped unless explicitly opted in with a valid endpoint, resolvable credentials,
    and the ``pyVmomi`` extra installed. Nothing here contacts the network.
    """
    if environ.get(LIVE_MONITOR_OPT_IN) != "1":
        return MonitorLiveGate(
            False,
            f"live vCenter monitor test not opted in (set {LIVE_MONITOR_OPT_IN}=1)",
        )

    endpoint_raw = environ.get(LIVE_MONITOR_ENDPOINT_VAR, "").strip()
    ref_raw = environ.get(LIVE_MONITOR_CREDENTIAL_REF_VAR, "").strip()
    verify_tls = environ.get(LIVE_MONITOR_VERIFY_TLS_VAR, "1").strip() != "0"

    if not endpoint_raw or not ref_raw:
        # Also allow deriving endpoint + credential_ref from an existing single ESXi inventory site.
        sites = sorted(
            {
                s.strip()
                for s in environ.get("CYBERRANGE_ESXI_REAL_SITES", "").split(",")
                if s.strip()
            }
        )
        inv_path = environ.get("CYBERRANGE_INVENTORY_FILE", "").strip()
        if len(sites) == 1 and inv_path and Path(inv_path).is_file():
            try:
                from cyberrange.inventory import Inventory

                inv = Inventory.from_yaml(Path(inv_path).read_text("utf-8"))
                esxi_cfg = inv.site(sites[0]).esxi
                if esxi_cfg is not None:
                    endpoint_raw = str(esxi_cfg.vcenter.endpoint)
                    ref_raw = str(esxi_cfg.vcenter.credentials)
                    verify_tls = bool(esxi_cfg.vcenter.verify_tls)
            except Exception as exc:
                return MonitorLiveGate(
                    False,
                    "could not load ESXi site from CYBERRANGE_INVENTORY_FILE "
                    f"({type(exc).__name__})",
                )

    if not endpoint_raw:
        return MonitorLiveGate(
            False,
            f"{LIVE_MONITOR_ENDPOINT_VAR} must name the vCenter host or host:port",
        )
    try:
        validate_monitor_endpoint(endpoint_raw)
    except DomainValidationError:
        return MonitorLiveGate(
            False,
            f"{LIVE_MONITOR_ENDPOINT_VAR} is not a valid host or host:port",
        )

    if not ref_raw.startswith("secret://"):
        return MonitorLiveGate(
            False,
            f"{LIVE_MONITOR_CREDENTIAL_REF_VAR} must be a secret:// reference",
        )
    try:
        secret_ref = SecretRef(ref=ref_raw)
    except Exception:
        return MonitorLiveGate(
            False,
            f"{LIVE_MONITOR_CREDENTIAL_REF_VAR} is not a valid secret:// reference",
        )
    user_var, pass_var = env_var_names(secret_ref)
    missing = [v for v in (user_var, pass_var) if not environ.get(v)]
    if missing:
        return MonitorLiveGate(
            False,
            f"credential variables not set: {', '.join(missing)}",
        )

    if importlib.util.find_spec("pyVmomi") is None:
        return MonitorLiveGate(
            False,
            "the pyVmomi extra is not installed (pip install '.[esxi]')",
        )

    return MonitorLiveGate(
        True,
        "opted in",
        endpoint=endpoint_raw,
        credential_ref=secret_ref,
        verify_tls=verify_tls,
    )
