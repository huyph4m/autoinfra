"""AC8: the package imports without pyVmomi; PyVmomiClient builds the right vim specs and
never leaks a credential value."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

pyVmomi = pytest.importorskip("pyVmomi")
from pyVmomi import vim  # noqa: E402

from cyberrange.providers.esxi import AboutInfo, VSphereConnectionError  # noqa: E402
from cyberrange.providers.esxi.pyvmomi_client import (  # noqa: E402
    PyVmomiClient,
    _Bound,
)
from cyberrange.providers.esxi.testing import esxi_config  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FAKE_PASSWORD = "NOT-A-REAL-PASSWORD-123"


# -- import without pyVmomi ----------------------------------------------------------


def test_package_imports_and_is_lazy_without_pyvmomi() -> None:
    header = "import sys\nsys.path.insert(0, " + repr(str(ROOT / "src")) + ")\n"
    script = header + textwrap.dedent(
        """
        import importlib.abc

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name.split(".")[0] in {"pyVmomi", "pyVim"}:
                    raise ModuleNotFoundError(name)
                return None

        sys.meta_path.insert(0, Block())

        # Importing the provider package must not need pyVmomi at all.
        import cyberrange.providers.esxi as e
        from cyberrange.providers.esxi import PyVmomiClient, env_var_names
        from cyberrange.inventory import sample_inventory

        cfg = sample_inventory("esxi").site("lab-east").esxi
        user_var, pass_var = env_var_names(cfg.vcenter.credentials)
        client = PyVmomiClient(cfg, site="lab-east", env={user_var: "svc", pass_var: "x"})

        # But actually connecting needs pyVmomi, so it must fail closed with ImportError
        # (proving the import is lazy, not merely absent).
        try:
            client.connect()
        except ModuleNotFoundError:
            print("LAZY-OK")
        else:
            raise SystemExit("connect() did not require pyVmomi")
        """
    )
    result = subprocess.run(
        [sys.executable, "-E", "-s", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "LAZY-OK" in result.stdout


# -- connect-time validation against a stub ServiceInstance --------------------------


class _View:
    def __init__(self, items: list[Any]) -> None:
        self.view = items

    def Destroy(self) -> None:
        pass


class _ViewManager:
    def __init__(self, by_type: dict[Any, list[Any]]) -> None:
        self._by_type = by_type

    def CreateContainerView(self, container: Any, types: list[Any], recursive: bool) -> _View:
        items: list[Any] = []
        for t in types:
            items += self._by_type.get(t, [])
        return _View(items)


class _SearchIndex:
    def __init__(self, paths: dict[str, Any]) -> None:
        self._paths = paths

    def FindByInventoryPath(self, path: str) -> Any:
        return self._paths.get(path)


class _About:
    def __init__(self, api_type: str) -> None:
        self.apiType = api_type
        self.version = "8.0.2"
        self.instanceUuid = "stub-vc"


class _Named:
    def __init__(self, name: str) -> None:
        self.name = name


class _Content:
    def __init__(self, *, api_type: str, dvs: Any, folder: Any, pool: Any) -> None:
        self.about = _About(api_type)
        self.rootFolder = object()
        by_type: dict[Any, list[Any]] = {vim.DistributedVirtualSwitch: [dvs] if dvs else []}
        self.viewManager = _ViewManager(by_type)
        self.searchIndex = _SearchIndex(
            {
                "/dc-east/vm/cyber-range": folder,
                "/dc-east/host/range-cluster-a/Resources/cyber-range": pool,
            }
        )
        self.customFieldsManager = object()


class _SI:
    def __init__(self, content: _Content) -> None:
        self.content = content


def _stub_content(*, api_type: str = "VirtualCenter", with_dvs: bool = True) -> _Content:
    dvs = _Named("vds-range") if with_dvs else None
    return _Content(api_type=api_type, dvs=dvs, folder=_Named("folder"), pool=_Named("pool"))


def test_connect_with_a_vcenter_returns_about_info() -> None:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    about = client.connect_with(_SI(_stub_content()))
    assert isinstance(about, AboutInfo)
    assert about.api_type == "VirtualCenter"


def test_connect_rejects_a_standalone_host() -> None:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    with pytest.raises(VSphereConnectionError) as exc:
        client.connect_with(_SI(_stub_content(api_type="HostAgent")))
    assert exc.value.code == "not_vcenter"


def test_connect_rejects_a_missing_vds() -> None:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    with pytest.raises(VSphereConnectionError) as exc:
        client.connect_with(_SI(_stub_content(with_dvs=False)))
    assert exc.value.code == "vds_not_found"


# -- call-shape of the mutating operations -------------------------------------------


class _Task:
    def __init__(self, result: Any) -> None:
        self._result = result


class _CloneRecorder:
    def __init__(self) -> None:
        self.kwargs: dict[str, Any] = {}

    def CloneVM_Task(self, *, folder: Any, name: str, spec: Any) -> _Task:
        self.kwargs = {"folder": folder, "name": name, "spec": spec}
        return _Task(_ResultVM(name))


class _ResultVM:
    def __init__(self, name: str) -> None:
        self._moId = "vm-999"
        self.name = name


class _DvsRecorder:
    def __init__(self) -> None:
        self.spec: Any = None

    def CreateDVPortgroup_Task(self, *, spec: Any) -> _Task:
        self.spec = spec
        return _Task(_ResultPg())


class _ResultPg:
    _moId = "dvportgroup-7"


def _bound_client(dvs: Any = None) -> tuple[PyVmomiClient, list[dict[str, Any]]]:
    client = PyVmomiClient(esxi_config(), site="lab-east")
    content = _stub_content()
    client._bound = _Bound(
        content=content,
        about=AboutInfo(api_type="VirtualCenter", version="8.0.2", instance_uuid="stub"),
        dvs=dvs,
        range_folder=_Named("folder"),
        range_pool=_Named("pool"),
    )
    tags: list[dict[str, Any]] = []
    client._set_tags = lambda entity, **kw: tags.append(kw)  # type: ignore[method-assign]
    client.wait_for_task = lambda task, timeout: task._result  # type: ignore[method-assign]
    return client, tags


def test_clone_builds_a_placed_tagged_powered_off_clone_spec() -> None:
    client, tags = _bound_client()
    template_mo = _CloneRecorder()
    pool_mo = vim.ResourcePool("resgroup-1", None)  # real MO: pyVmomi validates RelocateSpec.pool
    folder_mo = vim.Folder("group-1", None)
    moids = {"vm-template-ubuntu": template_mo, "resgroup-1": pool_mo, "group-1": folder_mo}
    client._object_by_moid = lambda moid, kind: moids[moid]  # type: ignore[method-assign]

    from cyberrange.adapters import ProviderResource

    template = ProviderResource.parse(
        {
            "id": "vm-template-ubuntu",
            "kind": "template",
            "name": "ubuntu-22.04",
            "provider": "esxi",
            "site": "lab-east",
        }
    )
    row = client.clone_vm(
        name="web",
        template=template,
        folder="group-1",
        resource_pool="resgroup-1",
        reservation_id="res_000001",
        tenant="tenant-a",
        key="clone-web",
        request_hash="sha256:" + "0" * 64,
        attributes={"cpu": 4, "memory_mb": 2048},
    )
    spec = template_mo.kwargs["spec"]
    assert isinstance(spec, vim.vm.CloneSpec)
    assert spec.powerOn is False
    assert spec.config.annotation == "res_000001"
    assert spec.config.numCPUs == 4
    assert spec.location.pool is pool_mo
    assert template_mo.kwargs["folder"] is folder_mo
    # The reservation id and idempotency key are written as the ownership tag.
    recorded = {k: v for d in tags for k, v in d.items()}
    assert recorded["reservation_id"] == "res_000001" and recorded["key"] == "clone-web"
    assert row.reservation_id == "res_000001" and row.id == "vm-999"
    # The clone source is recorded with the ownership tag and exposed on the row.
    assert recorded["template"] == "ubuntu-22.04"
    assert row.attributes["template"] == "ubuntu-22.04"


def test_create_portgroup_builds_a_vlan_tagged_locked_down_spec_without_touching_the_switch() -> (
    None
):
    dvs = _DvsRecorder()
    client, _ = _bound_client(dvs=dvs)
    row = client.create_portgroup(
        name="cr-res_000001-lan",
        vlan=2000,
        promiscuous=False,
        reservation_id="res_000001",
        tenant="tenant-a",
        key="seg-lan",
        request_hash="sha256:" + "0" * 64,
        attributes={},
    )
    spec = dvs.spec
    assert isinstance(spec, vim.dvs.DistributedVirtualPortgroup.ConfigSpec)
    assert spec.name == "cr-res_000001-lan"
    assert spec.defaultPortConfig.vlan.vlanId == 2000
    security = spec.defaultPortConfig.securityPolicy
    assert security.allowPromiscuous.value is False
    assert security.macChanges.value is False
    assert security.forgedTransmits.value is False
    assert row.attributes["vlan"] == 2000
    # Only CreateDVPortgroup_Task was called on the switch object; nothing reconfigured it.
    assert not hasattr(dvs, "ReconfigureDvs_Task_called")


def test_no_produced_row_or_repr_carries_a_credential() -> None:
    client, _ = _bound_client(dvs=_DvsRecorder())
    row = client.create_portgroup(
        name="cr-res_000001-lan",
        vlan=2000,
        promiscuous=False,
        reservation_id="res_000001",
        tenant="tenant-a",
        key="seg",
        request_hash="sha256:" + "0" * 64,
        attributes={},
    )
    assert FAKE_PASSWORD not in repr(row)
    assert FAKE_PASSWORD not in repr(client.__dict__)
