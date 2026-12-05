"""The narrow vSphere client the ESXi adapters depend on, and an in-memory fake.

The compute and network adapters never touch pyVmomi, a socket, or a vCenter object
directly: they speak only to a :class:`VSphereClient`. The protocol expresses exactly the
operations amendment A1 needs and nothing more — connect/about, find an approved
template, clone a VM into a folder/resource-pool/datastore, reconfigure it, power it,
snapshot / revert / remove, destroy it, create and remove the reservation's folder and
resource pool, create / remove a VLAN-tagged distributed port group with a security
policy, create / remove a VDS port-mirroring session, read provider-truth inventory for
reconciliation and ownership, and wait on a task. There is deliberately **no** operation
that creates, removes, or structurally alters a distributed switch or its uplinks; the
only reconfigure it performs on the switch is adding or removing a range-owned VSPAN
mirror session, the one API vSphere offers for a port-mirroring session.

Two implementations share the protocol:

* :class:`~cyberrange.providers.esxi.pyvmomi_client.PyVmomiClient` drives a real vCenter
  (``pyVmomi`` imported lazily, TLS on, credentials resolved from a ``SecretRef`` at
  connect time).
* :class:`FakeVSphereClient` is a deterministic in-memory vCenter — datacenter, clusters,
  datastores, one VDS, approved templates — with the same fault-injection modes as the
  T06 mock provider. Every test runs against it; nothing here contacts real infrastructure.

Inventory is the single source of ownership truth. Each row is a
:class:`~cyberrange.adapters.model.ProviderResource` whose ``reservation_id`` is read from
the object's reservation annotation / custom attribute (``None`` for shared, unowned
objects — the VDS, its uplink port groups, and templates). Per the T06 review (R3-1), the
rows for those shared objects carry only stable identity and ownership/running state: no
config versions, counters, timestamps, or transient task objects, so an adapter that is
legitimately coupled to them still passes the strict outside-the-reservation comparisons.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from cyberrange.adapters.mock import FaultInjector
from cyberrange.adapters.model import ProviderResource
from cyberrange.domain import (
    CyberRangeError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    NotFoundError,
)
from cyberrange.inventory import EsxiSiteConfig

PROVIDER = "esxi"

# vSphere managed-object-reference prefixes, by resource kind, so fake MoRef strings look
# like the real thing (``vm-1001``, ``dvportgroup-42``) and stay stable across a run.
_MOID: dict[str, str] = {
    "folder": "group",
    "resource_pool": "resgroup",
    "vm": "vm",
    "snapshot": "snapshot",
    "portgroup": "dvportgroup",
    "port_binding": "nic",
    "mirror_session": "mirror",
    "template": "vm",
    "vds": "dvs",
    "uplink_portgroup": "dvportgroup",
}

#: Reservation-owned object kinds, and the shared/unowned kinds the platform never owns.
OWNED_KINDS: frozenset[str] = frozenset(
    {"folder", "resource_pool", "vm", "snapshot", "portgroup", "port_binding", "mirror_session"}
)
SHARED_KINDS: frozenset[str] = frozenset({"template", "vds", "uplink_portgroup"})


@dataclass(frozen=True)
class AboutInfo:
    """What ``connect`` learns about the endpoint. ``api_type`` is ``VirtualCenter`` for a
    vCenter and ``HostAgent`` for a bare ESXi host (which is out of scope: amendment A1)."""

    api_type: str
    version: str
    instance_uuid: str


class VSphereError(CyberRangeError):
    """A provider-side vSphere problem (connection, task, or protocol misuse)."""


class VSphereConnectionError(VSphereError):
    """Connecting to or validating the endpoint failed closed (not vCenter, missing VDS)."""


@runtime_checkable
class VSphereClient(Protocol):
    """Every vSphere operation the ESXi adapters need. See the module docstring."""

    # -- identity -------------------------------------------------------------------

    @property
    def site(self) -> str: ...

    @property
    def config(self) -> EsxiSiteConfig: ...

    # -- connection -----------------------------------------------------------------

    def connect(self) -> AboutInfo:
        """Resolve credentials, connect, and verify the endpoint is vCenter and the
        configured VDS exists. Fails closed (:class:`VSphereConnectionError`) otherwise.
        Idempotent: connecting again returns the same ``AboutInfo``."""
        ...

    def about(self) -> AboutInfo: ...

    def disconnect(self) -> None: ...

    # -- reads (provider truth) -----------------------------------------------------

    def inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        """Every object the adapters manage at this site, owned by any reservation or by
        none, sorted by MoRef; optionally only one reservation's. Ownership comes from the
        reservation annotation."""
        ...

    def find_template(self, name: str) -> ProviderResource:
        """An approved template by name (from the site's template locations). Raises
        :class:`~cyberrange.domain.NotFoundError` if it is absent or not approved."""
        ...

    def wait_for_task(self, task: Any, timeout_seconds: float | None) -> Any:
        """Wait for a vSphere task, bounded by ``timeout_seconds``. Real clients raise
        :class:`~cyberrange.adapters.AdapterTimeoutError` when the deadline passes."""
        ...

    # -- compute writes -------------------------------------------------------------

    def create_folder(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource: ...

    def create_resource_pool(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource: ...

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
        """Clone ``template`` into the reservation's folder and resource pool, placed on
        ``datastore`` (and ``cluster``) when the compiler chose them, tagged with the
        reservation and idempotency key **as part of the clone** (no untagged window).
        Powered off."""
        ...

    def reconfigure_vm(self, moid: str, **changes: Any) -> ProviderResource: ...

    def set_power(self, moid: str, *, running: bool, power: str) -> ProviderResource: ...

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
    ) -> ProviderResource: ...

    def revert_vm(
        self, vm: ProviderResource, snapshot: ProviderResource, recorded: Mapping[str, Any]
    ) -> ProviderResource:
        """Revert ``vm`` to the named ``snapshot`` (not merely the current one)."""
        ...

    def destroy(self, resource: ProviderResource) -> None:
        """Destroy one owned object, dispatched by ``resource.kind`` (VM powered off then
        destroyed, snapshot removed without its children, port group or NIC binding
        removed, mirror session's VSPAN entry removed from the VDS, folder/resource pool
        destroyed). Refuses any shared, unowned kind (VDS, uplink port group, template)."""
        ...

    def set_state(self, moid: str, state: str) -> ProviderResource:
        """Mark a half-provisioned object incomplete (``partial``) or complete
        (``present``) — how a partial create is modelled and recovered."""
        ...

    # -- operations on machines the IaC engine created (T57) -------------------------

    def console_reference(self, vm: ProviderResource) -> str:
        """A stable, non-secret reference a console service resolves to a console session
        (never a ticket, URL token or password)."""
        ...

    def tag_object(
        self, resource: ProviderResource, *, reservation_id: str, tenant: str | None, key: str
    ) -> ProviderResource:
        """Write the reservation tag (reservation, tenant, idempotency key) on an object.
        Idempotent. Used only on an object the reservation's receipts record."""
        ...

    def tag_field_keys(self) -> Mapping[str, int]:
        """The custom-attribute keys the reservation tag is stored under (defining them when
        absent), so an IaC definition can write the tag as part of creation."""
        ...

    def foreign_objects(self) -> tuple[ProviderResource, ...]:
        """Objects inside the configured range folder, resource pool or VLAN range that carry
        no reservation tag. Reported, never touched: the platform did not create them."""
        ...

    # -- network writes -------------------------------------------------------------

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
    ) -> ProviderResource: ...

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
    ) -> ProviderResource: ...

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
    ) -> ProviderResource: ...


class FakeVSphereClient:
    """A deterministic in-memory vCenter for tests (never contacts real infrastructure).

    It models one datacenter with the clusters, datastores, approved templates and single
    VDS described by an :class:`EsxiSiteConfig`, plus any reservation objects the adapters
    create. ``is_vcenter=False`` simulates a bare ESXi host, and ``present_vds=False`` a
    missing VDS, so the connect-time fail-closed checks can be exercised. ``faults`` is the
    same :class:`FaultInjector` the T06 mock uses; the ESXi adapter base consults it.

    Every mutation is appended to :attr:`calls`; :meth:`vds_mutations` is always empty,
    which is how the test suite proves no code path touches the distributed switch.
    """

    def __init__(
        self,
        config: EsxiSiteConfig,
        *,
        site: str,
        ids: IdFactory,
        templates: Iterable[str] = ("ubuntu-22.04", "windows-2022", "kali"),
        is_vcenter: bool = True,
        present_vds: bool = True,
    ) -> None:
        self._config = config
        self._site = site
        self._ids = ids
        self._is_vcenter = is_vcenter
        self._present_vds = present_vds
        self._store: dict[str, ProviderResource] = {}
        self._foreign: dict[str, ProviderResource] = {}
        self.calls: list[tuple[str, str]] = []
        self.faults = FaultInjector()
        self._health_ok = True
        self._connected = False
        self._about = AboutInfo(
            api_type="VirtualCenter" if is_vcenter else "HostAgent",
            version="8.0.2",
            instance_uuid="fake-vc-0001",
        )
        # Seed shared, unowned infrastructure: the VDS, an uplink port group, templates.
        if present_vds:
            self._plant(
                "vds", config.distributed_switch.name, moid=f"dvs-{config.distributed_switch.name}"
            )
            self._plant(
                "uplink_portgroup",
                f"{config.distributed_switch.name}-uplinks",
                moid=f"dvportgroup-{config.distributed_switch.name}-uplinks",
            )
        for template in sorted(set(templates)):
            self._plant("template", template, moid=f"vm-template-{template}", running=False)

    # -- identity -------------------------------------------------------------------

    @property
    def site(self) -> str:
        return self._site

    @property
    def config(self) -> EsxiSiteConfig:
        return self._config

    # -- internal store -------------------------------------------------------------

    def _moid(self, kind: str) -> str:
        suffix = self._ids.new_id(IdPrefix.RESOURCE).split("_")[-1]
        return f"{_MOID[kind]}-{suffix}"

    def _plant(self, kind: str, name: str, *, moid: str, running: bool = False) -> ProviderResource:
        """Insert a shared/unowned object (no reservation, no volatile attributes)."""
        resource = ProviderResource.parse(
            {
                "id": moid,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "running": running,
            }
        )
        self._store[moid] = resource
        return resource

    def _add(
        self,
        operation: str,
        *,
        kind: str,
        name: str,
        reservation_id: str,
        tenant: str | None,
        key: str,
        request_hash: str,
        attributes: Mapping[str, Any] | None = None,
        parent_id: str | None = None,
        running: bool = False,
    ) -> ProviderResource:
        moid = self._moid(kind)
        attrs = dict(attributes or {})
        attrs["request_hash"] = request_hash
        resource = ProviderResource.parse(
            {
                "id": moid,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "idempotency_key": key,
                "state": "present",
                "running": running,
                "parent_id": parent_id,
                "attributes": attrs,
            }
        )
        self._store[moid] = resource
        self.calls.append((operation, moid))
        return resource

    def _require(self, moid: str) -> ProviderResource:
        found = self._store.get(moid)
        if found is None:
            raise NotFoundError("no such managed object", code="managed_object_not_found")
        return found

    def _replace(self, resource: ProviderResource) -> ProviderResource:
        self._store[resource.id] = resource
        return resource

    # -- reads ----------------------------------------------------------------------

    def inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        return tuple(
            r
            for _, r in sorted(self._store.items())
            if reservation_id is None or r.reservation_id == reservation_id
        )

    def get(self, moid: str) -> ProviderResource | None:
        return self._store.get(moid)

    def find_template(self, name: str) -> ProviderResource:
        for resource in self.inventory():
            if resource.kind == "template" and resource.name == name:
                return resource
        raise NotFoundError(
            f"no approved template {name!r} at this site",
            code="template_not_found",
            details={"template": name},
        )

    def wait_for_task(self, task: Any, timeout_seconds: float | None) -> Any:
        return task

    # -- connection -----------------------------------------------------------------

    def connect(self) -> AboutInfo:
        if not self._is_vcenter:
            raise VSphereConnectionError(
                "endpoint is a standalone ESXi host, not vCenter; only vCenter with "
                "distributed switches is supported (amendment A1)",
                code="not_vcenter",
                details={"api_type": self._about.api_type},
            )
        if not self._present_vds:
            raise VSphereConnectionError(
                "the configured distributed switch does not exist on this vCenter",
                code="vds_not_found",
                details={"vds": self._config.distributed_switch.name},
            )
        self._connected = True
        return self._about

    def about(self) -> AboutInfo:
        return self._about

    def disconnect(self) -> None:
        self._connected = False

    # -- health and VDS-safety assertions (test support) ----------------------------

    def set_healthy(self, ok: bool) -> None:
        self._health_ok = ok

    @property
    def healthy(self) -> bool:
        return self._health_ok

    def vds_mutations(self) -> tuple[tuple[str, str], ...]:
        """Recorded calls that would create, remove, or structurally alter the VDS itself
        or its uplinks. Always empty: the client exposes no such operation. Adding or
        removing a range-owned VSPAN mirror session is a scoped reconfigure of the switch
        (the only API vSphere offers for a port-mirroring session); it is recorded under
        ``mirror.*`` and is deliberately **not** counted here, because it never touches the
        switch's structure or its uplinks."""
        return tuple(c for c in self.calls if "vds" in c[0] or "uplink" in c[0] or "switch" in c[0])

    def mirror_sessions(self) -> tuple[tuple[str, str], ...]:
        """Recorded scoped VSPAN session add/remove operations (range-owned)."""
        return tuple(c for c in self.calls if c[0].startswith("mirror."))

    def plant_template(self, name: str) -> ProviderResource:
        """Seed an extra approved template (used as unowned site infrastructure)."""
        moid = f"vm-template-{name}"
        if moid in self._store:
            return self._store[moid]
        return self._plant("template", name, moid=moid)

    def plant_owned(
        self,
        *,
        kind: str,
        name: str,
        reservation_id: str,
        tenant: str | None = None,
        annotation: str | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> ProviderResource:
        """Seed a reservation-owned object directly, bypassing the adapter (test only), to
        exercise the ownership guard against malformed objects."""
        moid = self._moid(kind)
        attrs = dict(attributes or {})
        if annotation is not None:
            attrs["annotation"] = annotation
        resource = ProviderResource.parse(
            {
                "id": moid,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "reservation_id": reservation_id,
                "tenant": tenant,
                "attributes": attrs,
            }
        )
        self._store[moid] = resource
        return resource

    # -- compute writes -------------------------------------------------------------

    def create_folder(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource:
        return self._add(
            "folder.create",
            kind="folder",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes={"parent_folder": self._config.range_folder, "reservation": reservation_id},
        )

    def create_resource_pool(
        self, *, name: str, reservation_id: str, tenant: str | None, key: str, request_hash: str
    ) -> ProviderResource:
        return self._add(
            "resource_pool.create",
            kind="resource_pool",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes={
                "parent_pool": self._config.range_resource_pool,
                "reservation": reservation_id,
            },
        )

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
        attrs = dict(attributes)
        attrs.update(
            {
                "template": template.name,
                "folder": folder,
                "resource_pool": resource_pool,
                "annotation": reservation_id,
                "references": sorted({resource_pool}),
            }
        )
        if datastore is not None:
            attrs["datastore"] = datastore
        if cluster is not None:
            attrs["cluster"] = cluster
        return self._add(
            "vm.clone",
            kind="vm",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes=attrs,
            parent_id=folder,
        )

    def reconfigure_vm(self, moid: str, **changes: Any) -> ProviderResource:
        resource = self._require(moid)
        attrs = dict(resource.attributes)
        attributes = changes.pop("attributes", None)
        if attributes and "template" in attributes:
            # The clone source is ownership metadata written only by clone_vm.
            raise InvariantViolationError(
                "the clone source template cannot be changed after the clone",
                code="template_record_immutable",
                details={"moid": moid},
            )
        if attributes:
            attrs.update(attributes)
        self.calls.append(("vm.reconfigure", moid))
        return self._replace(resource.evolve(attributes=attrs, **changes))

    def set_power(self, moid: str, *, running: bool, power: str) -> ProviderResource:
        resource = self._require(moid)
        attrs = dict(resource.attributes)
        attrs["power"] = power
        self.calls.append((f"vm.power.{power}", moid))
        return self._replace(resource.evolve(running=running, attributes=attrs))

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
        attrs = dict(attributes)
        attrs["references"] = sorted({vm.id})
        return self._add(
            "snapshot.create",
            kind="snapshot",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes=attrs,
            parent_id=vm.id,
        )

    def revert_vm(
        self, vm: ProviderResource, snapshot: ProviderResource, recorded: Mapping[str, Any]
    ) -> ProviderResource:
        restored = dict(recorded)
        running = bool(restored.pop("running", vm.running))
        attrs = dict(vm.attributes)
        attrs.update(restored)
        self.calls.append(("vm.revert", snapshot.id))
        return self._replace(vm.evolve(attributes=attrs, running=running))

    def set_state(self, moid: str, state: str) -> ProviderResource:
        resource = self._require(moid)
        return self._replace(resource.evolve(state=state))

    def destroy(self, resource: ProviderResource) -> None:
        stored = self._require(resource.id)
        if stored.kind not in OWNED_KINDS:
            raise InvariantViolationError(
                "refusing to destroy shared infrastructure",
                code="destroy_shared_object",
                details={"moid": resource.id, "kind": stored.kind},
            )
        # A mirror session is torn down as a scoped VSPAN remove on the VDS, recorded as a
        # range-owned session operation (never a structural switch/uplink mutation).
        op = "mirror.remove" if stored.kind == "mirror_session" else f"{stored.kind}.destroy"
        self.calls.append((op, resource.id))
        del self._store[resource.id]

    # -- operations on machines the IaC engine created (T57) -------------------------

    def console_reference(self, vm: ProviderResource) -> str:
        return f"vsphere-console://{self._about.instance_uuid}/{vm.id}"

    def tag_field_keys(self) -> Mapping[str, int]:
        return {"cr.reservation": 1, "cr.idempotency_key": 2, "cr.request_hash": 3}

    def tag_object(
        self, resource: ProviderResource, *, reservation_id: str, tenant: str | None, key: str
    ) -> ProviderResource:
        stored = self._require(resource.id)
        if stored.kind not in OWNED_KINDS:
            raise InvariantViolationError(
                "refusing to tag shared infrastructure",
                code="tag_shared_object",
                details={"moid": resource.id, "kind": stored.kind},
            )
        if stored.reservation_id not in (None, reservation_id):
            raise InvariantViolationError(
                "refusing to retag an object of another reservation",
                code="tag_foreign_object",
                details={"moid": resource.id},
            )
        attrs = dict(stored.attributes)
        attrs["annotation"] = reservation_id
        self.calls.append((f"{stored.kind}.tag", resource.id))
        return self._replace(
            stored.evolve(
                reservation_id=reservation_id, tenant=tenant, idempotency_key=key, attributes=attrs
            )
        )

    def foreign_objects(self) -> tuple[ProviderResource, ...]:
        return tuple(r for _, r in sorted(self._foreign.items()))

    def plant_foreign(
        self, *, kind: str, name: str, attributes: Mapping[str, Any] | None = None
    ) -> ProviderResource:
        """Seed an object inside the configured area that carries no reservation tag (test
        only): the real inventory skips such objects, so it is listed only by
        :meth:`foreign_objects`, and no platform operation can reach it."""
        moid = self._moid(kind)
        resource = ProviderResource.parse(
            {
                "id": moid,
                "kind": kind,
                "name": name,
                "provider": PROVIDER,
                "site": self._site,
                "attributes": dict(attributes or {}),
            }
        )
        self._foreign[moid] = resource
        return resource

    # -- what the OpenTofu vSphere provider does (test support) ------------------------
    # The IaC path creates machines and port groups through the engine, not through the
    # adapter. These three methods let the simulated vCenter engine do exactly what the real
    # provider does - create a tagged machine or port group, remove one - without any clone
    # operation of the adapter protocol. Each refuses to act outside its reservation.

    def provider_create(
        self,
        *,
        kind: str,
        name: str,
        reservation_id: str,
        tenant: str | None,
        key: str,
        attributes: Mapping[str, Any],
        parent_id: str | None = None,
    ) -> ProviderResource:
        if kind not in ("vm", "portgroup"):
            raise InvariantViolationError(
                "the provider creates machines and port groups only",
                code="provider_kind_forbidden",
                details={"kind": kind},
            )
        attrs = dict(attributes)
        attrs["annotation"] = reservation_id
        if kind == "vm":
            attrs.setdefault("power", "off")
            attrs.setdefault("references", sorted({a for a in (attrs.get("resource_pool"),) if a}))
        else:
            attrs.setdefault(
                "security",
                {"allow_promiscuous": False, "mac_changes": False, "forged_transmits": False},
            )
            attrs.setdefault("vds", self._config.distributed_switch.name)
        return self._add(
            f"{kind}.provider_create",
            kind=kind,
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=attrs.pop("request_hash", ""),
            attributes=attrs,
            parent_id=parent_id,
        )

    def provider_destroy(self, moid: str, *, reservation_id: str) -> bool:
        """Remove one object the reservation owns (and its dependents); ``False`` if already
        gone. Another reservation's, an untagged or a shared object is refused."""
        stored = self._store.get(moid)
        if stored is None:
            return False
        if stored.reservation_id != reservation_id or stored.kind not in OWNED_KINDS:
            raise InvariantViolationError(
                "refusing to remove an object the state does not own",
                code="foreign_resource",
                details={"moid": moid},
            )
        for dependent in [
            r
            for r in self._store.values()
            if r.parent_id == moid or moid in r.attributes.get("references", ())
        ]:
            if dependent.reservation_id != reservation_id:
                raise InvariantViolationError(
                    "an object of another reservation is attached; not removing",
                    code="resource_in_use",
                    details={"moid": moid},
                )
            self.calls.append((f"{dependent.kind}.destroy", dependent.id))
            self._store.pop(dependent.id, None)
        self.calls.append((f"{stored.kind}.provider_destroy", moid))
        del self._store[moid]
        return True

    # -- network writes -------------------------------------------------------------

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
        attrs = dict(attributes)
        attrs.update(
            {
                "vlan": vlan,
                "vds": self._config.distributed_switch.name,
                "annotation": reservation_id,
                # Security policy defaults: reject promiscuous / MAC change / forged
                # transmits, unless this is a promiscuous mirror destination port group.
                "security": {
                    "allow_promiscuous": promiscuous,
                    "mac_changes": False,
                    "forged_transmits": False,
                },
            }
        )
        return self._add(
            "portgroup.create",
            kind="portgroup",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes=attrs,
        )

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
        attrs = dict(attributes)
        attrs.update({"portgroup": portgroup.id, "references": sorted({portgroup.id})})
        return self._add(
            "nic.bind",
            kind="port_binding",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes=attrs,
            parent_id=vm.id,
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
        attrs = dict(attributes)
        attrs.update(
            {
                "source_portgroup": source.id,
                "annotation": reservation_id,
                "references": sorted({source.id, destination.id}),
            }
        )
        return self._add(
            "mirror.create",
            kind="mirror_session",
            name=name,
            reservation_id=reservation_id,
            tenant=tenant,
            key=key,
            request_hash=request_hash,
            attributes=attrs,
            parent_id=source.id,
        )
