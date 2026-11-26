"""Stub-pyVmomi call-shape tests for the real PyVmomiClient's reworked paths:
inventory of every kind (B1), per-kind destroy (B2), datastore placement (B3),
named-snapshot revert (N2), and the remaining mutating builders + wait_for_task (N3).

Nothing here contacts a real vCenter; `pyVmomi` is imported only for its vim types so the
specs the client builds are the real ones.
"""

from __future__ import annotations

import types
from typing import Any

import pytest

pytest.importorskip("pyVmomi")
from pyVmomi import vim

from cyberrange.adapters import (
    AdapterFailedError,
    AdapterTimeoutError,
    ProviderResource,
)
from cyberrange.domain import InvariantViolationError
from cyberrange.providers.esxi.pyvmomi_client import (
    FIELD_KEY,
    FIELD_REQUEST_HASH,
    FIELD_RESERVATION,
    FIELD_TEMPLATE,
    AboutInfo,
    PyVmomiClient,
    _Bound,
    _encode_tag,
)
from cyberrange.providers.esxi.telemetry import is_collector_template
from cyberrange.providers.esxi.testing import esxi_config

RES = "res_000001"
RH = "sha256:" + "0" * 64


# -- stub managed objects ------------------------------------------------------------


class _Field:
    def __init__(self, key: int, name: str) -> None:
        self.key = key
        self.name = name


class _CV:
    def __init__(self, key: int, value: str) -> None:
        self.key = key
        self.value = value


_FIELD_KEYS = {FIELD_RESERVATION: 1, FIELD_KEY: 2, FIELD_REQUEST_HASH: 3, FIELD_TEMPLATE: 4}


def _custom_values(
    reservation: str | None = None, key: str | None = None, template: str | None = None
) -> list[_CV]:
    out: list[_CV] = []
    if reservation is not None:
        out.append(_CV(_FIELD_KEYS[FIELD_RESERVATION], reservation))
    if key is not None:
        out.append(_CV(_FIELD_KEYS[FIELD_KEY], key))
    if template is not None:
        out.append(_CV(_FIELD_KEYS[FIELD_TEMPLATE], template))
    return out


class _CFM:
    def __init__(self) -> None:
        self.field = [_Field(k, n) for n, k in _FIELD_KEYS.items()]
        self.set_calls: list[tuple[int, str]] = []

    def SetField(self, *, entity: Any, key: int, value: str) -> None:
        entity.customValue.append(_CV(key, value))
        self.set_calls.append((key, value))

    def AddCustomFieldDef(self, *, name: str) -> _Field:
        return _Field(99, name)


class _MO:
    """A recording managed object: any ``*_Task`` call is logged."""

    def __init__(self, moid: str, name: str = "x", *, powered: bool = False) -> None:
        self._moId = moid
        self.name = name
        self.customValue: list[_CV] = []
        self.runtime = types.SimpleNamespace(powerState="poweredOn" if powered else "poweredOff")
        self.task_calls: list[Any] = []

    def Destroy_Task(self) -> str:
        self.task_calls.append("Destroy_Task")
        return "task"

    def PowerOffVM_Task(self) -> str:
        self.task_calls.append("PowerOffVM_Task")
        return "task"

    def PowerOnVM_Task(self) -> str:
        self.task_calls.append("PowerOnVM_Task")
        return "task"

    def ReconfigVM_Task(self, *, spec: Any) -> str:
        self.task_calls.append(("ReconfigVM_Task", spec))
        return "task"

    def RemoveSnapshot_Task(self, *, removeChildren: bool) -> str:
        self.task_calls.append(("RemoveSnapshot_Task", removeChildren))
        return "task"

    def RevertToSnapshot_Task(self) -> str:
        self.task_calls.append("RevertToSnapshot_Task")
        return "task"

    def CreateSnapshot_Task(self, **kw: Any) -> _MO:
        self.task_calls.append(("CreateSnapshot_Task", kw))
        return _MO("snapshot-new", kw.get("name", "snap"))


class _SnapNode:
    def __init__(self, name: str, moid: str, description: str) -> None:
        self.name = name
        self.snapshot = _MO(moid, name)
        self.description = description
        self.childSnapshotList: list[_SnapNode] = []


class _View:
    def __init__(self, items: list[Any]) -> None:
        self.view = items

    def Destroy(self) -> None:
        pass


class _ViewManager:
    def __init__(self, table: dict[tuple[int, Any], list[Any]]) -> None:
        self._table = table

    def CreateContainerView(self, container: Any, types_: list[Any], recursive: bool) -> _View:
        items: list[Any] = []
        for t in types_:
            items += self._table.get((id(container), t), [])
        return _View(items)


class _SearchIndex:
    def __init__(self, paths: dict[str, Any]) -> None:
        self._paths = paths

    def FindByInventoryPath(self, path: str) -> Any:
        return self._paths.get(path)


class _Dvs:
    def __init__(self) -> None:
        self._moId = "dvs-1"
        self.name = "vds-range"
        self.uuid = "dvs-uuid"
        self.portgroup: list[Any] = []
        self.config = types.SimpleNamespace(vspanSession=[], uplinkPortgroup=[], configVersion="7")
        self.reconfig_specs: list[Any] = []

    def ReconfigureDvs_Task(self, *, spec: Any) -> str:
        self.reconfig_specs.append(spec)
        return "task"


def _bound_client() -> tuple[PyVmomiClient, _CFM, _Dvs, Any, Any]:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    cfm = _CFM()
    dvs = _Dvs()
    range_folder = object()
    range_pool = object()
    content = types.SimpleNamespace(
        customFieldsManager=cfm,
        viewManager=_ViewManager({}),
        searchIndex=_SearchIndex({}),
        rootFolder=object(),
    )
    client._bound = _Bound(
        content=content,
        about=AboutInfo(api_type="VirtualCenter", version="8", instance_uuid="s"),
        dvs=dvs,
        range_folder=range_folder,
        range_pool=range_pool,
    )
    client.wait_for_task = lambda task, timeout: task  # type: ignore[method-assign]
    return client, cfm, dvs, range_folder, range_pool


# -- B1: inventory enumerates every kind --------------------------------------------


def test_inventory_lists_every_kind_with_ownership() -> None:
    client, _cfm, dvs, range_folder, range_pool = _bound_client()
    content = client._bound.content  # type: ignore[union-attr]

    vm = _MO("vm-1", "web")
    vm.customValue = _custom_values(RES, "k.web")
    vm.snapshot = types.SimpleNamespace(
        rootSnapshotList=[_SnapNode("web@base", "snapshot-1", _encode_tag(RES, "k.snap"))]
    )
    vm.config = types.SimpleNamespace(template=False)

    res_folder = _MO("group-res", "cr-res_000001")
    res_folder.customValue = _custom_values(RES, "k.folder")
    res_pool = _MO("resgroup-res", "cr-res_000001-pool")
    res_pool.customValue = _custom_values(RES, "k.pool")

    pg = _MO("dvportgroup-5", "cr-res_000001-lan")
    pg.customValue = _custom_values(RES, "k.lan")
    dvs.portgroup = [pg, _MO("dvportgroup-other", "unrelated-pg")]
    dvs.config.vspanSession = [
        types.SimpleNamespace(
            name="cr-res_000001-tap", key="vk-1", description=_encode_tag(RES, "k.tap")
        )
    ]
    dvs.config.uplinkPortgroup = [_MO("dvportgroup-uplink", "vds-range-uplinks")]

    template = _MO("vm-tmpl", "ubuntu-22.04:22.04")
    template.config = types.SimpleNamespace(template=True)
    template_folder = object()

    content.viewManager = _ViewManager(
        {
            (id(range_folder), vim.VirtualMachine): [vm],
            (id(range_folder), vim.Folder): [res_folder],
            (id(range_pool), vim.ResourcePool): [res_pool],
            (id(template_folder), vim.VirtualMachine): [template],
        }
    )
    content.searchIndex = _SearchIndex(
        {loc.folder: template_folder for loc in client.config.template_locations}
    )

    rows = client.inventory()
    by_kind: dict[str, list[ProviderResource]] = {}
    for r in rows:
        by_kind.setdefault(r.kind, []).append(r)
    assert set(by_kind) == {
        "vm",
        "snapshot",
        "folder",
        "resource_pool",
        "portgroup",
        "mirror_session",
        "vds",
        "uplink_portgroup",
        "template",
    }
    # Ownership and key recovery.
    assert by_kind["vm"][0].reservation_id == RES and by_kind["vm"][0].idempotency_key == "k.web"
    assert by_kind["snapshot"][0].idempotency_key == "k.snap"
    assert by_kind["mirror_session"][0].reservation_id == RES
    assert by_kind["mirror_session"][0].idempotency_key == "k.tap"
    # The unrelated port group (no cr- prefix) is not listed.
    assert all(r.name != "unrelated-pg" for r in rows)
    # Shared objects are unowned and carry only identity.
    assert by_kind["vds"][0].reservation_id is None
    assert by_kind["template"][0].reservation_id is None

    # Filtering by reservation drops the shared/unowned rows.
    owned = client.inventory(RES)
    assert owned and all(r.reservation_id == RES for r in owned)
    assert not any(r.kind in {"vds", "uplink_portgroup", "template"} for r in owned)


# -- B2: destroy dispatches by kind --------------------------------------------------


def _resource(kind: str, moid: str, name: str, **attrs: Any) -> ProviderResource:
    data: dict[str, Any] = {
        "id": moid,
        "kind": kind,
        "name": name,
        "provider": "esxi",
        "site": "lab-east",
        "reservation_id": RES,
    }
    if "parent_id" in attrs:
        data["parent_id"] = attrs.pop("parent_id")
    if attrs:
        data["attributes"] = attrs
    return ProviderResource.parse(data)


def test_destroy_vm_powers_off_then_destroys() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "web", powered=True)
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client.destroy(_resource("vm", "vm-1", "web"))
    assert vm.task_calls == ["PowerOffVM_Task", "Destroy_Task"]


def test_destroy_snapshot_uses_remove_snapshot_without_children() -> None:
    client, *_ = _bound_client()
    snap = _MO("snapshot-1", "web@base")
    client._snapshot_mo = lambda resource: snap  # type: ignore[method-assign]
    client.destroy(_resource("snapshot", "snapshot-1", "web@base", parent_id="vm-1"))
    assert snap.task_calls == [("RemoveSnapshot_Task", False)]


def test_destroy_portgroup_destroys_the_dvportgroup() -> None:
    client, *_ = _bound_client()
    pg = _MO("dvportgroup-5", "cr-res_000001-lan")
    client._lookup = lambda moid, kind: pg  # type: ignore[method-assign]
    client.destroy(_resource("portgroup", "dvportgroup-5", "cr-res_000001-lan"))
    assert pg.task_calls == ["Destroy_Task"]


def test_destroy_mirror_session_removes_only_that_vspan_session() -> None:
    client, _cfm, dvs, *_ = _bound_client()
    dvs.config.vspanSession = [
        types.SimpleNamespace(name="cr-res_000001-tap", key="vk-1", description=""),
        types.SimpleNamespace(name="cr-res_000001-other", key="vk-2", description=""),
    ]
    client.destroy(_resource("mirror_session", "vspan-vk-1", "cr-res_000001-tap"))
    assert len(dvs.reconfig_specs) == 1
    spec = dvs.reconfig_specs[0]
    assert spec.configVersion == "7"
    assert len(spec.vspanConfigSpec) == 1
    entry = spec.vspanConfigSpec[0]
    assert entry.operation == vim.ConfigSpecOperation.remove
    assert entry.vspanSession.key == "vk-1"


def test_destroy_port_binding_removes_the_matching_nic() -> None:
    client, *_ = _bound_client()
    nic = vim.vm.device.VirtualVmxnet3(
        backing=vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo(
            port=vim.dvs.PortConnection(portgroupKey="dvportgroup-5")
        )
    )
    vm = _MO("vm-1", "web")
    vm.config = types.SimpleNamespace(hardware=types.SimpleNamespace(device=[nic]))
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client.destroy(
        _resource(
            "port_binding", "vm-1:web:eth0", "web:eth0", parent_id="vm-1", portgroup="dvportgroup-5"
        )
    )
    assert len(vm.task_calls) == 1
    label, spec = vm.task_calls[0]
    assert label == "ReconfigVM_Task"
    assert spec.deviceChange[0].operation == vim.vm.device.VirtualDeviceSpec.Operation.remove


def test_destroy_folder_and_resource_pool_use_destroy_task() -> None:
    for kind, moid in (("folder", "group-res"), ("resource_pool", "resgroup-res")):
        client, *_ = _bound_client()
        obj = _MO(moid, "cr-res_000001")
        client._lookup = lambda m, k, obj=obj: obj  # type: ignore[method-assign]
        client.destroy(_resource(kind, moid, "cr-res_000001"))
        assert obj.task_calls == ["Destroy_Task"]


def test_destroy_refuses_a_shared_kind() -> None:
    client, *_ = _bound_client()
    for kind in ("vds", "uplink_portgroup", "template"):
        with pytest.raises(InvariantViolationError) as exc:
            client.destroy(_resource(kind, "shared-1", "vds-range"))
        assert exc.value.code == "destroy_shared_object"


# -- B3: datastore placement ---------------------------------------------------------


def test_clone_places_the_vm_on_the_chosen_datastore() -> None:
    client, _cfm, *_ = _bound_client()

    class _CloneRec:
        def __init__(self) -> None:
            self.spec: Any = None

        def CloneVM_Task(self, *, folder: Any, name: str, spec: Any) -> _MO:
            self.spec = spec
            return _MO("vm-new", name)

    template_mo = _CloneRec()
    pool_mo = vim.ResourcePool("resgroup-1", None)
    folder_mo = vim.Folder("group-1", None)
    datastore_mo = vim.Datastore("datastore-9", None)
    client._object_by_moid = lambda moid, kind: {  # type: ignore[method-assign]
        "vm-template": template_mo,
        "resgroup-1": pool_mo,
        "group-1": folder_mo,
    }[moid]
    client._find_datastore = lambda name: datastore_mo  # type: ignore[method-assign]
    client._set_tags = lambda entity, **kw: None  # type: ignore[method-assign]

    template = _resource("template", "vm-template", "ubuntu-22.04:22.04")
    row = client.clone_vm(
        name="web",
        template=template,
        folder="group-1",
        resource_pool="resgroup-1",
        reservation_id=RES,
        tenant="tenant-a",
        key="k.web",
        request_hash=RH,
        attributes={"cpu": 2},
        datastore="ds-range-01",
        cluster="range-cluster-a",
    )
    assert template_mo.spec.location.datastore is datastore_mo
    assert template_mo.spec.location.pool is pool_mo
    assert row.attributes["datastore"] == "ds-range-01"
    assert row.attributes["cluster"] == "range-cluster-a"


# -- N2: revert uses the named snapshot ----------------------------------------------


def test_revert_reverts_to_the_named_snapshot_not_the_current() -> None:
    client, *_ = _bound_client()
    base = _MO("snapshot-base", "web@base")
    other = _MO("snapshot-other", "web@other")
    vm = _MO("vm-1", "web")
    vm.customValue = _custom_values(RES, "k.web")
    vm.snapshot = types.SimpleNamespace(
        currentSnapshot=other.snapshot if False else other,
        rootSnapshotList=[
            types.SimpleNamespace(name="web@base", snapshot=base, childSnapshotList=[]),
            types.SimpleNamespace(name="web@other", snapshot=other, childSnapshotList=[]),
        ],
    )
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    snap = _resource("snapshot", "snapshot-base", "web@base", parent_id="vm-1")
    client.revert_vm(_resource("vm", "vm-1", "web"), snap, {"running": False})
    assert base.task_calls == ["RevertToSnapshot_Task"]
    assert other.task_calls == []


# -- N3: the remaining mutating builders + wait_for_task -----------------------------


def test_power_builds_power_tasks() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "web")
    vm.customValue = _custom_values(RES, "k")
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client.set_power("vm-1", running=True, power="on")
    client.set_power("vm-1", running=False, power="off")
    assert vm.task_calls == ["PowerOnVM_Task", "PowerOffVM_Task"]


def test_reconfigure_sets_cpu_and_memory() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "web")
    vm.customValue = _custom_values(RES, "k")
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client.reconfigure_vm("vm-1", attributes={"cpu": 4, "memory_mb": 4096})
    label, spec = vm.task_calls[0]
    assert label == "ReconfigVM_Task"
    assert spec.numCPUs == 4 and spec.memoryMB == 4096


def test_snapshot_tags_the_description_with_reservation_and_key() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "web")
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client.create_snapshot(
        vm=_resource("vm", "vm-1", "web"),
        name="web@base",
        reservation_id=RES,
        tenant="t",
        key="k.snap",
        request_hash=RH,
        attributes={"snapshot": "base"},
    )
    label, kw = vm.task_calls[0]
    assert label == "CreateSnapshot_Task"
    assert kw["description"] == _encode_tag(RES, "k.snap")
    assert kw["memory"] is False


def test_bind_nic_adds_a_distributed_backed_device() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "web")
    pg = types.SimpleNamespace(_moId="dvportgroup-5", key="pg-key")
    lookups = {"vm-1": vm, "dvportgroup-5": pg}
    client._lookup = lambda moid, kind: lookups[moid]  # type: ignore[method-assign]
    client.bind_nic(
        name="web:eth0",
        vm=_resource("vm", "vm-1", "web"),
        portgroup=_resource("portgroup", "dvportgroup-5", "cr-res_000001-lan"),
        reservation_id=RES,
        tenant="t",
        key="k.bind",
        request_hash=RH,
        attributes={"port": "eth0"},
    )
    label, spec = vm.task_calls[0]
    assert label == "ReconfigVM_Task"
    change = spec.deviceChange[0]
    assert change.operation == vim.vm.device.VirtualDeviceSpec.Operation.add
    assert change.device.backing.port.portgroupKey == "pg-key"


def test_create_mirror_session_adds_a_scoped_vspan_session() -> None:
    client, _cfm, dvs, *_ = _bound_client()
    client.create_mirror_session(
        name="cr-res_000001-tap",
        source=_resource("portgroup", "dvportgroup-5", "cr-res_000001-lan"),
        destination=_resource("vm", "vm-ids", "ids"),
        reservation_id=RES,
        tenant="t",
        key="k.tap",
        request_hash=RH,
        attributes={"mode": "session"},
    )
    assert len(dvs.reconfig_specs) == 1
    spec = dvs.reconfig_specs[0]
    assert spec.configVersion == "7"
    entry = spec.vspanConfigSpec[0]
    assert entry.operation == vim.ConfigSpecOperation.add
    assert entry.vspanSession.description == _encode_tag(RES, "k.tap")


def test_wait_for_task_maps_error_and_timeout() -> None:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    error_task = types.SimpleNamespace(
        info=types.SimpleNamespace(
            state=vim.TaskInfo.State.error, error=RuntimeError("boom"), result=None
        )
    )
    with pytest.raises(AdapterFailedError):
        client.wait_for_task(error_task, None)

    running_task = types.SimpleNamespace(
        info=types.SimpleNamespace(state=vim.TaskInfo.State.running, error=None, result=None)
    )
    with pytest.raises(AdapterTimeoutError):
        client.wait_for_task(running_task, 0)

    ok_task = types.SimpleNamespace(
        info=types.SimpleNamespace(state=vim.TaskInfo.State.success, error=None, result="done")
    )
    assert client.wait_for_task(ok_task, None) == "done"


# -- T21: the clone source template is ownership metadata ---------------------------


def test_set_tags_writes_the_template_next_to_the_reservation_tag() -> None:
    client, cfm, *_ = _bound_client()
    vm = _MO("vm-1", "collector")
    client._set_tags(
        vm,
        reservation_id=RES,
        key="k",
        request_hash="sha256:" + "0" * 64,
        template="evidence-collector:1.0",
    )
    assert (_FIELD_KEYS[FIELD_RESERVATION], RES) in cfm.set_calls
    assert (_FIELD_KEYS[FIELD_TEMPLATE], "evidence-collector:1.0") in cfm.set_calls


def test_read_vm_round_trips_the_template() -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "collector")
    vm.customValue = _custom_values(RES, "k", "evidence-collector:1.0")
    row = client._read_vm(vm)
    assert row.reservation_id == RES
    assert row.attributes["template"] == "evidence-collector:1.0"
    assert row.attributes["annotation"] == RES


@pytest.mark.parametrize("mangled", [None, "", "evidence collector; rm", "x" * 300, "-bad"])
def test_missing_or_mangled_template_record_is_dropped_and_not_a_collector(
    mangled: str | None,
) -> None:
    client, *_ = _bound_client()
    vm = _MO("vm-1", "collector")
    vm.customValue = _custom_values(RES, "k", mangled)
    row = client._read_vm(vm)
    assert "template" not in row.attributes
    assert not is_collector_template(row.attributes.get("template"))


@pytest.mark.parametrize(
    "value", ["evidence-collector-evil", "Evidence-Collector", "x:evidence-collector", 7, None]
)
def test_only_the_approved_collector_template_names_are_collectors(value: object) -> None:
    assert not is_collector_template(value)
