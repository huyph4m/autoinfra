"""The real vCenter client. ``pyVmomi`` is imported lazily and only here.

``import cyberrange.providers.esxi`` works without the optional ``esxi`` extra installed:
this module imports no vSphere symbol at module load. ``pyVmomi`` is pulled in the first
time a :class:`PyVmomiClient` actually talks to vCenter (``connect`` or a vim-spec build),
through :func:`_vim` / :func:`_connect_smart`.

Nothing in the test suite reaches a real vCenter. :class:`PyVmomiClient` is unit-tested
against stub managed objects for call shape only: a test injects a stub ``ServiceInstance``
(``connect_with``) whose managed objects record the specs passed to ``CloneVM_Task``,
``CreateDVPortgroup_Task`` and the rest, and asserts the placement, VLAN, security policy,
ownership tag and the absence of any switch mutation. TLS verification is on by default and
credentials are resolved from the environment at connect time and never stored, logged, or
placed in a receipt.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cyberrange.adapters import AdapterFailedError, AdapterTimeoutError, ErrorCode, ProviderResource
from cyberrange.domain import InvariantViolationError, NotFoundError
from cyberrange.inventory import EsxiSiteConfig
from cyberrange.providers.esxi.client import (
    OWNED_KINDS,
    PROVIDER,
    AboutInfo,
    VSphereConnectionError,
)
from cyberrange.providers.esxi.credentials import resolve_vcenter_credentials

#: Custom field / extraConfig keys that tag an object with its reservation. The reservation
#: id and idempotency key are identifiers, never secrets.
FIELD_RESERVATION = "cr.reservation"
FIELD_KEY = "cr.idempotency_key"
FIELD_REQUEST_HASH = "cr.request_hash"
#: The approved template (``name`` or ``name:version``) a VM was cloned from, written by
#: ``clone_vm`` alongside the reservation tag and by nothing else.
FIELD_TEMPLATE = "cr.template"

_TEMPLATE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,199}$")

_TAG_SEP = "|"

_NO_REQUEST_HASH = "sha256:" + "0" * 64
"""Written by ``tag_object``: a late tag was not made by an adapter request."""

_POWER = {"poweredOn": "on", "poweredOff": "off", "suspended": "suspended"}
"""vSphere power state -> the adapter vocabulary (``power`` attribute)."""


def _encode_tag(reservation_id: str, key: str) -> str:
    """Pack the reservation id and idempotency key into the description of an object that
    cannot hold a custom attribute (a snapshot, a VSPAN session). Both are identifiers,
    never secrets."""
    return f"{reservation_id}{_TAG_SEP}{key}"


def _decode_tag(description: str | None) -> tuple[str | None, str | None]:
    if not description or _TAG_SEP not in description:
        return None, None
    reservation_id, key = description.split(_TAG_SEP, 1)
    return (reservation_id or None), (key or None)


def _portgroup_vlan(pg: Any) -> int | None:
    """The single VLAN ID a port group is tagged with (``None`` for a trunk, a private VLAN
    or anything unreadable: the read-back then rejects it as outside the pool)."""
    try:
        vlan = pg.config.defaultPortConfig.vlan
        value = vlan.vlanId
    except AttributeError:
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _plane_of(config: Any) -> str | None:
    """The plane an IaC definition records in a port group's description (``plane=<name>``).
    Empty or repeated ``plane=`` tokens return ``None`` so read-back fails closed."""
    description = getattr(config, "description", None)
    if not isinstance(description, str):
        return None
    planes = [t.removeprefix("plane=") for t in description.split() if t.startswith("plane=")]
    if len(planes) != 1 or not planes[0]:
        return None
    return planes[0]


def _vim() -> Any:
    """The ``pyVmomi.vim`` namespace, imported lazily (optional ``esxi`` extra)."""
    from pyVmomi import vim

    return vim


def _connect_smart(host: str, user: str, password: str, *, verify_tls: bool) -> Any:
    from pyVim.connect import SmartConnect

    ssl_context = None
    if not verify_tls:
        import ssl

        ssl_context = ssl._create_unverified_context()
    return SmartConnect(host=host, user=user, pwd=password, sslContext=ssl_context)


@dataclass
class _Bound:
    """The managed objects ``connect`` resolved, kept for the session (never credentials)."""

    content: Any
    about: AboutInfo
    dvs: Any
    range_folder: Any
    range_pool: Any


class PyVmomiClient:
    """A :class:`~cyberrange.providers.esxi.client.VSphereClient` backed by a real vCenter.

    Live vCenter is exercised only by opt-in tests (``CYBERRANGE_ESXI_LIVE``). Everything
    else runs against the in-memory fake.
    """

    def __init__(
        self,
        config: EsxiSiteConfig,
        *,
        site: str,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._site = site
        self._env = env if env is not None else os.environ
        self._bound: _Bound | None = None
        self._si: Any = None  # the ServiceInstance; kept only to end the session cleanly

    # -- identity -------------------------------------------------------------------

    @property
    def site(self) -> str:
        return self._site

    @property
    def config(self) -> EsxiSiteConfig:
        return self._config

    @property
    def service_instance(self) -> Any:
        """The connected ``ServiceInstance`` (if any), for sharing a read-only monitor session."""
        return self._si

    @property
    def service_content(self) -> Any:
        """The bound ``ServiceContent`` (if connected), for sharing a read-only monitor session."""
        return None if self._bound is None else self._bound.content

    # -- connection -----------------------------------------------------------------

    def connect(self) -> AboutInfo:
        credentials = resolve_vcenter_credentials(self._config.vcenter.credentials, self._env)
        si = _connect_smart(
            self._config.vcenter.endpoint,
            credentials.username,
            credentials.password,
            verify_tls=self._config.vcenter.verify_tls,
        )
        # credentials go out of scope here and are never stored on self.
        return self._bind(si)

    def connect_with(self, service_instance: Any) -> AboutInfo:
        """Bind to an already-connected ``ServiceInstance`` (live opt-in tests, and the
        stub-shape unit tests). Does not resolve credentials."""
        return self._bind(service_instance)

    def _bind(self, si: Any) -> AboutInfo:
        self._si = si
        content = si.content
        raw = content.about
        about = AboutInfo(api_type=raw.apiType, version=raw.version, instance_uuid=raw.instanceUuid)
        if about.api_type != "VirtualCenter":
            raise VSphereConnectionError(
                "endpoint is not vCenter (standalone ESXi and standard vSwitch are out of "
                "scope, amendment A1)",
                code="not_vcenter",
                details={"api_type": about.api_type},
            )
        dvs = self._find_dvs(content)
        if dvs is None:
            raise VSphereConnectionError(
                "the configured distributed switch does not exist on this vCenter",
                code="vds_not_found",
                details={"vds": self._config.distributed_switch.name},
            )
        folder = self._find_by_path(content, self._config.range_folder)
        pool = self._find_by_path(content, self._config.range_resource_pool)
        if folder is None or pool is None:
            raise VSphereConnectionError(
                "the configured range folder or resource pool does not exist",
                code="range_scaffold_not_found",
                details={
                    "folder": self._config.range_folder,
                    "pool": self._config.range_resource_pool,
                },
            )
        self._bound = _Bound(
            content=content, about=about, dvs=dvs, range_folder=folder, range_pool=pool
        )
        return about

    def about(self) -> AboutInfo:
        return self._require_bound().about

    def disconnect(self) -> None:
        si = self._si
        self._bound = None
        self._si = None
        if si is not None:
            try:
                from pyVim.connect import Disconnect

                Disconnect(si)  # the ServiceInstance, not its content
            except Exception:  # best-effort teardown of the session
                pass

    def _require_bound(self) -> _Bound:
        if self._bound is None:
            raise VSphereConnectionError("not connected to vCenter", code="not_connected")
        return self._bound

    def _find_dvs(self, content: Any) -> Any:
        vim = _vim()
        view = content.viewManager.CreateContainerView(
            content.rootFolder, [vim.DistributedVirtualSwitch], True
        )
        try:
            for dvs in view.view:
                if dvs.name == self._config.distributed_switch.name:
                    return dvs
        finally:
            view.Destroy()
        return None

    def _find_by_path(self, content: Any, path: str) -> Any:
        return content.searchIndex.FindByInventoryPath(path)

    # -- task waiting ---------------------------------------------------------------

    def wait_for_task(self, task: Any, timeout_seconds: float | None) -> Any:
        """Block until a vSphere task finishes, bounded by ``timeout_seconds``.

        A task error becomes :class:`AdapterFailedError`; exceeding the deadline becomes
        :class:`AdapterTimeoutError` (the base contract then produces a ``timed_out``
        receipt and the outcome is reconciled from inventory).
        """
        vim = _vim()
        deadline = None if timeout_seconds is None else timeout_seconds
        waited = 0.0
        while True:
            state = task.info.state
            if state == vim.TaskInfo.State.success:
                return task.info.result
            if state == vim.TaskInfo.State.error:
                raise AdapterFailedError(
                    "vCenter task failed",
                    code=ErrorCode.PROVIDER_ERROR,
                    retryable=True,
                    details={"fault": type(task.info.error).__name__},
                )
            if deadline is not None and waited >= deadline:
                raise AdapterTimeoutError(
                    "vCenter task did not complete within the step deadline",
                    operator_action="reconcile this reservation's provider inventory, then "
                    "retry with the same idempotency key",
                )
            waited += self._poll(0.5)

    def _poll(self, seconds: float) -> float:
        import time

        time.sleep(seconds)
        return seconds

    # -- reads ----------------------------------------------------------------------

    def inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        """Every object the adapters manage at this site (owned by any reservation or by
        none), as provider truth for reconciliation and ownership.

        Reservation objects: VMs under the range folder and their snapshots; the
        reservation folders and resource pools; the distributed port groups on the VDS (by
        ``cr-`` name prefix) and the VSPAN mirror sessions. Shared/unowned objects (the
        VDS, its uplink port groups, the approved templates) are projected to stable
        identity only, per the T06 R3-1 rule. Ownership is read the same way as the fake:
        a reservation custom attribute, or the reservation packed into a snapshot/session
        description.
        """
        rows = [
            *self._vm_and_snapshot_rows(),
            *self._scaffold_rows(),
            *self._portgroup_rows(),
            *self._mirror_rows(),
            *self._shared_rows(),
        ]
        if reservation_id is not None:
            rows = [r for r in rows if r.reservation_id == reservation_id]
        return tuple(sorted(rows, key=lambda r: r.id))

    def _row(self, **fields: Any) -> ProviderResource:
        base = {"provider": PROVIDER, "site": self._site}
        base.update(fields)
        return ProviderResource.parse(base)

    def _vm_and_snapshot_rows(self) -> list[ProviderResource]:
        bound = self._require_bound()
        vim = _vim()
        rows: list[ProviderResource] = []
        view = bound.content.viewManager.CreateContainerView(
            bound.range_folder, [vim.VirtualMachine], True
        )
        try:
            for vm in view.view:
                owner = self._custom_field(vm, FIELD_RESERVATION)
                if owner is None:
                    continue  # an untagged VM in the range folder is not ours
                rows.append(
                    self._row(
                        id=vm._moId,
                        kind="vm",
                        name=vm.name,
                        reservation_id=owner,
                        idempotency_key=self._custom_field(vm, FIELD_KEY),
                        running=vm.runtime.powerState == "poweredOn",
                        attributes={
                            "annotation": owner,
                            "power": _POWER.get(vm.runtime.powerState, "off"),
                            **self._template_attrs(vm),
                        },
                    )
                )
                rows.extend(self._snapshot_rows(vm, owner))
        finally:
            view.Destroy()
        return rows

    def _snapshot_rows(self, vm: Any, owner: str) -> list[ProviderResource]:
        rows: list[ProviderResource] = []
        snapshot_info = getattr(vm, "snapshot", None)
        if snapshot_info is None:
            return rows
        stack = list(snapshot_info.rootSnapshotList or [])
        while stack:
            node = stack.pop()
            _res, key = _decode_tag(getattr(node, "description", None))
            rows.append(
                self._row(
                    id=node.snapshot._moId,
                    kind="snapshot",
                    name=node.name,
                    reservation_id=owner,
                    idempotency_key=key,
                    parent_id=vm._moId,
                    attributes={"references": [vm._moId]},
                )
            )
            stack.extend(node.childSnapshotList or [])
        return rows

    def _scaffold_rows(self) -> list[ProviderResource]:
        bound = self._require_bound()
        vim = _vim()
        rows: list[ProviderResource] = []
        for container, kind, vim_type in (
            (bound.range_folder, "folder", vim.Folder),
            (bound.range_pool, "resource_pool", vim.ResourcePool),
        ):
            view = bound.content.viewManager.CreateContainerView(container, [vim_type], True)
            try:
                for obj in view.view:
                    owner = self._custom_field(obj, FIELD_RESERVATION)
                    if owner is None:
                        continue  # the parent range folder/pool itself is unowned scaffolding
                    rows.append(
                        self._row(
                            id=obj._moId,
                            kind=kind,
                            name=obj.name,
                            reservation_id=owner,
                            idempotency_key=self._custom_field(obj, FIELD_KEY),
                            attributes={"annotation": owner},
                        )
                    )
            finally:
                view.Destroy()
        return rows

    def _portgroup_rows(self) -> list[ProviderResource]:
        bound = self._require_bound()
        rows: list[ProviderResource] = []
        for pg in bound.dvs.portgroup or []:
            if not pg.name.startswith("cr-"):
                continue  # not a range-created port group
            owner = self._custom_field(pg, FIELD_RESERVATION)
            attributes: dict[str, Any] = {"vds": self._config.distributed_switch.name}
            if owner:
                attributes["annotation"] = owner
            vlan = _portgroup_vlan(pg)
            if vlan is not None:
                attributes["vlan"] = vlan
            plane = _plane_of(getattr(pg, "config", None))
            if plane is not None:
                attributes["plane"] = plane
            rows.append(
                self._row(
                    id=pg._moId,
                    kind="portgroup",
                    name=pg.name,
                    reservation_id=owner,
                    idempotency_key=self._custom_field(pg, FIELD_KEY),
                    attributes=attributes,
                )
            )
        return rows

    def _mirror_rows(self) -> list[ProviderResource]:
        bound = self._require_bound()
        rows: list[ProviderResource] = []
        for session in bound.dvs.config.vspanSession or []:
            owner, key = _decode_tag(getattr(session, "description", None))
            rows.append(
                self._row(
                    id=f"vspan-{session.key}",
                    kind="mirror_session",
                    name=session.name,
                    reservation_id=owner,
                    idempotency_key=key,
                    attributes={"annotation": owner} if owner else {},
                )
            )
        return rows

    def _shared_rows(self) -> list[ProviderResource]:
        bound = self._require_bound()
        rows: list[ProviderResource] = [
            self._row(id=bound.dvs._moId, kind="vds", name=bound.dvs.name)
        ]
        for uplink in bound.dvs.config.uplinkPortgroup or []:
            rows.append(self._row(id=uplink._moId, kind="uplink_portgroup", name=uplink.name))
        for location in self._config.template_locations:
            folder = self._find_by_path(bound.content, location.folder)
            if folder is None:
                continue
            rows.extend(self._template_rows_in(folder))
        return rows

    def _template_rows_in(self, folder: Any) -> list[ProviderResource]:
        bound = self._require_bound()
        vim = _vim()
        rows: list[ProviderResource] = []
        view = bound.content.viewManager.CreateContainerView(folder, [vim.VirtualMachine], True)
        try:
            for vm in view.view:
                if vm.config and vm.config.template:
                    rows.append(self._row(id=vm._moId, kind="template", name=vm.name))
        finally:
            view.Destroy()
        return rows

    def _template_attrs(self, entity: Any) -> dict[str, str]:
        """``{"template": ...}`` when the clone-source record is present and well formed;
        empty otherwise, so a missing or mangled record never identifies a collector."""
        value = self._custom_field(entity, FIELD_TEMPLATE)
        if isinstance(value, str) and _TEMPLATE_RE.fullmatch(value):
            return {"template": value}
        return {}

    def _custom_field(self, entity: Any, key: str) -> str | None:
        content = self._require_bound().content
        keys = {f.name: f.key for f in content.customFieldsManager.field}
        wanted = keys.get(key)
        if wanted is None:
            return None
        for value in entity.customValue:
            if value.key == wanted:
                return value.value
        return None

    def find_template(self, name: str) -> ProviderResource:
        bound = self._require_bound()
        vim = _vim()
        for location in self._config.template_locations:
            folder = self._find_by_path(bound.content, location.folder)
            if folder is None:
                continue
            view = bound.content.viewManager.CreateContainerView(folder, [vim.VirtualMachine], True)
            try:
                for vm in view.view:
                    if vm.name == name and vm.config and vm.config.template:
                        return ProviderResource.parse(
                            {
                                "id": vm._moId,
                                "kind": "template",
                                "name": name,
                                "provider": PROVIDER,
                                "site": self._site,
                            }
                        )
            finally:
                view.Destroy()
        raise NotFoundError(
            f"no approved template {name!r} at this site",
            code="template_not_found",
            details={"template": name},
        )

    # -- writes: these build real vim specs; live behaviour needs a real vCenter ------

    def _set_tags(
        self,
        entity: Any,
        *,
        reservation_id: str,
        key: str,
        request_hash: str,
        template: str | None = None,
    ) -> None:
        manager = self._require_bound().content.customFieldsManager
        fields = [
            (FIELD_RESERVATION, reservation_id),
            (FIELD_KEY, key),
            (FIELD_REQUEST_HASH, request_hash),
        ]
        if template is not None:
            fields.append((FIELD_TEMPLATE, template))
        for name, value in fields:
            manager.SetField(entity=entity, key=self._field_key(name), value=value)

    def _field_key(self, name: str) -> int:
        content = self._require_bound().content
        for field in content.customFieldsManager.field:
            if field.name == name:
                return field.key
        return content.customFieldsManager.AddCustomFieldDef(name=name).key

    def clone_vm(
        self,
        *,
        name: str,
        template: ProviderResource,
        folder: str,
        resource_pool: str,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any],
        datastore: str | None = None,
        cluster: str | None = None,
    ) -> ProviderResource:
        self._require_bound()
        vim = _vim()
        template_mo = self._object_by_moid(template.id, vim.VirtualMachine)
        relocate = vim.vm.RelocateSpec(pool=self._object_by_moid(resource_pool, vim.ResourcePool))
        if datastore is not None:
            relocate.datastore = self._find_datastore(datastore)
        config = vim.vm.ConfigSpec(annotation=reservation_id)
        cpu = attributes.get("cpu")
        if cpu is not None:
            config.numCPUs = cpu
        memory = attributes.get("memory_mb")
        if memory is not None:
            config.memoryMB = memory
        spec = vim.vm.CloneSpec(location=relocate, config=config, powerOn=False, template=False)
        folder_mo = self._object_by_moid(folder, vim.Folder)
        task = template_mo.CloneVM_Task(folder=folder_mo, name=name, spec=spec)
        vm = self.wait_for_task(task, None)
        self._set_tags(
            vm,
            reservation_id=reservation_id,
            key=key,
            request_hash=request_hash,
            template=template.name,
        )
        vm_attrs: dict[str, Any] = {
            "annotation": reservation_id,
            "template": template.name,
            "request_hash": request_hash,
            "resource_pool": resource_pool,
            "references": [resource_pool],
        }
        if datastore is not None:
            vm_attrs["datastore"] = datastore
        if cluster is not None:
            vm_attrs["cluster"] = cluster
        return ProviderResource.parse(
            {
                "id": vm._moId,
                "kind": "vm",
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "parent_id": folder,
                "attributes": vm_attrs,
            }
        )

    def _find_datastore(self, name: str) -> Any:
        vim = _vim()
        bound = self._require_bound()
        view = bound.content.viewManager.CreateContainerView(
            bound.content.rootFolder, [vim.Datastore], True
        )
        try:
            for datastore in view.view:
                if datastore.name == name:
                    return datastore
        finally:
            view.Destroy()
        raise NotFoundError(
            f"datastore {name!r} not found", code="datastore_not_found", details={"datastore": name}
        )

    def create_portgroup(
        self,
        *,
        name: str,
        vlan: int,
        promiscuous: bool,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any],
    ) -> ProviderResource:
        bound = self._require_bound()
        vim = _vim()
        vlan_spec = vim.dvs.VmwareDistributedVirtualSwitch.VlanIdSpec(vlanId=vlan, inherited=False)
        policy = vim.dvs.VmwareDistributedVirtualSwitch.VmwarePortConfigPolicy(
            vlan=vlan_spec,
            securityPolicy=vim.dvs.VmwareDistributedVirtualSwitch.SecurityPolicy(
                allowPromiscuous=vim.BoolPolicy(value=promiscuous),
                macChanges=vim.BoolPolicy(value=False),
                forgedTransmits=vim.BoolPolicy(value=False),
            ),
        )
        spec = vim.dvs.DistributedVirtualPortgroup.ConfigSpec(
            name=name,
            type="earlyBinding",
            defaultPortConfig=policy,
        )
        task = bound.dvs.CreateDVPortgroup_Task(spec=spec)
        pg = self.wait_for_task(task, None)
        self._set_tags(pg, reservation_id=reservation_id, key=key, request_hash=request_hash)
        return ProviderResource.parse(
            {
                "id": pg._moId,
                "kind": "portgroup",
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "attributes": {
                    "annotation": reservation_id,
                    "request_hash": request_hash,
                    "vlan": vlan,
                    "vds": self._config.distributed_switch.name,
                },
            }
        )

    def destroy(self, resource: ProviderResource) -> None:
        """Remove one owned object, dispatched by kind. Refuses any shared, unowned kind."""
        self._require_bound()
        vim = _vim()
        kind = resource.kind
        if kind not in OWNED_KINDS:
            raise InvariantViolationError(
                "refusing to destroy shared infrastructure",
                code="destroy_shared_object",
                details={"moid": resource.id, "kind": kind},
            )
        if kind == "vm":
            vm = self._lookup(resource.id, vim.VirtualMachine)
            if vm.runtime.powerState == "poweredOn":
                self.wait_for_task(vm.PowerOffVM_Task(), None)
            self.wait_for_task(vm.Destroy_Task(), None)
        elif kind == "snapshot":
            snapshot = self._snapshot_mo(resource)
            self.wait_for_task(snapshot.RemoveSnapshot_Task(removeChildren=False), None)
        elif kind == "portgroup":
            pg = self._lookup(resource.id, vim.dvs.DistributedVirtualPortgroup)
            self.wait_for_task(pg.Destroy_Task(), None)
        elif kind == "port_binding":
            self._remove_nic(resource)
        elif kind == "mirror_session":
            self._remove_vspan(resource)
        else:  # folder, resource_pool
            vim_type = vim.Folder if kind == "folder" else vim.ResourcePool
            obj = self._lookup(resource.id, vim_type)
            self.wait_for_task(obj.Destroy_Task(), None)

    def _snapshot_mo(self, resource: ProviderResource) -> Any:
        """The VM snapshot managed object named ``resource.name`` under its parent VM."""
        vim = _vim()
        vm = self._lookup(resource.parent_id, vim.VirtualMachine)
        snapshot = self._find_snapshot(vm, resource.name)
        if snapshot is None:
            raise NotFoundError("snapshot not found", code="managed_object_not_found")
        return snapshot

    def _find_snapshot(self, vm: Any, name: str) -> Any:
        info = getattr(vm, "snapshot", None)
        if info is None:
            return None
        stack = list(info.rootSnapshotList or [])
        while stack:
            node = stack.pop()
            if node.name == name:
                return node.snapshot
            stack.extend(node.childSnapshotList or [])
        return None

    def _remove_nic(self, resource: ProviderResource) -> None:
        """Detach the NIC a port binding added, by removing the matching device."""
        vim = _vim()
        vm = self._lookup(resource.parent_id, vim.VirtualMachine)
        portgroup = resource.attributes.get("portgroup")
        device = None
        for dev in vm.config.hardware.device:
            backing = getattr(dev, "backing", None)
            port = getattr(backing, "port", None)
            if port is not None and port.portgroupKey == portgroup:
                device = dev
                break
        if device is None:
            return  # already detached (idempotent)
        change = vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.remove, device=device
        )
        self.wait_for_task(vm.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])), None)

    def _remove_vspan(self, resource: ProviderResource) -> None:
        """Remove only this reservation's VSPAN session from the VDS, by key, leaving the
        switch and every other session untouched."""
        bound = self._require_bound()
        vim = _vim()
        session = next(
            (s for s in (bound.dvs.config.vspanSession or []) if s.name == resource.name), None
        )
        if session is None:
            return  # already gone (idempotent)
        spec = vim.dvs.VmwareDistributedVirtualSwitch.ConfigSpec(
            configVersion=bound.dvs.config.configVersion,
            vspanConfigSpec=[
                vim.dvs.VmwareDistributedVirtualSwitch.VspanConfigSpec(
                    operation=vim.ConfigSpecOperation.remove,
                    vspanSession=vim.dvs.VmwareDistributedVirtualSwitch.VspanSession(
                        key=session.key
                    ),
                )
            ],
        )
        self.wait_for_task(bound.dvs.ReconfigureDvs_Task(spec=spec), None)

    def _object_by_moid(self, moid: str, kind: Any) -> Any:
        return self._lookup(moid, kind)

    def _lookup(self, moid: str, kind: Any) -> Any:
        """Resolve a MoRef string to a managed object via a container view."""
        bound = self._require_bound()
        view = bound.content.viewManager.CreateContainerView(bound.content.rootFolder, [kind], True)
        try:
            for obj in view.view:
                if obj._moId == moid:
                    return obj
        finally:
            view.Destroy()
        raise NotFoundError("managed object not found", code="managed_object_not_found")

    # The remaining writes are structural analogues of the two above; they build the vim
    # spec and dispatch the *_Task. They are driven in the stub-shape tests the same way.

    def create_folder(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource:
        bound = self._require_bound()
        folder = bound.range_folder.CreateFolder(name=name)
        self._set_tags(folder, reservation_id=reservation_id, key=key, request_hash=request_hash)
        return self._scaffold_row(folder, "folder", name, reservation_id, tenant, key, request_hash)

    def create_resource_pool(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource:
        bound = self._require_bound()
        vim = _vim()
        spec = vim.ResourceConfigSpec(
            cpuAllocation=vim.ResourceAllocationInfo(),
            memoryAllocation=vim.ResourceAllocationInfo(),
        )
        pool = bound.range_pool.CreateResourcePool(name=name, spec=spec)
        self._set_tags(pool, reservation_id=reservation_id, key=key, request_hash=request_hash)
        return self._scaffold_row(
            pool, "resource_pool", name, reservation_id, tenant, key, request_hash
        )

    def _scaffold_row(
        self,
        mo: Any,
        kind: str,
        name: str,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
    ) -> ProviderResource:
        return ProviderResource.parse(
            {
                "id": mo._moId,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "attributes": {"annotation": reservation_id, "request_hash": request_hash},
            }
        )

    def reconfigure_vm(self, moid: str, **changes: Any) -> ProviderResource:
        vim = _vim()
        vm = self._lookup(moid, vim.VirtualMachine)
        attributes = changes.get("attributes", {})
        config = vim.vm.ConfigSpec()
        if attributes.get("cpu") is not None:
            config.numCPUs = attributes["cpu"]
        if attributes.get("memory_mb") is not None:
            config.memoryMB = attributes["memory_mb"]
        self.wait_for_task(vm.ReconfigVM_Task(spec=config), None)
        return self._read_vm(vm)

    def set_power(self, moid: str, *, running: bool, power: str) -> ProviderResource:
        vim = _vim()
        vm = self._lookup(moid, vim.VirtualMachine)
        if power == "suspended":
            task = vm.SuspendVM_Task()
        else:
            task = vm.PowerOnVM_Task() if running else vm.PowerOffVM_Task()
        self.wait_for_task(task, None)
        return self._read_vm(vm)

    def create_snapshot(
        self,
        *,
        vm: ProviderResource,
        name: str,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any],
    ) -> ProviderResource:
        vim = _vim()
        vm_mo = self._lookup(vm.id, vim.VirtualMachine)
        snap = self.wait_for_task(
            vm_mo.CreateSnapshot_Task(
                name=name,
                description=_encode_tag(reservation_id, key),
                memory=False,
                quiesce=False,
            ),
            None,
        )
        return ProviderResource.parse(
            {
                "id": snap._moId,
                "kind": "snapshot",
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "parent_id": vm.id,
                "attributes": {
                    "request_hash": request_hash,
                    "references": [vm.id],
                    **{k: attributes[k] for k in attributes},
                },
            }
        )

    def revert_vm(
        self, vm: ProviderResource, snapshot: ProviderResource, recorded: Mapping[str, Any]
    ) -> ProviderResource:
        vim = _vim()
        vm_mo = self._lookup(vm.id, vim.VirtualMachine)
        snapshot_mo = self._find_snapshot(vm_mo, snapshot.name)
        if snapshot_mo is None:
            raise NotFoundError(
                f"snapshot {snapshot.name!r} not found on the VM",
                code="managed_object_not_found",
            )
        self.wait_for_task(snapshot_mo.RevertToSnapshot_Task(), None)
        return self._read_vm(vm_mo)

    def set_state(self, moid: str, state: str) -> ProviderResource:
        vim = _vim()
        return self._read_vm(self._lookup(moid, vim.VirtualMachine))

    def bind_nic(
        self,
        *,
        name: str,
        vm: ProviderResource,
        portgroup: ProviderResource,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any],
    ) -> ProviderResource:
        vim = _vim()
        vm_mo = self._lookup(vm.id, vim.VirtualMachine)
        pg_mo = self._lookup(portgroup.id, vim.dvs.DistributedVirtualPortgroup)
        backing = vim.vm.device.VirtualEthernetCard.DistributedVirtualPortBackingInfo(
            port=vim.dvs.PortConnection(
                portgroupKey=pg_mo.key, switchUuid=self._require_bound().dvs.uuid
            )
        )
        nic = vim.vm.device.VirtualVmxnet3(backing=backing)
        change = vim.vm.device.VirtualDeviceSpec(
            operation=vim.vm.device.VirtualDeviceSpec.Operation.add, device=nic
        )
        self.wait_for_task(
            vm_mo.ReconfigVM_Task(spec=vim.vm.ConfigSpec(deviceChange=[change])), None
        )
        return ProviderResource.parse(
            {
                "id": f"{vm.id}:{name}",
                "kind": "port_binding",
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "parent_id": vm.id,
                "attributes": {
                    "request_hash": request_hash,
                    "portgroup": portgroup.id,
                    "references": [portgroup.id],
                    **{k: attributes[k] for k in attributes},
                },
            }
        )

    def create_mirror_session(
        self,
        *,
        name: str,
        source: ProviderResource,
        destination: ProviderResource,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any],
    ) -> ProviderResource:
        bound = self._require_bound()
        vim = _vim()
        session = vim.dvs.VmwareDistributedVirtualSwitch.VspanSession(
            name=name,
            description=_encode_tag(reservation_id, key),
            enabled=True,
            mirroredPacketLength=None,
        )
        config = vim.dvs.VmwareDistributedVirtualSwitch.ConfigSpec(
            configVersion=bound.dvs.config.configVersion,
            vspanConfigSpec=[
                vim.dvs.VmwareDistributedVirtualSwitch.VspanConfigSpec(
                    operation=vim.ConfigSpecOperation.add, vspanSession=session
                )
            ],
        )
        self.wait_for_task(bound.dvs.ReconfigureDvs_Task(spec=config), None)
        return ProviderResource.parse(
            {
                "id": f"mirror-{source.id}-{name}",
                "kind": "mirror_session",
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "parent_id": source.id,
                "attributes": {
                    "request_hash": request_hash,
                    "source_portgroup": source.id,
                    "annotation": reservation_id,
                    "references": sorted({source.id, destination.id}),
                    **{k: attributes[k] for k in attributes},
                },
            }
        )

    # -- operations on machines the IaC engine created (T57) -------------------------

    def console_reference(self, vm: ProviderResource) -> str:
        about = self._require_bound().about
        return f"vsphere-console://{about.instance_uuid}/{vm.id}"

    def tag_field_keys(self) -> Mapping[str, int]:
        self._require_bound()
        return {
            name: self._field_key(name)
            for name in (FIELD_RESERVATION, FIELD_KEY, FIELD_REQUEST_HASH)
        }

    def tag_object(
        self, resource: ProviderResource, *, reservation_id: str, tenant: str | None, key: str
    ) -> ProviderResource:
        vim = _vim()
        if resource.kind == "vm":
            entity = self._lookup(resource.id, vim.VirtualMachine)
        elif resource.kind == "portgroup":
            entity = self._lookup(resource.id, vim.dvs.DistributedVirtualPortgroup)
        else:
            raise InvariantViolationError(
                "only machines and port groups carry a custom-attribute tag",
                code="tag_kind_unsupported",
                details={"kind": resource.kind},
            )
        owner = self._custom_field(entity, FIELD_RESERVATION)
        if owner not in (None, reservation_id):
            raise InvariantViolationError(
                "refusing to retag an object of another reservation",
                code="tag_foreign_object",
                details={"moid": resource.id},
            )
        self._set_tags(
            entity, reservation_id=reservation_id, key=key, request_hash=_NO_REQUEST_HASH
        )
        return (
            self._read_vm(entity)
            if resource.kind == "vm"
            else resource.evolve(reservation_id=reservation_id, idempotency_key=key)
        )

    def foreign_objects(self) -> tuple[ProviderResource, ...]:
        bound = self._require_bound()
        vim = _vim()
        rows: list[ProviderResource] = []
        view = bound.content.viewManager.CreateContainerView(
            bound.range_folder, [vim.VirtualMachine], True
        )
        try:
            for vm in view.view:
                if self._custom_field(vm, FIELD_RESERVATION) is None:
                    rows.append(self._row(id=vm._moId, kind="vm", name=vm.name))
        finally:
            view.Destroy()
        ranges = self._config.distributed_switch.range_vlans
        for pg in bound.dvs.portgroup or []:
            vlan = _portgroup_vlan(pg)
            in_range = vlan is not None and any(vlan in rng for rng in ranges)
            if in_range and self._custom_field(pg, FIELD_RESERVATION) is None:
                rows.append(self._row(id=pg._moId, kind="portgroup", name=pg.name))
        return tuple(sorted(rows, key=lambda r: r.id))

    def _read_vm(self, vm: Any) -> ProviderResource:
        owner = self._custom_field(vm, FIELD_RESERVATION)
        return ProviderResource.parse(
            {
                "id": vm._moId,
                "kind": "vm",
                "name": vm.name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": owner,
                "idempotency_key": self._custom_field(vm, FIELD_KEY),
                "running": vm.runtime.powerState == "poweredOn",
                "attributes": {
                    "annotation": owner,
                    "power": _POWER.get(vm.runtime.powerState, "off"),
                    **self._template_attrs(vm),
                }
                if owner
                else {},
            }
        )
