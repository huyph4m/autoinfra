"""Read-only monitoring readers for mock sites, ESXi inventory sites, and vCenter connections (T75).

Monitoring is strictly read-only (amendment A4.4, A4.9): this module holds and invokes only
:class:`~cyberrange.providers.esxi.VSphereMonitorReader` implementations (``connect()`` and
``snapshot()``) and read-only :class:`~cyberrange.adapters.backend.ProviderInventory` queries.
Nothing here mutates any real or simulated hypervisor.

Invariant 2 (no silent fallback): a platform configured for a real vCenter (``simulated=False``)
uses :class:`~cyberrange.providers.esxi.PyVmomiMonitorReader` exclusively and never falls back to
fake or simulated data.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from cyberrange.adapters.backend import ProviderInventory
from cyberrange.adapters.model import ProviderResource
from cyberrange.connections import (
    ConnectionService,
    ConnectionStatus,
    SecretUnresolvedError,
)
from cyberrange.domain import (
    Clock,
    CyberRangeError,
    DomainValidationError,
    InvariantViolationError,
    SecretRef,
)
from cyberrange.inventory import ProviderKind, Site
from cyberrange.providers.esxi import (
    DEFAULT_MONITOR_TIMEOUT_SECONDS,
    MONITOR_NOT_CONNECTED,
    MONITOR_READ_FAILED,
    AboutInfo,
    EventLevel,
    FakeVSphereClient,
    FakeVSphereMonitorReader,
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
    MonitorVmNic,
    PyVmomiClient,
    PyVmomiMonitorReader,
    SwitchType,
    VlanMode,
    VmPowerState,
    VmToolsStatus,
    VSphereClient,
    VSphereCredentials,
    VSphereMonitorError,
    VSphereMonitorReader,
    VSphereMonitorSnapshot,
    compute_percent,
    screen_monitor_text,
    validate_monitor_endpoint,
)
from cyberrange.virtualization.errors import RealVCenterOptInRequiredError
from cyberrange.virtualization.models import (
    PlatformSource,
    VirtualizationPlatform,
)

ReaderMode = Literal["simulated", "real"]


@dataclass(frozen=True)
class SiteMonitorBinding:
    """Read-only infrastructure handle for one configured inventory site."""

    site: Site
    provider_inventory: ProviderInventory
    vsphere_client: VSphereClient | None = None


class MockSiteMonitorReader:
    """Read-only :class:`VSphereMonitorReader` for a ``provider: mock`` inventory site (T75 c1).

    Derives deterministic clusters, ESXi hosts, datastores, and capacity from the site's
    configured :class:`~cyberrange.inventory.Capacity` and maps live workloads from the site's
    :class:`~cyberrange.adapters.backend.ProviderInventory` into :class:`MonitorVm` records.
    Every snapshot carries ``simulated=True``. Exposes zero mutating methods on the provider.
    """

    def __init__(
        self,
        *,
        site: Site,
        provider_inventory: ProviderInventory,
        clock: Clock,
        endpoint: str | None = None,
    ) -> None:
        if site.provider is not ProviderKind.MOCK:
            raise DomainValidationError(
                f"MockSiteMonitorReader requires a mock site, got {site.provider.value}",
                code="invalid_site_provider",
            )
        self._site = site
        self._inventory = provider_inventory
        self._clock = clock
        self._endpoint = validate_monitor_endpoint(endpoint or f"{site.name}.mock.internal")
        self._lock = threading.Lock()
        self._connected = False
        self._connect_error_code: str | None = None
        self._snapshot_error_code: str | None = None
        self._force_partial = False
        self._powered_on_since: dict[str, datetime] = {}
        self._planted_vms: dict[str, MonitorVm] = {}
        self._planted_alarms: list[MonitorAlarm] = []
        self._planted_events: list[MonitorEvent] = []

    @property
    def endpoint(self) -> str:
        return self._endpoint

    # -- test planting & fault helpers (never mutate MockProvider) --------------------

    def plant_vm(self, vm: MonitorVm) -> None:
        with self._lock:
            self._planted_vms[vm.moid] = vm

    def plant_alarm(self, alarm: MonitorAlarm) -> None:
        with self._lock:
            self._planted_alarms.append(alarm)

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
            entity_name=screen_monitor_text(entity_name, max_length=256),
            message=screen_monitor_text(message, max_length=500),
        )
        with self._lock:
            self._planted_events.append(screened)
        return screened

    def fail_connect(self, code: str | None) -> None:
        with self._lock:
            self._connect_error_code = code

    def fail_snapshot(self, code: str | None) -> None:
        with self._lock:
            self._snapshot_error_code = code

    def set_partial(self, partial: bool) -> None:
        with self._lock:
            self._force_partial = partial

    # -- VSphereMonitorReader protocol ------------------------------------------------

    def connect(self) -> AboutInfo:
        with self._lock:
            err = self._connect_error_code
            if err is not None:
                raise VSphereMonitorError(
                    f"simulated mock-site monitor connect failure ({err})",
                    code=err,
                )
            self._connected = True
        return AboutInfo(
            api_type="VirtualCenter",
            version="simulated-1.0",
            instance_uuid=f"mock-site-{self._site.name}",
        )

    def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise DomainValidationError("timeout_seconds must be positive", code="invalid_timeout")
        with self._lock:
            if not self._connected:
                raise VSphereMonitorError(
                    "mock-site monitor reader is not connected",
                    code=MONITOR_NOT_CONNECTED,
                )
            err = self._snapshot_error_code
            if err is not None:
                raise VSphereMonitorError(
                    f"simulated mock-site monitor snapshot failure ({err})",
                    code=err,
                )
            partial = self._force_partial
            planted_vms = dict(self._planted_vms)
            alarms = tuple(self._planted_alarms[:100])
            events = tuple(self._planted_events[:100])

        now = self._clock.now()
        dc_name = f"dc-{self._site.name}"
        cluster_name = f"{self._site.name}-cluster"
        cap = self._site.capacity
        host_count = 2 if (cap.vcpu >= 8 and cap.memory_mb >= 4096) else 1
        host_names = [
            f"esx-{idx:02d}.{self._site.name}.mock.internal" for idx in range(1, host_count + 1)
        ]

        vms = self.collect_live_vms(
            now=now,
            datacenter=dc_name,
            cluster=cluster_name,
            host_names=host_names,
            extra_vms=planted_vms,
        )

        # Compute deterministic host, cluster, and datastore figures from site capacity & VMs.
        total_cores = max(host_count, int(cap.vcpu))
        total_mem_mb = max(host_count * 1024, int(cap.memory_mb))
        hosts: list[MonitorHost] = []
        mgmt_pool = next(
            (p for p in self._site.network.ip_pools if p.plane.value == "management"),
            None,
        )
        mgmt_net = mgmt_pool.network if mgmt_pool is not None else None
        for idx, h_name in enumerate(host_names):
            h_cores = total_cores // host_count + (1 if idx < (total_cores % host_count) else 0)
            h_mem_mb = total_mem_mb // host_count + (1 if idx < (total_mem_mb % host_count) else 0)
            h_cap_mhz = h_cores * 2400
            h_vms = [v for v in vms if v.host == h_name]
            h_running = [v for v in h_vms if v.power_state is VmPowerState.POWERED_ON]
            used_mhz = min(h_cap_mhz, sum(v.vcpu * 1200 for v in h_running))
            used_mem_mb = min(h_mem_mb, sum(v.memory_mb for v in h_running))
            vmk_ip = (
                str(mgmt_net.network_address + 10 + idx + 1)
                if mgmt_net is not None and mgmt_net.num_addresses > 20
                else f"10.20.0.{11 + idx}"
            )
            vmk_prefix = mgmt_net.prefixlen if mgmt_net is not None else 24
            hosts.append(
                MonitorHost(
                    name=h_name,
                    datacenter=dc_name,
                    cluster=cluster_name,
                    connection_state=HostConnectionState.CONNECTED,
                    power_state=HostPowerState.POWERED_ON,
                    maintenance_mode=False,
                    esxi_version="simulated-1.0",
                    cpu_model="Simulated Range Compute Host",
                    cpu_sockets=max(1, h_cores // 16),
                    physical_cores=h_cores,
                    logical_threads=h_cores * 2,
                    cpu_capacity_mhz=h_cap_mhz,
                    cpu_used_mhz=used_mhz,
                    cpu_usage_percent=compute_percent(used_mhz, h_cap_mhz),
                    memory_total_mb=h_mem_mb,
                    memory_used_mb=used_mem_mb,
                    memory_usage_percent=compute_percent(used_mem_mb, h_mem_mb),
                    uptime_seconds=86_400,
                    running_vms=len(h_running),
                    total_vms=len(h_vms),
                    vmknics=(
                        MonitorHostVmkNic(
                            device="vmk0",
                            mac_address=f"00:50:56:b0:{idx + 1:02x}:01",
                            ip_address=vmk_ip,
                            prefix_length=vmk_prefix,
                            portgroup="Management Network",
                            switch_name="vSwitch0",
                            vlan_id=10,
                            services=("management", "vmotion"),
                        ),
                    ),
                )
            )

        c_cap_mhz = sum(h.cpu_capacity_mhz for h in hosts)
        c_used_mhz = sum(h.cpu_used_mhz for h in hosts)
        c_mem_cap = sum(h.memory_total_mb for h in hosts)
        c_mem_used = sum(h.memory_used_mb for h in hosts)
        cluster = MonitorCluster(
            name=cluster_name,
            datacenter=dc_name,
            host_count=len(hosts),
            physical_cores=sum(h.physical_cores for h in hosts),
            cpu_capacity_mhz=c_cap_mhz,
            cpu_used_mhz=c_used_mhz,
            cpu_usage_percent=compute_percent(c_used_mhz, c_cap_mhz),
            memory_capacity_mb=c_mem_cap,
            memory_used_mb=c_mem_used,
            memory_usage_percent=compute_percent(c_mem_used, c_mem_cap),
        )

        ds_cap_bytes = max(1, int(cap.storage_gb)) * 1024 * 1024 * 1024
        ds_used_bytes = min(ds_cap_bytes, sum(v.storage_used_bytes for v in vms))
        ds_free_bytes = max(0, ds_cap_bytes - ds_used_bytes)
        datastore = MonitorDatastore(
            name=f"{self._site.name}-ds",
            datacenter=dc_name,
            datastore_type="SIMULATED",
            capacity_bytes=ds_cap_bytes,
            free_bytes=ds_free_bytes,
            used_bytes=ds_used_bytes,
            used_percent=compute_percent(ds_used_bytes, ds_cap_bytes),
            accessible=True,
            clusters=(cluster_name,),
        )

        distinct_pools = {v.resource_pool for v in vms if v.resource_pool} | {"Resources"}
        switches, portgroups = self._collect_networks(
            datacenter=dc_name,
            host_names=tuple(host_names),
            vms=vms,
            mgmt_cidr=str(mgmt_net) if mgmt_net is not None else "10.20.0.0/24",
        )
        return VSphereMonitorSnapshot(
            platform=MonitorPlatformMetadata(
                endpoint=self._endpoint,
                api_type="VirtualCenter",
                product_version="simulated-1.0",
                product_name=f"Simulated Provider ({self._site.name})",
                instance_uuid=f"mock-site-{self._site.name}",
                polled_at=now,
                partial=partial,
                simulated=True,
            ),
            datacenters=(dc_name,),
            resource_pool_count=len(distinct_pools),
            clusters=(cluster,),
            hosts=tuple(hosts),
            datastores=(datastore,),
            vms=tuple(vms),
            switches=switches,
            portgroups=portgroups,
            alarms=alarms,
            events=events,
        )

    def _collect_networks(
        self,
        *,
        datacenter: str,
        host_names: tuple[str, ...],
        vms: list[MonitorVm],
        mgmt_cidr: str,
    ) -> tuple[tuple[MonitorSwitch, ...], tuple[MonitorPortGroup, ...]]:
        """Derive virtual switches, distributed switches, and port groups from site config and
        live provider segments (read-only)."""
        dvs_name = f"dvs-{self._site.name}"
        vlan_ranges = tuple(f"{r.first}-{r.last}" for r in self._site.range_vlans)
        portgroups: list[MonitorPortGroup] = [
            MonitorPortGroup(
                name="Management Network",
                datacenter=datacenter,
                switch_name="vSwitch0",
                switch_type=SwitchType.STANDARD,
                vlan_id=10,
                vlan_mode=VlanMode.ACCESS,
                subnet_cidr=mgmt_cidr,
                port_count=128,
                connected_vms=0,
                hosts=host_names,
            ),
            MonitorPortGroup(
                name=f"{dvs_name}-trunk",
                datacenter=datacenter,
                switch_name=dvs_name,
                switch_type=SwitchType.DISTRIBUTED,
                vlan_range=vlan_ranges[0] if vlan_ranges else None,
                vlan_mode=VlanMode.TRUNK if vlan_ranges else VlanMode.NONE,
                port_count=256,
                connected_vms=0,
                hosts=host_names,
            ),
        ]

        segments = self._inventory.inventory(kinds=("segment",))
        dvs_vm_total = 0
        for seg in segments:
            attrs = seg.attributes
            raw_vlan = attrs.get("vlan")
            vlan_id = (
                int(raw_vlan)
                if isinstance(raw_vlan, int)
                and not isinstance(raw_vlan, bool)
                and 0 <= raw_vlan <= 4094
                else None
            )
            cidr = str(attrs.get("cidr")) if attrs.get("cidr") else None
            attached = sum(1 for vm in vms if any(nic.portgroup == seg.name for nic in vm.nics))
            dvs_vm_total += attached
            portgroups.append(
                MonitorPortGroup(
                    name=seg.name,
                    datacenter=datacenter,
                    switch_name=dvs_name,
                    switch_type=SwitchType.DISTRIBUTED,
                    vlan_id=vlan_id,
                    vlan_mode=VlanMode.ACCESS if vlan_id is not None else VlanMode.NONE,
                    subnet_cidr=cidr,
                    port_count=64,
                    connected_vms=attached,
                    hosts=host_names,
                    reservation_id=seg.reservation_id,
                )
            )

        dvs_pg_count = sum(1 for pg in portgroups if pg.switch_name == dvs_name)
        switches = (
            MonitorSwitch(
                name="vSwitch0",
                datacenter=datacenter,
                switch_type=SwitchType.STANDARD,
                version="simulated-1.0",
                mtu=1500,
                uplinks=("vmnic0", "vmnic1"),
                hosts=host_names,
                portgroup_count=1,
                connected_vms=0,
                vlan_ranges=("10",),
            ),
            MonitorSwitch(
                name=dvs_name,
                datacenter=datacenter,
                switch_type=SwitchType.DISTRIBUTED,
                version="8.0.0",
                mtu=1500,
                uplinks=("vmnic2", "vmnic3"),
                hosts=host_names,
                portgroup_count=dvs_pg_count,
                connected_vms=dvs_vm_total,
                vlan_ranges=vlan_ranges,
            ),
        )
        return switches, tuple(portgroups)

    def collect_live_vms(
        self,
        *,
        now: datetime,
        datacenter: str | None = None,
        cluster: str | None = None,
        host_names: list[str] | None = None,
        extra_vms: Mapping[str, MonitorVm] | None = None,
    ) -> list[MonitorVm]:
        """Read current VM workloads from :class:`ProviderInventory` without mutating it."""
        dc_name = datacenter or f"dc-{self._site.name}"
        cluster_name = cluster or f"{self._site.name}-cluster"
        if host_names is None:
            cap = self._site.capacity
            count = 2 if (cap.vcpu >= 8 and cap.memory_mb >= 4096) else 1
            host_names = [
                f"esx-{idx:02d}.{self._site.name}.mock.internal" for idx in range(1, count + 1)
            ]

        rows = self._inventory.inventory(kinds=("vm",))
        segments_by_res_and_name = {
            (seg.reservation_id, seg.name): seg
            for seg in self._inventory.inventory(kinds=("segment",))
        }
        ports_by_vm: dict[tuple[str | None, str], list[ProviderResource]] = {}
        for pr in self._inventory.inventory(kinds=("port", "port_binding")):
            workload = pr.attributes.get("workload")
            if isinstance(workload, str):
                ports_by_vm.setdefault((pr.reservation_id, workload), []).append(pr)
        by_moid: dict[str, MonitorVm] = dict(extra_vms or {})
        live_ids = {r.id for r in rows}

        with self._lock:
            for stale_id in [rid for rid in self._powered_on_since if rid not in live_ids]:
                del self._powered_on_since[stale_id]

        for idx, row in enumerate(rows):
            if row.id in by_moid:
                continue
            by_moid[row.id] = self._map_provider_vm(
                row,
                vm_index=idx,
                now=now,
                datacenter=dc_name,
                cluster=cluster_name,
                host=host_names[idx % len(host_names)],
                port_bindings=ports_by_vm.get((row.reservation_id, row.name), ()),
                segments=segments_by_res_and_name,
            )
        return list(by_moid.values())

    def _map_provider_vm(
        self,
        row: ProviderResource,
        *,
        vm_index: int = 0,
        now: datetime,
        datacenter: str,
        cluster: str,
        host: str,
        port_bindings: tuple[ProviderResource, ...] | list[ProviderResource] = (),
        segments: Mapping[tuple[str | None, str], ProviderResource] = {},
    ) -> MonitorVm:
        attrs = row.attributes
        if row.running:
            power = VmPowerState.POWERED_ON
        elif attrs.get("power") == "suspended":
            power = VmPowerState.SUSPENDED
        else:
            power = VmPowerState.POWERED_OFF

        with self._lock:
            if power is VmPowerState.POWERED_ON:
                started = self._powered_on_since.setdefault(row.id, now)
            elif power is VmPowerState.POWERED_OFF:
                self._powered_on_since.pop(row.id, None)
                started = None
            else:
                started = self._powered_on_since.get(row.id)

        running_seconds = (
            max(0, int((now - started).total_seconds()))
            if (power is VmPowerState.POWERED_ON and started is not None)
            else None
        )
        vcpu_raw = attrs.get("cpu")
        mem_raw = attrs.get("memory_mb")
        disk_raw = attrs.get("disk_gb") or attrs.get("storage_gb")
        vcpu = int(vcpu_raw) if isinstance(vcpu_raw, int) and not isinstance(vcpu_raw, bool) else 2
        mem_mb = (
            int(mem_raw) if isinstance(mem_raw, int) and not isinstance(mem_raw, bool) else 2048
        )
        disk_gb = (
            int(disk_raw) if isinstance(disk_raw, int) and not isinstance(disk_raw, bool) else 20
        )
        prov_bytes = max(1, disk_gb) * 1024 * 1024 * 1024
        used_bytes = prov_bytes // 2
        folder_path = (
            f"/{datacenter}/vm/cyber-range/{row.reservation_id}"
            if row.reservation_id
            else f"/{datacenter}/vm/unmanaged"
        )
        pool_name = f"rp-{row.reservation_id}" if row.reservation_id else "Resources"
        guest_os = screen_monitor_text(str(attrs.get("os") or "linuxGuest"), max_length=64)
        dvs_name = f"dvs-{self._site.name}"
        nics: list[MonitorVmNic] = []
        if port_bindings:
            import ipaddress

            for nic_idx, pb in enumerate(port_bindings, start=1):
                seg_name = str(pb.attributes.get("segment") or "")
                seg = segments.get((row.reservation_id, seg_name))
                vlan_val = seg.attributes.get("vlan") if seg is not None else None
                vlan_id = (
                    int(vlan_val)
                    if isinstance(vlan_val, int)
                    and not isinstance(vlan_val, bool)
                    and 0 <= vlan_val <= 4094
                    else None
                )
                ips: list[str] = []
                cidr_raw = seg.attributes.get("cidr") if seg is not None else None
                if isinstance(cidr_raw, str):
                    try:
                        net = ipaddress.ip_network(cidr_raw, strict=False)
                        host_offset = 10 + (
                            (vm_index * 3 + nic_idx) % max(1, net.num_addresses - 12)
                        )
                        if net.num_addresses > host_offset + 1:
                            ips.append(str(net.network_address + host_offset))
                    except ValueError:
                        pass
                nics.append(
                    MonitorVmNic(
                        label=f"Network adapter {nic_idx}",
                        mac_address=f"00:50:56:c0:{(vm_index + 1) % 256:02x}:{nic_idx:02x}",
                        ip_addresses=tuple(ips),
                        portgroup=seg_name or None,
                        switch_name=dvs_name,
                        vlan_id=vlan_id,
                        connected=power is VmPowerState.POWERED_ON,
                    )
                )

        return MonitorVm(
            moid=row.id,
            name=row.name,
            power_state=power,
            folder_path=folder_path,
            datacenter=datacenter,
            cluster=cluster,
            host=host,
            resource_pool=pool_name,
            vcpu=max(1, vcpu),
            memory_mb=max(1, mem_mb),
            storage_provisioned_bytes=prov_bytes,
            storage_used_bytes=used_bytes,
            powered_on_since=started if power is VmPowerState.POWERED_ON else None,
            running_seconds=running_seconds,
            guest_os_family=guest_os or "linuxGuest",
            tools_status=(
                VmToolsStatus.RUNNING
                if power is VmPowerState.POWERED_ON
                else VmToolsStatus.NOT_RUNNING
            ),
            reservation_id=row.reservation_id,
            nics=tuple(nics),
        )


def classify_monitor_error(exc: BaseException) -> str:
    """Map a connect/snapshot exception to a stable snake_case code without echoing text."""
    if isinstance(exc, VSphereMonitorError):
        return exc.code
    if isinstance(exc, SecretUnresolvedError):
        return "credential_unresolved"
    if isinstance(exc, CyberRangeError):
        if exc.code in {"secret_unresolved", "credential_unresolved"}:
            return "credential_unresolved"
        return exc.code
    return MONITOR_READ_FAILED


class MonitorReaderRegistry:
    """Resolves read-only :class:`VSphereMonitorReader` instances for platforms (task T75).

    * Inventory ``mock`` sites -> :class:`MockSiteMonitorReader` (``simulated=True``).
    * Inventory ``esxi`` sites -> :class:`FakeVSphereMonitorReader` when backed by
      :class:`FakeVSphereClient` (``simulated=True``), or :class:`PyVmomiMonitorReader` sharing
      the site's :class:`PyVmomiClient` (``simulated=False``; never falls back to fake).
    * Monitor-only ``vcenter`` connections:
      - When ``platform.simulated=False``: strictly requires ``platform.real_vcenter_opted_in``
        (raises :class:`RealVCenterOptInRequiredError` otherwise) and uses
        :class:`PyVmomiMonitorReader` (or an explicitly injected non-simulated reader for unit
        tests with stubbed vSphere ``ServiceInstance``), NEVER falling back to fake data
        (invariant 2).
      - When ``platform.simulated=True`` (default gates & E2E server): verifies connection
        enabled status and credential resolution through :class:`ConnectionService` on every
        connect/poll, then delegates to a deterministic :class:`FakeVSphereMonitorReader` per
        endpoint.
    """

    def __init__(
        self,
        *,
        clock: Clock,
        connections: ConnectionService,
        site_bindings: Mapping[str, SiteMonitorBinding] | None = None,
        default_mode: ReaderMode = "simulated",
        real_reader_factory: Callable[..., VSphereMonitorReader] | None = None,
    ) -> None:
        self._clock = clock
        self._connections = connections
        self._default_mode: ReaderMode = default_mode
        self._real_reader_factory = real_reader_factory
        self._lock = threading.RLock()
        self._site_bindings: dict[str, SiteMonitorBinding] = dict(site_bindings or {})
        self._site_readers: dict[str, VSphereMonitorReader] = {}
        self._fake_readers_by_endpoint: dict[str, FakeVSphereMonitorReader] = {}

    @property
    def default_mode(self) -> ReaderMode:
        return self._default_mode

    def site_binding(self, site_name: str) -> SiteMonitorBinding | None:
        with self._lock:
            return self._site_bindings.get(site_name)

    def mock_site_reader(self, site_name: str) -> MockSiteMonitorReader | None:
        with self._lock:
            binding = self._site_bindings.get(site_name)
            if binding is None or binding.site.provider is not ProviderKind.MOCK:
                return None
            reader = self._ensure_site_reader_locked(site_name, binding)
            return reader if isinstance(reader, MockSiteMonitorReader) else None

    def register_fake_reader(
        self, endpoint: str, reader: FakeVSphereMonitorReader
    ) -> FakeVSphereMonitorReader:
        """Register or replace a :class:`FakeVSphereMonitorReader` for ``endpoint``."""
        checked = validate_monitor_endpoint(endpoint)
        with self._lock:
            self._fake_readers_by_endpoint[checked] = reader
        return reader

    def fake_reader_for(self, endpoint: str) -> FakeVSphereMonitorReader:
        """Return (creating if absent) the :class:`FakeVSphereMonitorReader` for ``endpoint``."""
        checked = validate_monitor_endpoint(endpoint)
        with self._lock:
            existing = self._fake_readers_by_endpoint.get(checked)
            if existing is None:
                existing = FakeVSphereMonitorReader(endpoint=checked, clock=self._clock)
                self._fake_readers_by_endpoint[checked] = existing
            return existing

    def remove_platform(self, platform: VirtualizationPlatform) -> None:
        """Release any reader resources associated with a deleted monitor-only platform."""
        if platform.source is PlatformSource.CONNECTION:
            with self._lock:
                reader = self._fake_readers_by_endpoint.get(platform.endpoint)
                if reader is not None:
                    reader.disconnect()

    def close(self) -> None:
        with self._lock:
            for reader in self._fake_readers_by_endpoint.values():
                reader.disconnect()

    # -- reader acquisition & credential verification ---------------------------------

    def is_site_simulated(self, site_name: str) -> bool:
        with self._lock:
            binding = self._site_bindings.get(site_name)
        if binding is None:
            raise DomainValidationError(
                f"unknown inventory site {site_name!r}",
                code="unknown_linked_site",
            )
        if binding.site.provider is ProviderKind.MOCK:
            return True
        return not isinstance(binding.vsphere_client, PyVmomiClient)

    def _ensure_site_reader_locked(
        self, site_name: str, binding: SiteMonitorBinding
    ) -> VSphereMonitorReader:
        existing = self._site_readers.get(site_name)
        if existing is not None:
            return existing
        if binding.site.provider is ProviderKind.MOCK:
            reader: VSphereMonitorReader = MockSiteMonitorReader(
                site=binding.site,
                provider_inventory=binding.provider_inventory,
                clock=self._clock,
            )
        elif isinstance(binding.vsphere_client, PyVmomiClient):
            reader = PyVmomiMonitorReader.from_client(
                binding.vsphere_client,
                clock=self._clock,
            )
        elif isinstance(binding.vsphere_client, FakeVSphereClient):
            reader = FakeVSphereMonitorReader.from_fake_client(
                binding.vsphere_client,
                clock=self._clock,
            )
        else:
            raise InvariantViolationError(
                f"ESXi site {site_name!r} has no configured VSphereClient",
                code="site_client_missing",
            )
        self._site_readers[site_name] = reader
        return reader

    def verify_connection_credentials(
        self, connection_id: str
    ) -> tuple[str, str, bool, SecretRef | None]:
        """Validate ``connection_id`` is enabled, resolve its credential & optional CA transiently,
        and return ``(endpoint, username, tls_verify, ca_ref)`` without retaining any secret."""
        stored = self._connections.store.get(connection_id)
        if stored.connection_type != "vcenter":
            raise VSphereMonitorError(
                "virtualization platform connection must be of type 'vcenter'",
                code="connection_type_mismatch",
            )
        if stored.status is ConnectionStatus.DISABLED:
            raise VSphereMonitorError(
                "connection is disabled",
                code="disabled",
            )
        endpoint = validate_monitor_endpoint(stored.endpoint or "")
        username = str(stored.settings.get("username") or "").strip()
        if not username:
            raise VSphereMonitorError(
                "vCenter connection is missing username setting",
                code="credential_unresolved",
            )
        target = self._connections.target_as_system(connection_id)
        if target.credential is None:
            raise VSphereMonitorError(
                "vCenter connection has no credential reference",
                code="credential_unresolved",
            )
        pwd = target.credential()
        del pwd
        if target.ca_ref is not None and target.tls_verify:
            ca_pem = self._connections.secrets.resolve(target.ca_ref, 1)
            del ca_pem
        return endpoint, username, target.tls_verify, target.ca_ref

    def build_connection_reader(
        self,
        *,
        connection_id: str,
        simulated: bool,
        real_vcenter_opted_in: bool,
        timeout_seconds: float = DEFAULT_MONITOR_TIMEOUT_SECONDS,
    ) -> tuple[VSphereMonitorReader, bool, bool]:
        """Build or look up ``(reader, tls_verify, owns_reader_session)`` for ``connection_id``."""
        if not simulated and not real_vcenter_opted_in:
            raise RealVCenterOptInRequiredError(
                "real vCenter monitoring requires explicit platform-administrator opt-in"
            )
        endpoint, username, tls_verify, ca_ref = self.verify_connection_credentials(connection_id)

        if simulated:
            return self.fake_reader_for(endpoint), tls_verify, False

        # Real vCenter path (simulated=False): NEVER fall back to FakeVSphereMonitorReader!
        def resolve_creds() -> VSphereCredentials:
            target = self._connections.target_as_system(connection_id)
            if target.credential is None:
                raise VSphereMonitorError(
                    "vCenter connection has no credential reference",
                    code="credential_unresolved",
                )
            return VSphereCredentials(username=username, password=target.credential())

        ca_fn: Callable[[], str] | None = None
        if ca_ref is not None and tls_verify:
            secrets = self._connections.secrets

            def ca_fn(_ref: SecretRef = ca_ref) -> str:
                return secrets.resolve(_ref, 1)

        if self._real_reader_factory is not None:
            reader = self._real_reader_factory(
                endpoint=endpoint,
                credentials=resolve_creds,
                verify_tls=tls_verify,
                ca_pem=ca_fn,
                clock=self._clock,
                default_timeout_seconds=timeout_seconds,
            )
            return reader, tls_verify, True

        reader = PyVmomiMonitorReader(
            endpoint=endpoint,
            credentials=resolve_creds,
            verify_tls=tls_verify,
            ca_pem=ca_fn,
            clock=self._clock,
            default_timeout_seconds=timeout_seconds,
        )
        return reader, tls_verify, True

    def reader_for_platform(
        self,
        platform: VirtualizationPlatform,
        *,
        timeout_seconds: float = DEFAULT_MONITOR_TIMEOUT_SECONDS,
    ) -> tuple[VSphereMonitorReader, bool]:
        """Return ``(reader, owns_session)`` for ``platform``."""
        if platform.source is PlatformSource.INVENTORY_SITE:
            assert platform.linked_site is not None
            with self._lock:
                binding = self._site_bindings.get(platform.linked_site)
                if binding is None:
                    raise VSphereMonitorError(
                        "linked inventory site is not available",
                        code="unreachable",
                    )
                reader = self._ensure_site_reader_locked(platform.linked_site, binding)
            return reader, False

        assert platform.connection_id is not None
        reader, _tls_verify, owns_session = self.build_connection_reader(
            connection_id=platform.connection_id,
            simulated=platform.simulated,
            real_vcenter_opted_in=platform.real_vcenter_opted_in,
            timeout_seconds=timeout_seconds,
        )
        return reader, owns_session
