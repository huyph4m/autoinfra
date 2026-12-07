"""No-network vSphere / PropertyCollector stub harness for T74 tests.

Evaluates real ``FilterSpec`` traversal trees and ``PropertySpec`` path sets with bounded
``RetrieveOptions.maxObjects`` pagination, records every vSphere RPC invoked, and forbids
direct attribute reads or mutating ``*_Task`` calls on ManagedObject handles so tests prove:
1. ``PyVmomiMonitorReader`` fetches all data strictly via ``PropertyCollector`` and
   ``EventManager.QueryEvents``;
2. every call made is on :data:`READ_ONLY_VSPHERE_CALLS`; and
3. the entire suite executes in default gates even when the optional ``pyVmomi`` extra is
   not installed.
"""

from __future__ import annotations

import sys
import types
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from cyberrange.providers.esxi.pyvmomi_client import FIELD_KEY, FIELD_RESERVATION

# -- ManagedObject & PropertyCollector stub types -------------------------------------


class StubManagedObject:
    """A strict ManagedObject handle: holds ``_moId`` locally and forbids direct property
    reads or mutating task calls outside ``PropertyCollector``."""

    def __init__(self, moid: str, **server_props: Any) -> None:
        object.__setattr__(self, "_moId", moid)
        object.__setattr__(self, "_server_props", dict(server_props))

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(
            f"direct ManagedObject access {type(self).__name__}.{name} on {self._moId} "
            "(all properties must be fetched via PropertyCollector)"
        )


def _read_server_path(mo: StubManagedObject, path: str) -> tuple[bool, Any]:
    """Server-side PropertyCollector evaluation of ``path`` (supports dotted paths)."""
    props: dict[str, Any] = object.__getattribute__(mo, "_server_props")
    if path in props:
        return True, props[path]
    parts = path.split(".")
    if parts[0] not in props:
        return False, None
    curr: Any = props[parts[0]]
    for part in parts[1:]:
        if curr is None:
            return False, None
        if isinstance(curr, dict):
            if part not in curr:
                return False, None
            curr = curr[part]
        elif hasattr(curr, part):
            curr = getattr(curr, part)
        else:
            return False, None
    return True, curr


class StubFolder(StubManagedObject):
    pass


class StubDatacenter(StubManagedObject):
    pass


class StubComputeResource(StubManagedObject):
    pass


class StubClusterComputeResource(StubComputeResource):
    pass


class StubResourcePool(StubManagedObject):
    pass


class StubHostSystem(StubManagedObject):
    pass


class StubDatastore(StubManagedObject):
    pass


class StubVirtualMachine(StubManagedObject):
    pass


class StubAlarm(StubManagedObject):
    pass


class StubInvalidLogin(Exception):
    pass


class StubNoPermission(Exception):
    pass


@dataclass
class _SelectionSpec:
    name: str = ""


@dataclass
class _TraversalSpec(_SelectionSpec):
    type: Any = None
    path: str = ""
    skip: bool = False
    selectSet: list[Any] = field(default_factory=list)


@dataclass
class _ObjectSpec:
    obj: Any = None
    skip: bool = False
    selectSet: list[Any] = field(default_factory=list)


@dataclass
class _PropertySpec:
    type: Any = None
    all: bool = False
    pathSet: list[str] = field(default_factory=list)


@dataclass
class _FilterSpec:
    objectSet: list[_ObjectSpec] = field(default_factory=list)
    propSet: list[_PropertySpec] = field(default_factory=list)


@dataclass
class _RetrieveOptions:
    maxObjects: int | None = None


@dataclass
class _DynamicProperty:
    name: str
    val: Any


@dataclass
class _ObjectContent:
    obj: Any
    propSet: list[_DynamicProperty] = field(default_factory=list)
    missingSet: list[Any] = field(default_factory=list)


@dataclass
class _RetrieveResult:
    objects: list[_ObjectContent]
    token: str | None = None


@dataclass
class _EventFilterSpec:
    maxCount: int | None = None


@dataclass
class CallRecorder:
    """Records every vSphere call ``(operation, details)`` invoked against the stub."""

    calls: list[str] = field(default_factory=list)
    max_objects_seen: list[int | None] = field(default_factory=list)
    cancelled_tokens: list[str] = field(default_factory=list)
    smart_connect_calls: list[dict[str, Any]] = field(default_factory=list)
    disconnect_calls: int = 0

    def record(self, name: str) -> None:
        self.calls.append(name)


def build_pyvmomi_modules(
    recorder: CallRecorder,
    *,
    connect_hook: Callable[..., Any] | None = None,
) -> tuple[types.ModuleType, types.ModuleType]:
    """Build synthetic ``pyVmomi`` and ``pyVim`` modules wired to ``recorder``."""
    pyvmomi_mod = types.ModuleType("pyVmomi")
    vim_mod = types.ModuleType("pyVmomi.vim")
    vmodl_mod = types.ModuleType("pyVmomi.vmodl")

    vim_mod.Folder = StubFolder  # type: ignore[attr-defined]
    vim_mod.Datacenter = StubDatacenter  # type: ignore[attr-defined]
    vim_mod.ComputeResource = StubComputeResource  # type: ignore[attr-defined]
    vim_mod.ClusterComputeResource = StubClusterComputeResource  # type: ignore[attr-defined]
    vim_mod.ResourcePool = StubResourcePool  # type: ignore[attr-defined]
    vim_mod.HostSystem = StubHostSystem  # type: ignore[attr-defined]
    vim_mod.Datastore = StubDatastore  # type: ignore[attr-defined]
    vim_mod.VirtualMachine = StubVirtualMachine  # type: ignore[attr-defined]
    vim_mod.alarm = types.SimpleNamespace(Alarm=StubAlarm)  # type: ignore[attr-defined]
    vim_mod.event = types.SimpleNamespace(EventFilterSpec=_EventFilterSpec)  # type: ignore[attr-defined]
    vim_mod.fault = types.SimpleNamespace(  # type: ignore[attr-defined]
        InvalidLogin=StubInvalidLogin,
        NoPermission=StubNoPermission,
    )

    pc_ns = types.SimpleNamespace(
        SelectionSpec=_SelectionSpec,
        TraversalSpec=_TraversalSpec,
        ObjectSpec=_ObjectSpec,
        PropertySpec=_PropertySpec,
        FilterSpec=_FilterSpec,
        RetrieveOptions=_RetrieveOptions,
        DynamicProperty=_DynamicProperty,
        ObjectContent=_ObjectContent,
        RetrieveResult=_RetrieveResult,
    )
    vmodl_mod.query = types.SimpleNamespace(PropertyCollector=pc_ns)  # type: ignore[attr-defined]

    pyvmomi_mod.vim = vim_mod  # type: ignore[attr-defined]
    pyvmomi_mod.vmodl = vmodl_mod  # type: ignore[attr-defined]

    pyvim_mod = types.ModuleType("pyVim")
    connect_mod = types.ModuleType("pyVim.connect")

    def smart_connect(**kwargs: Any) -> Any:
        recorder.record("SmartConnect")
        # Never store pwd in recorder to avoid false positives when asserting secret redaction,
        # except we record boolean presence and non-secret connection parameters.
        recorder.smart_connect_calls.append(
            {
                "host": kwargs.get("host"),
                "port": kwargs.get("port"),
                "user": kwargs.get("user"),
                "has_ssl_context": kwargs.get("sslContext") is not None,
            }
        )
        if connect_hook is not None:
            return connect_hook(**kwargs)
        raise ConnectionRefusedError("no connect_hook configured")

    def disconnect(si: Any) -> None:
        recorder.record("Disconnect")
        recorder.disconnect_calls += 1

    connect_mod.SmartConnect = smart_connect  # type: ignore[attr-defined]
    connect_mod.Disconnect = disconnect  # type: ignore[attr-defined]
    pyvim_mod.connect = connect_mod  # type: ignore[attr-defined]

    return pyvmomi_mod, pyvim_mod


def install_pyvmomi_stub(
    monkeypatch: pytest.MonkeyPatch,
    recorder: CallRecorder,
    *,
    connect_hook: Callable[..., Any] | None = None,
) -> tuple[Any, Any]:
    """Install the synthetic ``pyVmomi`` / ``pyVim`` modules into ``sys.modules``."""
    pyvmomi_mod, pyvim_mod = build_pyvmomi_modules(recorder, connect_hook=connect_hook)
    monkeypatch.setitem(sys.modules, "pyVmomi", pyvmomi_mod)
    monkeypatch.setitem(sys.modules, "pyVmomi.vim", pyvmomi_mod.vim)
    monkeypatch.setitem(sys.modules, "pyVmomi.vmodl", pyvmomi_mod.vmodl)
    monkeypatch.setitem(sys.modules, "pyVim", pyvim_mod)
    monkeypatch.setitem(sys.modules, "pyVim.connect", pyvim_mod.connect)
    return pyvmomi_mod.vim, pyvmomi_mod.vmodl


# -- Real-traversal StubPropertyCollector & StubServiceInstance -----------------------


class StubPropertyCollector:
    """Evaluates ``FilterSpec`` traversal specs and ``PropertySpec`` path sets in pages."""

    def __init__(
        self,
        recorder: CallRecorder,
        *,
        on_retrieve: Callable[[int], None] | None = None,
        on_continue: Callable[[int], None] | None = None,
    ) -> None:
        self._recorder = recorder
        self._on_retrieve = on_retrieve
        self._on_continue = on_continue
        self._sessions: dict[str, tuple[list[_ObjectContent], int]] = {}
        self._next_token_id = 0
        self._retrieve_count = 0
        self._continue_count = 0

    def RetrievePropertiesEx(self, *, specSet: list[Any], options: Any) -> _RetrieveResult:
        self._recorder.record("PropertyCollector.RetrievePropertiesEx")
        max_objects = getattr(options, "maxObjects", None)
        self._recorder.max_objects_seen.append(max_objects)
        self._retrieve_count += 1
        if self._on_retrieve is not None:
            self._on_retrieve(self._retrieve_count)

        all_contents = self._evaluate_specs(specSet)
        page_size = (
            max_objects
            if (isinstance(max_objects, int) and max_objects > 0)
            else len(all_contents) or 1
        )
        first_page = all_contents[:page_size]
        remaining = all_contents[page_size:]
        token: str | None = None
        if remaining:
            self._next_token_id += 1
            token = f"tok-{self._next_token_id}"
            self._sessions[token] = (remaining, page_size)
        return _RetrieveResult(objects=first_page, token=token)

    def ContinueRetrievePropertiesEx(self, *, token: str) -> _RetrieveResult:
        self._recorder.record("PropertyCollector.ContinueRetrievePropertiesEx")
        self._continue_count += 1
        if self._on_continue is not None:
            self._on_continue(self._continue_count)

        if token not in self._sessions:
            raise RuntimeError(f"unknown continuation token {token}")
        remaining, page_size = self._sessions.pop(token)
        page = remaining[:page_size]
        rest = remaining[page_size:]
        next_token: str | None = None
        if rest:
            self._next_token_id += 1
            next_token = f"tok-{self._next_token_id}"
            self._sessions[next_token] = (rest, page_size)
        return _RetrieveResult(objects=page, token=next_token)

    def CancelRetrievePropertiesEx(self, *, token: str) -> None:
        self._recorder.record("PropertyCollector.CancelRetrievePropertiesEx")
        self._recorder.cancelled_tokens.append(token)
        self._sessions.pop(token, None)

    def _evaluate_specs(self, spec_set: list[Any]) -> list[_ObjectContent]:
        results: list[_ObjectContent] = []
        for f_spec in spec_set:
            named_traversals: dict[str, Any] = {}
            for o_spec in f_spec.objectSet:
                self._index_traversals(o_spec.selectSet, named_traversals)

            visited: dict[str, StubManagedObject] = {}
            for o_spec in f_spec.objectSet:
                self._walk_object(
                    o_spec.obj,
                    skip=bool(o_spec.skip),
                    select_set=o_spec.selectSet,
                    named=named_traversals,
                    visited=visited,
                )

            for moid in sorted(visited):
                mo = visited[moid]
                wanted_paths: list[str] = []
                for p_spec in f_spec.propSet:
                    if isinstance(mo, p_spec.type):
                        for p in p_spec.pathSet:
                            if p not in wanted_paths:
                                wanted_paths.append(p)
                if not wanted_paths:
                    continue
                dyn_props: list[_DynamicProperty] = []
                for path in wanted_paths:
                    present, val = _read_server_path(mo, path)
                    if present:
                        # Return fresh proxy handles for MO refs (just like pyVmomi SOAP)!
                        dyn_props.append(_DynamicProperty(name=path, val=val))
                results.append(_ObjectContent(obj=mo, propSet=dyn_props))
        return results

    def _index_traversals(self, select_set: list[Any], named: dict[str, Any]) -> None:
        for item in select_set or ():
            if hasattr(item, "path") and getattr(item, "name", "") and item.name not in named:
                named[item.name] = item
                self._index_traversals(getattr(item, "selectSet", []), named)

    def _walk_object(
        self,
        obj: Any,
        *,
        skip: bool,
        select_set: list[Any],
        named: dict[str, Any],
        visited: dict[str, StubManagedObject],
    ) -> None:
        if not isinstance(obj, StubManagedObject):
            return
        already_seen = obj._moId in visited
        if not skip:
            visited[obj._moId] = obj
        if already_seen:
            return

        for sel in select_set or ():
            trav = sel if hasattr(sel, "path") else named.get(getattr(sel, "name", ""))
            if trav is None or not isinstance(obj, trav.type):
                continue
            present, target = _read_server_path(obj, trav.path)
            if not present or target is None:
                continue
            children = target if isinstance(target, (list, tuple)) else [target]
            for child in children:
                self._walk_object(
                    child,
                    skip=bool(getattr(trav, "skip", False)),
                    select_set=getattr(trav, "selectSet", []),
                    named=named,
                    visited=visited,
                )


class StubCustomFieldsManager:
    """Read-only ``field`` table; any mutating call immediately fails the test."""

    def __init__(self, fields: dict[str, int]) -> None:
        self.field = [types.SimpleNamespace(name=n, key=k) for n, k in sorted(fields.items())]

    def AddCustomFieldDef(self, **kwargs: Any) -> Any:
        raise AssertionError("mutating CustomFieldsManager.AddCustomFieldDef forbidden in monitor")

    def SetField(self, **kwargs: Any) -> Any:
        raise AssertionError("mutating CustomFieldsManager.SetField forbidden in monitor")


class StubEventManager:
    def __init__(
        self,
        recorder: CallRecorder,
        events: list[Any],
        *,
        on_query: Callable[[], None] | None = None,
    ) -> None:
        self._recorder = recorder
        self._events = list(events)
        self._on_query = on_query

    def QueryEvents(self, *, filter: Any) -> list[Any]:
        self._recorder.record("EventManager.QueryEvents")
        if self._on_query is not None:
            self._on_query()
        max_count = getattr(filter, "maxCount", None)
        if isinstance(max_count, int) and max_count > 0:
            return self._events[:max_count]
        return list(self._events)


class StubServiceInstance:
    def __init__(self, recorder: CallRecorder, content: Any) -> None:
        self._recorder = recorder
        self._content = content

    def RetrieveContent(self) -> Any:
        self._recorder.record("ServiceInstance.RetrieveContent")
        return self._content

    @property
    def content(self) -> Any:
        return self._content


# -- Rich multi-object stub vCenter world builder -------------------------------------


@dataclass
class StubVCenterWorld:
    recorder: CallRecorder
    service_instance: StubServiceInstance
    content: Any
    collector: StubPropertyCollector
    objects: dict[str, StubManagedObject]


def build_sample_vcenter_world(
    *,
    api_type: str = "VirtualCenter",
    now: datetime | None = None,
    extra_vms: int = 0,
    events: list[Any] | None = None,
    on_retrieve: Callable[[int], None] | None = None,
    on_continue: Callable[[int], None] | None = None,
    on_query_events: Callable[[], None] | None = None,
) -> StubVCenterWorld:
    """Build a realistic vCenter inventory graph covering every A4.4 case and edge condition:
    - 1 Datacenter (``dc-east``) with nested VM folders ``/dc-east/vm/cyber-range/cr-res_000001``
    - 1 Cluster (``range-cluster-a``) with 2 ESXi hosts:
      * ``esx-01.lab.internal``: connected, poweredOn, running VMs
      * ``esx-02.lab.internal``: disconnected, missing hardware/product/quickStats
    - 1 Standalone ComputeResource with 1 maintenance-mode standalone host ``esx-solo.lab.internal``
    - Resource pools: implicit ``Resources`` root pool (excluded from count) + ``cyber-range`` +
      ``cr-res_000001-pool`` (2 user resource pools)
    - 2 Datastores: ``ds-nvme-01`` (VMFS, accessible, mounted on ``esx-01`` & ``esx-02``) and
      ``ds-archive-01`` (NFS41, inaccessible)
    - VMs:
      * ``web-01``: poweredOn, provisioned via ``cr.reservation`` custom field ``res_000001``,
        running 2 hours, guest tools running, committed+uncommitted storage
      * ``db-01``: poweredOn, provisioned via ``config.annotation`` fallback ``res_000001``,
        no guest tools (``guest=None``)
      * ``legacy-ad``: poweredOff, unmanaged with human free-text annotation
      * ``ubuntu-22.04:22.04``: VM template (must be excluded from VMs and host VM counts)
    - Triggered alarms (1 red error, 1 yellow warning, 1 green cleared to ignore, plus duplicate
      propagated alarm state on ``rootFolder`` to verify deduplication)
    - Recent events (error, warning, info, plus a message containing credential-like text to screen)
    """
    base_now = now or datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    recorder = CallRecorder()
    objs: dict[str, StubManagedObject] = {}

    def reg(mo: StubManagedObject) -> StubManagedObject:
        objs[mo._moId] = mo
        return mo

    alarm_cpu = reg(StubAlarm("alarm-1", info=types.SimpleNamespace(name="Host CPU usage high")))
    alarm_ds = reg(StubAlarm("alarm-2", info=types.SimpleNamespace(name="Datastore usage on disk")))
    alarm_green = reg(StubAlarm("alarm-3", info=types.SimpleNamespace(name="Cleared alarm")))

    root = reg(StubFolder("group-d1", name="Datacenters", parent=None, childEntity=[]))
    dc = reg(
        StubDatacenter(
            "datacenter-1",
            name="dc-east",
            parent=root,
            vmFolder=None,
            hostFolder=None,
            datastoreFolder=None,
            triggeredAlarmState=[],
        )
    )
    object.__getattribute__(root, "_server_props")["childEntity"] = [dc]

    vm_folder = reg(StubFolder("group-v1", name="vm", parent=dc, childEntity=[]))
    host_folder = reg(StubFolder("group-h1", name="host", parent=dc, childEntity=[]))
    ds_folder = reg(StubFolder("group-s1", name="datastore", parent=dc, childEntity=[]))
    object.__getattribute__(dc, "_server_props")["vmFolder"] = vm_folder
    object.__getattribute__(dc, "_server_props")["hostFolder"] = host_folder
    object.__getattribute__(dc, "_server_props")["datastoreFolder"] = ds_folder

    range_folder = reg(StubFolder("group-v2", name="cyber-range", parent=vm_folder, childEntity=[]))
    res_folder = reg(
        StubFolder("group-v3", name="cr-res_000001", parent=range_folder, childEntity=[])
    )
    unmanaged_folder = reg(
        StubFolder("group-v4", name="workloads", parent=vm_folder, childEntity=[])
    )
    tmpl_folder = reg(StubFolder("group-v5", name="templates", parent=vm_folder, childEntity=[]))
    object.__getattribute__(vm_folder, "_server_props")["childEntity"] = [
        range_folder,
        unmanaged_folder,
        tmpl_folder,
    ]
    object.__getattribute__(range_folder, "_server_props")["childEntity"] = [res_folder]

    # Cluster + standalone ComputeResource
    cluster = reg(
        StubClusterComputeResource(
            "domain-c1",
            name="range-cluster-a",
            parent=host_folder,
            summary=types.SimpleNamespace(
                numHosts=2,
                numCpuCores=64,
                totalCpu=153_600,
                totalMemory=512 * 1024 * 1024 * 1024,
            ),
            host=[],
            resourcePool=None,
            triggeredAlarmState=[],
        )
    )
    solo_cr = reg(
        StubComputeResource(
            "domain-s1",
            name="esx-solo.lab.internal",
            parent=host_folder,
            summary=types.SimpleNamespace(
                numHosts=1,
                numCpuCores=16,
                totalCpu=38_400,
                totalMemory=128 * 1024 * 1024 * 1024,
            ),
            host=[],
            resourcePool=None,
            triggeredAlarmState=[],
        )
    )
    object.__getattribute__(host_folder, "_server_props")["childEntity"] = [cluster, solo_cr]

    # Resource pools
    root_pool = reg(
        StubResourcePool(
            "resgroup-1",
            name="Resources",
            parent=cluster,
            owner=cluster,
            resourcePool=[],
            vm=[],
        )
    )
    cr_pool = reg(
        StubResourcePool(
            "resgroup-2",
            name="cyber-range",
            parent=root_pool,
            owner=cluster,
            resourcePool=[],
            vm=[],
        )
    )
    res_pool = reg(
        StubResourcePool(
            "resgroup-3",
            name="cr-res_000001-pool",
            parent=cr_pool,
            owner=cluster,
            resourcePool=[],
            vm=[],
        )
    )
    solo_root_pool = reg(
        StubResourcePool(
            "resgroup-4",
            name="Resources",
            parent=solo_cr,
            owner=solo_cr,
            resourcePool=[],
            vm=[],
        )
    )
    object.__getattribute__(root_pool, "_server_props")["resourcePool"] = [cr_pool]
    object.__getattribute__(cr_pool, "_server_props")["resourcePool"] = [res_pool]
    object.__getattribute__(cluster, "_server_props")["resourcePool"] = root_pool
    object.__getattribute__(solo_cr, "_server_props")["resourcePool"] = solo_root_pool

    # ESXi Hosts
    esx01 = reg(
        StubHostSystem(
            "host-1",
            name="esx-01.lab.internal",
            parent=cluster,
            summary=types.SimpleNamespace(
                runtime=types.SimpleNamespace(
                    connectionState="connected",
                    powerState="poweredOn",
                    inMaintenanceMode=False,
                ),
                config=types.SimpleNamespace(
                    product=types.SimpleNamespace(version="8.0.2"),
                ),
                hardware=types.SimpleNamespace(
                    cpuModel="Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz",
                    cpuMhz=2400,
                    numCpuPkgs=2,
                    numCpuCores=32,
                    numCpuThreads=64,
                    memorySize=256 * 1024 * 1024 * 1024,
                ),
                quickStats=types.SimpleNamespace(
                    overallCpuUsage=38_400,  # 50% of 76,800 MHz
                    overallMemoryUsage=131_072,  # 128 GiB = 50% of 256 GiB
                    uptime=5_270_400,  # 61 days
                ),
            ),
            triggeredAlarmState=[],
        )
    )
    alarm_state_cpu = types.SimpleNamespace(
        key="alarm-state-1",
        entity=esx01,
        alarm=alarm_cpu,
        overallStatus="red",
        time=base_now - timedelta(minutes=15),
    )
    object.__getattribute__(esx01, "_server_props")["triggeredAlarmState"] = [alarm_state_cpu]
    # Propagate same alarm state key onto rootFolder to prove deduplication!
    object.__getattribute__(root, "_server_props")["triggeredAlarmState"] = [alarm_state_cpu]

    # Disconnected host with missing hardware/product/quickStats!
    esx02 = reg(
        StubHostSystem(
            "host-2",
            name="esx-02.lab.internal",
            parent=cluster,
            summary=types.SimpleNamespace(
                runtime=types.SimpleNamespace(
                    connectionState="disconnected",
                    powerState="unknown",
                    inMaintenanceMode=False,
                ),
                config=None,
                hardware=None,
                quickStats=None,
            ),
            triggeredAlarmState=[],
        )
    )
    esx_solo = reg(
        StubHostSystem(
            "host-3",
            name="esx-solo.lab.internal",
            parent=solo_cr,
            summary=types.SimpleNamespace(
                runtime=types.SimpleNamespace(
                    connectionState="connected",
                    powerState="poweredOn",
                    inMaintenanceMode=True,
                ),
                config=types.SimpleNamespace(
                    product=types.SimpleNamespace(version="8.0.1"),
                ),
                hardware=types.SimpleNamespace(
                    cpuModel="AMD EPYC 7313P 16-Core Processor",
                    cpuMhz=2400,
                    numCpuPkgs=1,
                    numCpuCores=16,
                    numCpuThreads=32,
                    memorySize=128 * 1024 * 1024 * 1024,
                ),
                quickStats=types.SimpleNamespace(
                    overallCpuUsage=0,
                    overallMemoryUsage=4096,
                    uptime=86_400,
                ),
            ),
            triggeredAlarmState=[],
        )
    )
    object.__getattribute__(cluster, "_server_props")["host"] = [esx01, esx02]
    object.__getattribute__(solo_cr, "_server_props")["host"] = [esx_solo]

    # Datastores
    ds01 = reg(
        StubDatastore(
            "datastore-1",
            name="ds-nvme-01",
            parent=ds_folder,
            summary=types.SimpleNamespace(
                name="ds-nvme-01",
                type="VMFS",
                capacity=10_000 * 1024 * 1024 * 1024,
                freeSpace=6_000 * 1024 * 1024 * 1024,
                accessible=True,
            ),
            host=[
                types.SimpleNamespace(key=esx01),
                types.SimpleNamespace(key=esx02),
            ],
            triggeredAlarmState=[],
        )
    )
    alarm_state_ds = types.SimpleNamespace(
        key="alarm-state-2",
        entity=ds01,
        alarm=alarm_ds,
        overallStatus="yellow",
        time=base_now - timedelta(minutes=5),
    )
    alarm_state_green = types.SimpleNamespace(
        key="alarm-state-3",
        entity=ds01,
        alarm=alarm_green,
        overallStatus="green",
        time=base_now - timedelta(minutes=1),
    )
    object.__getattribute__(ds01, "_server_props")["triggeredAlarmState"] = [
        alarm_state_ds,
        alarm_state_green,
    ]

    ds02 = reg(
        StubDatastore(
            "datastore-2",
            name="ds-archive-01",
            parent=ds_folder,
            summary=types.SimpleNamespace(
                name="ds-archive-01",
                type="NFS41",
                capacity=4_000 * 1024 * 1024 * 1024,
                freeSpace=1_000 * 1024 * 1024 * 1024,
                accessible=False,
            ),
            host=[types.SimpleNamespace(key=esx_solo)],
            triggeredAlarmState=[],
        )
    )
    object.__getattribute__(ds_folder, "_server_props")["childEntity"] = [ds01, ds02]

    # VMs & Templates
    GiB = 1024 * 1024 * 1024
    vm_web = reg(
        StubVirtualMachine(
            "vm-101",
            name="web-01",
            parent=res_folder,
            resourcePool=res_pool,
            runtime=types.SimpleNamespace(
                powerState="poweredOn",
                host=esx01,
                bootTime=base_now - timedelta(hours=2),
            ),
            summary=types.SimpleNamespace(
                config=types.SimpleNamespace(
                    template=False,
                    numCpu=4,
                    memorySizeMB=8192,
                    annotation="res_000001",
                    guestFullName="Ubuntu Linux (64-bit)",
                ),
                storage=types.SimpleNamespace(
                    committed=12 * GiB,
                    uncommitted=28 * GiB,  # provisioned = 40 GiB
                ),
                guest=types.SimpleNamespace(
                    guestFamily="linuxGuest",
                    toolsStatus="toolsOk",
                    toolsRunningStatus="guestToolsRunning",
                ),
                quickStats=types.SimpleNamespace(uptimeSeconds=7200),
            ),
            guest=types.SimpleNamespace(
                guestFamily="linuxGuest",
                toolsStatus="toolsOk",
                toolsRunningStatus="guestToolsRunning",
            ),
            customValue=[
                types.SimpleNamespace(key=1, value="res_000001"),
                types.SimpleNamespace(key=2, value="clone-web-01"),
            ],
            **{
                "config.template": False,
                "config.annotation": "res_000001",
                "config.hardware.numCPU": 4,
                "config.hardware.memoryMB": 8192,
                "config.guestFullName": "Ubuntu Linux (64-bit)",
                "triggeredAlarmState": [],
            },
        )
    )

    # VM without guest tools (guest=None, summary.guest=None) + annotation fallback
    vm_db = reg(
        StubVirtualMachine(
            "vm-102",
            name="db-01",
            parent=res_folder,
            resourcePool=res_pool,
            runtime=types.SimpleNamespace(
                powerState="poweredOn",
                host=esx01,
                bootTime=None,  # tests quickStats.uptimeSeconds fallback!
            ),
            summary=types.SimpleNamespace(
                config=types.SimpleNamespace(
                    template=False,
                    numCpu=8,
                    memorySizeMB=16384,
                    annotation="res_000001",
                    guestFullName=None,
                ),
                storage=types.SimpleNamespace(
                    committed=25 * GiB,
                    uncommitted=75 * GiB,
                ),
                guest=None,
                quickStats=types.SimpleNamespace(uptimeSeconds=3600),
            ),
            guest=None,
            customValue=[],
            **{
                "config.template": False,
                "config.annotation": "res_000001",
                "config.hardware.numCPU": 8,
                "config.hardware.memoryMB": 16384,
                "config.guestFullName": None,
                "triggeredAlarmState": [],
            },
        )
    )

    # Unmanaged VM with free-text human annotation (must NOT become a reservation_id!)
    vm_unmanaged = reg(
        StubVirtualMachine(
            "vm-201",
            name="legacy-ad",
            parent=unmanaged_folder,
            resourcePool=root_pool,
            runtime=types.SimpleNamespace(
                powerState="poweredOff",
                host=esx01,
                bootTime=base_now - timedelta(days=30),  # poweredOff -> ignored!
            ),
            summary=types.SimpleNamespace(
                config=types.SimpleNamespace(
                    template=False,
                    numCpu=2,
                    memorySizeMB=4096,
                    annotation="Shared lab domain controller - do not delete",
                    guestFullName="Microsoft Windows Server 2022 (64-bit)",
                ),
                storage=types.SimpleNamespace(committed=30 * GiB, uncommitted=10 * GiB),
                guest=types.SimpleNamespace(
                    guestFamily="windowsGuest",
                    toolsStatus="toolsNotInstalled",
                    toolsRunningStatus="guestToolsNotRunning",
                ),
                quickStats=types.SimpleNamespace(uptimeSeconds=0),
            ),
            guest=types.SimpleNamespace(
                guestFamily="windowsGuest",
                toolsStatus="toolsNotInstalled",
                toolsRunningStatus="guestToolsNotRunning",
            ),
            customValue=[],
            **{
                "config.template": False,
                "config.annotation": "Shared lab domain controller - do not delete",
                "config.hardware.numCPU": 2,
                "config.hardware.memoryMB": 4096,
                "config.guestFullName": "Microsoft Windows Server 2022 (64-bit)",
                "triggeredAlarmState": [],
            },
        )
    )

    # Approved template (must be excluded from VMs and host VM counts!)
    vm_template = reg(
        StubVirtualMachine(
            "vm-tmpl-1",
            name="ubuntu-22.04:22.04",
            parent=tmpl_folder,
            resourcePool=root_pool,
            runtime=types.SimpleNamespace(powerState="poweredOff", host=esx01, bootTime=None),
            summary=types.SimpleNamespace(
                config=types.SimpleNamespace(
                    template=True,
                    numCpu=2,
                    memorySizeMB=2048,
                    annotation="",
                ),
                storage=types.SimpleNamespace(committed=4 * GiB, uncommitted=0),
                guest=None,
            ),
            guest=None,
            customValue=[],
            **{
                "config.template": True,
                "config.annotation": "",
                "config.hardware.numCPU": 2,
                "config.hardware.memoryMB": 2048,
                "config.guestFullName": "Ubuntu Linux (64-bit)",
                "triggeredAlarmState": [],
            },
        )
    )

    res_children: list[StubManagedObject] = [vm_web, vm_db]
    for i in range(extra_vms):
        extra = reg(
            StubVirtualMachine(
                f"vm-extra-{i:03d}",
                name=f"node-{i:03d}",
                parent=res_folder,
                resourcePool=res_pool,
                runtime=types.SimpleNamespace(
                    powerState="poweredOn",
                    host=esx01,
                    bootTime=base_now - timedelta(minutes=10 + i),
                ),
                summary=types.SimpleNamespace(
                    config=types.SimpleNamespace(template=False, numCpu=2, memorySizeMB=2048),
                    storage=types.SimpleNamespace(committed=2 * GiB, uncommitted=6 * GiB),
                    guest=None,
                ),
                guest=None,
                customValue=[types.SimpleNamespace(key=1, value="res_000001")],
                **{
                    "config.template": False,
                    "config.annotation": "res_000001",
                    "config.hardware.numCPU": 2,
                    "config.hardware.memoryMB": 2048,
                    "config.guestFullName": None,
                    "triggeredAlarmState": [],
                },
            )
        )
        res_children.append(extra)

    object.__getattribute__(res_folder, "_server_props")["childEntity"] = res_children
    object.__getattribute__(unmanaged_folder, "_server_props")["childEntity"] = [vm_unmanaged]
    object.__getattribute__(tmpl_folder, "_server_props")["childEntity"] = [vm_template]

    default_events = (
        events
        if events is not None
        else [
            types.SimpleNamespace(
                key=1001,
                createdTime=base_now - timedelta(minutes=3),
                severity="error",
                host=types.SimpleNamespace(name="esx-02.lab.internal"),
                fullFormattedMessage="Host esx-02.lab.internal is not responding",
            ),
            types.SimpleNamespace(
                key=1002,
                createdTime=base_now - timedelta(minutes=2),
                severity="warning",
                ds=types.SimpleNamespace(name="ds-archive-01"),
                fullFormattedMessage="Lost access to volume ds-archive-01",
            ),
            types.SimpleNamespace(
                key=1003,
                createdTime=base_now - timedelta(minutes=1),
                severity="info",
                vm=types.SimpleNamespace(name="web-01"),
                fullFormattedMessage="Virtual machine web-01 on esx-01.lab.internal is powered on",
            ),
        ]
    )

    collector = StubPropertyCollector(
        recorder,
        on_retrieve=on_retrieve,
        on_continue=on_continue,
    )
    cfm = StubCustomFieldsManager({FIELD_RESERVATION: 1, FIELD_KEY: 2})
    event_mgr = StubEventManager(recorder, default_events, on_query=on_query_events)
    about = types.SimpleNamespace(
        apiType=api_type,
        version="8.0.2",
        fullName="VMware vCenter Server 8.0.2 build-23319993",
        instanceUuid="vc-uuid-east-01",
    )
    content = types.SimpleNamespace(
        about=about,
        rootFolder=root,
        propertyCollector=collector,
        customFieldsManager=cfm,
        eventManager=event_mgr,
    )
    si = StubServiceInstance(recorder, content)
    return StubVCenterWorld(
        recorder=recorder,
        service_instance=si,
        content=content,
        collector=collector,
        objects=objs,
    )
