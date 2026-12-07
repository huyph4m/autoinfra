"""Stub-pyVmomi call shapes for the operations the IaC path added to the real client:
suspend, console reference, tagging, foreign-object reporting, and the VLAN and plane the
read-back verification reads. Nothing here contacts a vCenter."""

from __future__ import annotations

import types
from typing import Any

import pytest

pytest.importorskip("pyVmomi")
from pyVmomi import vim

from cyberrange.adapters import ProviderResource
from cyberrange.domain import InvariantViolationError
from cyberrange.providers.esxi.pyvmomi_client import (
    FIELD_KEY,
    FIELD_REQUEST_HASH,
    FIELD_RESERVATION,
    AboutInfo,
    PyVmomiClient,
    _Bound,
    _plane_of,
    _portgroup_vlan,
)
from cyberrange.providers.esxi.testing import esxi_config

RES = "res_000001"
KEYS = {FIELD_RESERVATION: 1, FIELD_KEY: 2, FIELD_REQUEST_HASH: 3}


class _CV:
    def __init__(self, key: int, value: str) -> None:
        self.key, self.value = key, value


class _CFM:
    def __init__(self) -> None:
        self.field = [types.SimpleNamespace(key=k, name=n) for n, k in KEYS.items()]

    def SetField(self, *, entity: Any, key: int, value: str) -> None:
        entity.customValue.append(_CV(key, value))


class _MO:
    def __init__(self, moid: str, name: str, owner: str | None = None, **extra: Any) -> None:
        self._moId, self.name = moid, name
        self.customValue = [_CV(KEYS[FIELD_RESERVATION], owner)] if owner else []
        self.runtime = types.SimpleNamespace(powerState="poweredOn")
        self.tasks: list[str] = []
        self.config = extra.pop("config", None)
        self.__dict__.update(extra)

    def SuspendVM_Task(self) -> str:
        self.tasks.append("SuspendVM_Task")
        return "task"

    def PowerOnVM_Task(self) -> str:
        self.tasks.append("PowerOnVM_Task")
        return "task"


class _View:
    def __init__(self, items: list[Any]) -> None:
        self.view = items

    def Destroy(self) -> None:
        pass


def _pg(moid: str, name: str, vlan: int | None, owner: str | None = None, plane: str = ""):
    spec = types.SimpleNamespace(vlan=types.SimpleNamespace(vlanId=vlan))
    description = f"plane={plane}" if plane else ""
    config = types.SimpleNamespace(defaultPortConfig=spec, description=description)
    return _MO(moid, name, owner, config=config)


def _client(vms: list[Any], portgroups: list[Any]) -> PyVmomiClient:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    folder = object()
    content = types.SimpleNamespace(
        customFieldsManager=_CFM(),
        viewManager=types.SimpleNamespace(CreateContainerView=lambda *_a: _View(vms)),
    )
    dvs = types.SimpleNamespace(
        _moId="dvs-1", name="vds-range", portgroup=portgroups, uuid="u", config=None
    )
    client._bound = _Bound(
        content=content,
        about=AboutInfo(api_type="VirtualCenter", version="8", instance_uuid="vc-uuid"),
        dvs=dvs,
        range_folder=folder,
        range_pool=object(),
    )
    client.wait_for_task = lambda task, timeout: task  # type: ignore[method-assign]
    return client


def test_suspend_issues_suspend_and_resume_powers_on() -> None:
    vm = _MO("vm-1", "web", RES)
    client = _client([vm], [])
    client._lookup = lambda moid, kind: vm  # type: ignore[method-assign]
    client._read_vm = lambda entity: None  # type: ignore[method-assign,assignment]
    client.set_power("vm-1", running=False, power="suspended")
    client.set_power("vm-1", running=True, power="on")
    assert vm.tasks == ["SuspendVM_Task", "PowerOnVM_Task"]


def test_console_reference_names_the_vcenter_instance_and_the_machine() -> None:
    client = _client([], [])
    vm = ProviderResource.parse(
        {"id": "vm-7", "kind": "vm", "name": "web", "provider": "esxi", "site": "lab-east"}
    )
    assert client.console_reference(vm) == "vsphere-console://vc-uuid/vm-7"


def test_tagging_refuses_another_reservation_and_unsupported_kinds() -> None:
    owned = _MO("vm-1", "web", "res_000002")
    client = _client([owned], [])
    client._lookup = lambda moid, kind: owned  # type: ignore[method-assign]
    vm = ProviderResource.parse(
        {"id": "vm-1", "kind": "vm", "name": "web", "provider": "esxi", "site": "lab-east"}
    )
    with pytest.raises(InvariantViolationError) as foreign:
        client.tag_object(vm, reservation_id=RES, tenant=None, key="k")
    assert foreign.value.code == "tag_foreign_object"
    assert [cv.value for cv in owned.customValue] == ["res_000002"]  # untouched
    folder = ProviderResource.parse(
        {"id": "g-1", "kind": "folder", "name": "f", "provider": "esxi", "site": "lab-east"}
    )
    with pytest.raises(InvariantViolationError) as kind:
        client.tag_object(folder, reservation_id=RES, tenant=None, key="k")
    assert kind.value.code == "tag_kind_unsupported"


def test_foreign_objects_lists_untagged_machines_and_in_range_port_groups_only() -> None:
    low, high = esxi_config().distributed_switch.range_vlans[0].first, 5000
    client = _client(
        [_MO("vm-1", "mine", RES), _MO("vm-2", "someone-elses")],
        [
            _pg("pg-1", "cr-res_000001-lan", low, RES),
            _pg("pg-2", "stray-in-range", low + 1),
            _pg("pg-3", "stray-outside", high),
            _pg("pg-4", "trunk", None),
        ],
    )
    found = client.foreign_objects()
    assert [(r.kind, r.id) for r in found] == [("portgroup", "pg-2"), ("vm", "vm-2")]
    assert all(r.reservation_id is None for r in found)


def test_port_group_vlan_and_plane_are_read_from_the_config() -> None:
    assert _portgroup_vlan(_pg("pg", "n", 2001)) == 2001
    assert _portgroup_vlan(_pg("pg", "n", None)) is None
    assert _portgroup_vlan(_MO("pg", "n")) is None
    assert _plane_of(_pg("pg", "n", 1, plane="lab_data").config) == "lab_data"
    assert _plane_of(_pg("pg", "n", 1).config) is None
    assert vim.dvs.DistributedVirtualPortgroup is not None
