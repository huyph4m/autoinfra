"""ESXi compute adapter: clone-from-template, reconfigure, snapshot/revert, power, delete.

Every VM is placed in the reservation's folder and resource pool (created once per
reservation, on the first clone) and carries the reservation ID and idempotency key as
part of the clone, so a retried create finds its own VM instead of cloning a second one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cyberrange.adapters import (
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    Call,
    ComputeAdapter,
    ErrorCode,
    ProviderResource,
)
from cyberrange.domain import NotFoundError, derive_key
from cyberrange.providers.esxi.base import EsxiAdapter
from cyberrange.providers.esxi.iac import IacRealiser
from cyberrange.providers.esxi.manifests import TEMPLATE_NOT_FOUND
from cyberrange.providers.esxi.templates import TemplateMap
from cyberrange.providers.esxi.verify import NetworkPolicy

_SIZING = ("cpu", "memory_mb", "disk_gb")
_RESTORED = ("cpu", "memory_mb", "disk_gb", "settings", "power")


def _folder_name(reservation_id: str) -> str:
    return f"cr-{reservation_id}"


def _pool_name(reservation_id: str) -> str:
    return f"cr-{reservation_id}-pool"


class EsxiComputeAdapter(EsxiAdapter, ComputeAdapter):
    """Compute family on vCenter. ``KINDS`` is cleanup order: a VM's snapshots go first,
    then the VM, then the (empty) resource pool and folder."""

    KINDS = ("snapshot", "vm", "resource_pool", "folder")

    def __init__(
        self,
        *,
        templates: TemplateMap | None = None,
        iac: IacRealiser | None = None,
        network_policy: NetworkPolicy | None = None,
        holding_network: str | None = None,
        os_customizer: Any | None = None,
        **base: Any,
    ) -> None:
        super().__init__(iac=iac, network_policy=network_policy, **base)
        self.templates = templates or TemplateMap(self.client)
        self._holding_network = holding_network
        self._os_customizer = os_customizer

    # -- placement scaffolding ------------------------------------------------------

    def _ensure_folder(self, call: Call) -> ProviderResource:
        name = _folder_name(call.reservation_id)
        return self.create(
            call,
            kind="folder",
            name=name,
            shared=True,
            make=lambda: self.client.create_folder(
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
            ),
        )

    def _ensure_pool(self, call: Call) -> ProviderResource:
        name = _pool_name(call.reservation_id)
        return self.create(
            call,
            kind="resource_pool",
            name=name,
            shared=True,
            make=lambda: self.client.create_resource_pool(
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
            ),
        )

    def _template(self, call: Call) -> ProviderResource:
        name = call.typed_param("template", str)
        try:
            return self.client.find_template(name)
        except NotFoundError as exc:
            raise AdapterRejectedError(
                "clone refused: the template is not an approved template at this site",
                code=TEMPLATE_NOT_FOUND,
                details={"template": name},
            ) from exc

    def _sizing(self, call: Call) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name in _SIZING:
            value = call.param(name, None)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise AdapterRejectedError(
                    f"{name} must be a positive integer",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"parameter": name},
                )
            out[name] = value
        return out

    # -- handlers -------------------------------------------------------------------

    def _placement(self, call: Call) -> tuple[str | None, str | None]:
        """Validate the compiler's ``hints`` (``cluster``, ``datastore``) against the site
        inventory and return them. Fails closed on an unknown cluster, an unknown
        datastore, or a datastore not mounted by the chosen cluster (plan §7, amendment
        A1: the clone is placed on the datastore chosen at placement)."""
        hints = call.param("hints", {})
        if not isinstance(hints, Mapping):
            raise AdapterRejectedError("hints must be a map", code=ErrorCode.INVALID_PARAMETERS)
        cluster = hints.get("cluster")
        datastore = hints.get("datastore")
        config = self.client.config
        if cluster is not None and cluster not in {c.name for c in config.clusters}:
            raise AdapterRejectedError(
                "placement names a cluster that is not in the site inventory",
                code=ErrorCode.PLACEMENT_REJECTED,
                details={"cluster": cluster},
            )
        if datastore is not None:
            store = next((d for d in config.datastores if d.name == datastore), None)
            if store is None:
                raise AdapterRejectedError(
                    "placement names a datastore that is not in the site inventory",
                    code=ErrorCode.PLACEMENT_REJECTED,
                    details={"datastore": datastore},
                )
            if cluster is not None and cluster not in store.clusters:
                raise AdapterRejectedError(
                    "placement datastore is not mounted by the chosen cluster",
                    code=ErrorCode.PLACEMENT_REJECTED,
                    details={"datastore": datastore, "cluster": cluster},
                )
        return cluster, datastore

    def do_compute_vm_clone(self, call: Call) -> None:
        binding = self.iac_binding(call, call.target)
        if binding is not None:
            self._realise(call, binding)
            return
        template = self._template(call)
        cluster, datastore = self._placement(call)
        folder = self._ensure_folder(call)
        pool = self._ensure_pool(call)
        attrs: dict[str, Any] = {**self._sizing(call), "power": "off"}
        os_name = call.param("os", None)
        if os_name is not None:
            attrs["os"] = call.typed_param("os", str)
        if call.param("linked", None) is not None:
            attrs["linked"] = call.typed_param("linked", bool)
        name = call.target
        self.create(
            call,
            kind="vm",
            name=name,
            make=lambda: self.client.clone_vm(
                name=name,
                template=template,
                folder=folder.id,
                resource_pool=pool.id,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes=attrs,
                datastore=datastore,
                cluster=cluster,
            ),
        )

    def bind_iac(
        self,
        iac: IacRealiser,
        network_policy: NetworkPolicy | None = None,
        *,
        template_aliases: Mapping[str, str] | None = None,
        holding_network: str | None = None,
    ) -> None:
        super().bind_iac(iac, network_policy)
        self.templates = TemplateMap(self.client, template_aliases)
        self._holding_network = holding_network

    # -- the IaC path: the engine creates, the adapter scaffolds, resolves and verifies ---

    def _realise(self, call: Call, binding: Any) -> None:
        """Realise a definition-backed node: scaffold the reservation's folder and pool,
        map the definition's image reference to an approved template, hand the engine the
        placement and tag it must write, then read the machine back and verify the network.
        The adapter issues no clone of its own here."""
        assert self.iac is not None
        node = call.target
        template = self.templates.for_binding(binding)
        cluster, datastore = self._placement(call)
        folder = self._ensure_folder(call)
        pool = self._ensure_pool(call)
        config = self.client.config
        vsphere: dict[str, Any] = {
            "reservation": call.reservation_id,
            "datacenter": config.datacenter,
            "folder": f"{config.range_folder}/{folder.name}",
            "folder_id": folder.id,
            "resource_pool_id": pool.id,
            "template": template.name,
            "tag_fields": dict(self.client.tag_field_keys()),
        }
        if cluster is not None:
            vsphere["cluster"] = cluster
        if datastore is not None:
            vsphere["datastore"] = datastore
        if self._holding_network is not None:
            vsphere["holding_network"] = self._holding_network
        from cyberrange.connections.secrets import tenant_segment
        from cyberrange.domain import canonical_hash

        digest = canonical_hash([call.reservation_id, node]).removeprefix("sha256:")[:16]
        reference = f"secret://tenants/{tenant_segment(call.context.tenant)}/nodes/{digest}"
        bound = binding.evolve(
            context={**binding.context, "vsphere": vsphere, "credential_reference": reference}
        )
        receipt = self.iac.run(call, bound, apply=True)
        vm = self._recorded_vm(call, node)
        if vm is not None:
            call.record_created(vm)
        self.iac.raise_for(receipt)
        vm = self.readback(call, node, ("vm",))
        call.record_created(vm)
        self.require_verified(call)
        call.outputs["node"] = receipt.node
        call.outputs["engine"] = receipt.engine
        call.outputs["console_reference"] = self.client.console_reference(vm)
        call.outputs.update({f"output_{k}": v for k, v in sorted(receipt.outputs.items())})

    def _recorded_vm(self, call: Call, node: str) -> ProviderResource | None:
        """The node's machine, when the IaC receipts record one and vCenter shows it tagged."""
        recorded = {
            v.name for r in self.iac_receipts(call, node) for v in r.existing if v.kind == "vm"
        }
        for row in self.client.inventory(call.reservation_id):
            if row.kind == "vm" and row.name in recorded and row.name == node:
                return row
        return None

    def iac_receipts(self, call: Call, node: str) -> tuple[Any, ...]:
        return () if self.iac is None else self.iac.receipts(call, node)

    def recorded_machines(self, call: Call, node: str) -> list[ProviderResource]:
        """The machines this reservation's receipts record for ``node`` and vCenter still
        shows, tagged and annotated for the reservation: the only machines the adapter may
        delete when the engine's destroy fails. Matches the IaC receipts (by name) and the
        adapter's own succeeded receipts (by managed-object ID)."""
        by_name = {
            v.name for r in self.iac_receipts(call, node) for v in r.existing if v.kind == "vm"
        }
        by_id = {
            ref.id
            for rec in self.receipt_store.receipts(reservation_id=call.reservation_id)
            for ref in rec.resources_created
            if ref.kind == "vm"
        } - {
            ref.id
            for rec in self.receipt_store.receipts(reservation_id=call.reservation_id)
            for ref in rec.resources_released
        }
        found = []
        for row in self.client.inventory(call.reservation_id):
            if row.kind != "vm" or row.name != node:
                continue
            if row.name in by_name or row.id in by_id:
                found.append(row)
        return found

    def _compensate(self, call: Call, node: str) -> list[ProviderResource]:
        """Delete by receipt, and only that: the machines the reservation's receipts record
        for the node, each proven to carry this reservation's tag. Nothing else in the folder
        or pool, tagged or not, is touched."""
        removed: list[ProviderResource] = []
        for row in self.recorded_machines(call, node):
            self.destroy(call, [row])  # proves ownership of the machine and each dependent
            removed.append(row)
        return removed

    def _ready(self, call: Call) -> ProviderResource:
        vm = self.resolve(call, ("vm",))
        if vm.state != "present":
            raise AdapterRejectedError(
                "VM is not completely provisioned",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": vm.id, "state": vm.state},
            )
        return vm

    def do_compute_workload_configure(self, call: Call) -> None:
        vm = self._ready(call)
        changes = self._sizing(call)
        settings = call.param("settings", None)
        if settings is not None:
            changes["settings"] = call.typed_param("settings", dict)
        self.update(call, vm, lambda: self.client.reconfigure_vm(vm.id, attributes=changes))

    def do_compute_workload_customize_os(self, call: Call) -> None:
        from cyberrange.domain import CyberRangeError, NodeDefinitionPin

        vm = self._ready(call)
        mode = call.typed_param("mode", str)
        def_id = call.typed_param("definition_id", str)
        def_ver = call.typed_param("definition_version", str)
        def_digest = call.typed_param("definition_digest", str)
        os_family = str(call.param("os_family", "linux"))
        if self._os_customizer is not None:
            pin = NodeDefinitionPin(id=def_id, version=def_ver, digest=def_digest)
            try:
                report = self._os_customizer.run_for_vm(
                    pin=pin,
                    tenant=call.context.tenant,
                    reservation_id=call.reservation_id,
                    node_id=call.target or vm.name,
                    vm_name=vm.name,
                    actor=call.context.actor,
                )
            except CyberRangeError as exc:
                raise AdapterFailedError(
                    str(exc),
                    code=exc.code,
                    details={"node": call.target or vm.name, "mode": mode},
                ) from None
            if report.status != "succeeded":
                raise AdapterFailedError(
                    report.error_message or "in-OS customization failed",
                    code=report.error_code or "os_customization_failed",
                    details={"execution_id": report.execution_id, "mode": mode},
                )
            summary = {
                "execution_id": report.execution_id,
                "mode": report.mode.value,
                "os_family": report.os_family.value,
                "status": report.status,
                "steps_executed": len(report.steps),
                "summary": report.summary,
            }
        else:
            summary = {
                "execution_id": f"esxi_sim_{call.key[:16]}",
                "mode": mode,
                "os_family": os_family,
                "status": "succeeded",
                "steps_executed": 1,
                "summary": f"Simulated {mode} OS customization applied to {vm.name}.",
            }
        self.update(
            call,
            vm,
            lambda: self.client.reconfigure_vm(vm.id, attributes={"os_customization": summary}),
        )
        call.outputs.update(summary)

    def do_compute_workload_snapshot(self, call: Call) -> None:
        vm = self._ready(call)
        snapshot = call.typed_param("snapshot", str)
        recorded = {k: vm.attributes[k] for k in _RESTORED if k in vm.attributes}
        recorded["running"] = vm.running
        name = f"{vm.name}@{snapshot}"
        self.create(
            call,
            kind="snapshot",
            name=name,
            make=lambda: self.client.create_snapshot(
                vm=vm,
                name=name,
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
                key=call.key,
                request_hash=call.request.payload_hash(),
                attributes={"snapshot": snapshot, "recorded": recorded},
            ),
        )

    def do_compute_workload_revert(self, call: Call) -> None:
        vm = self._ready(call)
        name = f"{vm.name}@{call.typed_param('snapshot', str)}"
        snap = self.resolve(call, ("snapshot",), name=name)
        recorded = dict(snap.attributes["recorded"])
        self.update(call, vm, lambda: self.client.revert_vm(vm, snap, recorded))
        call.outputs["reverted_to"] = snap.id

    def do_compute_snapshot_delete(self, call: Call) -> None:
        vm = self.resolve(call, ("vm",))
        name = f"{vm.name}@{call.typed_param('snapshot', str)}"
        snap = self._by_name(call, name, ("snapshot",))
        if snap is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [snap])

    def _power(self, call: Call, running: bool, power: str) -> None:
        vm = self._ready(call)
        self.update(call, vm, lambda: self.client.set_power(vm.id, running=running, power=power))

    def do_compute_workload_power_on(self, call: Call) -> None:
        self._power(call, True, "on")

    def do_compute_workload_power_cycle(self, call: Call) -> None:
        self._power(call, True, "on")

    def do_compute_workload_suspend(self, call: Call) -> None:
        """Only a running machine suspends; an already suspended one is left as it is."""
        vm = self._ready(call)
        if vm.attributes.get("power") == "suspended":
            call.outputs["already_suspended"] = True
            return
        if not vm.running:
            raise AdapterRejectedError(
                "only a running machine can be suspended",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": vm.id, "power": vm.attributes.get("power")},
            )
        self.update(
            call, vm, lambda: self.client.set_power(vm.id, running=False, power="suspended")
        )

    def do_compute_workload_resume(self, call: Call) -> None:
        """A suspended machine runs again; a running one is left as it is; a powered-off one
        is refused rather than silently started."""
        vm = self._ready(call)
        power = vm.attributes.get("power")
        if power == "suspended":
            self.update(call, vm, lambda: self.client.set_power(vm.id, running=True, power="on"))
        elif vm.running:
            call.outputs["already_running"] = True
        else:
            raise AdapterRejectedError(
                "only a suspended machine can be resumed",
                code=ErrorCode.RESOURCE_NOT_READY,
                details={"resource_id": vm.id, "power": power},
            )

    def do_compute_workload_power_off(self, call: Call) -> None:
        """Absent-tolerant and idempotent, like ``delete``: a VM that was never created is
        ``already_absent``; a partial one is powered off. Ownership is still enforced by
        ``update`` (another reservation's VM is refused)."""
        vm = self.find(call, ("vm",))
        if vm is None:
            call.outputs["already_absent"] = True
            return
        self.update(call, vm, lambda: self.client.set_power(vm.id, running=False, power="off"))

    def _destroy_by_engine(self, call: Call, node: str, binding: Any) -> None:
        """Destroy a node through its engine (from its recorded state only). If the engine's
        destroy fails, compensate by deleting the machines the receipts record, then let the
        engine finish (it now has less to remove); what neither could remove is reported."""
        assert self.iac is not None
        footprint = self.footprint(self.recorded_machines(call, node))
        failure: Exception | None = None
        try:
            receipt = self.iac.run(call, binding, apply=False)
            call.outputs["engine_removed"] = len(receipt.removed)
            self.iac.raise_for(receipt)
        except (AdapterFailedError, AdapterTimeoutError) as exc:
            failure = exc
        if failure is None:
            self._require_gone(call, node)
            self.record_gone(call, footprint)
            return
        removed = self._compensate(call, node)
        for row in removed:
            call.record_released(row)
        call.outputs["compensated"] = [r.id for r in removed]
        retry = self.iac.run(
            call, binding, apply=False, key=derive_key("esxi-compensate", call.key, node)
        )
        try:
            self.iac.raise_for(retry)
        except (AdapterFailedError, AdapterTimeoutError) as exc:
            raise AdapterFailedError(
                "the engine's destroy failed; the machines in the receipts were deleted, but "
                "the engine still reports resources for this node",
                code="destroy_failed",
                retryable=True,
                details={"compensated": [r.id for r in removed], "cause": exc.code},
                operator_action="retry the delete; the engine state still lists the node",
            ) from failure
        self._require_gone(call, node)
        self.record_gone(call, footprint)

    def _require_gone(self, call: Call, node: str) -> None:
        left = [
            r.id
            for r in self.client.inventory(call.reservation_id)
            if r.kind == "vm" and r.name == node
        ]
        if left:
            raise AdapterFailedError(
                "the engine reported the node destroyed but vCenter still shows its machine",
                code="destroy_failed",
                retryable=True,
                details={"remaining": left},
                operator_action="retry the delete or clean up the reservation",
            )

    def do_compute_workload_delete(self, call: Call) -> None:
        node = call.resource.name if call.resource is not None else call.target
        binding = self.iac_binding(call, node)
        if binding is not None and self.iac is not None and self.iac.has_state(call, node):
            self._destroy_by_engine(call, node, binding)
            return
        vm = self.find(call, ("vm",))
        if vm is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [vm])
