# VMware ESXi (vCenter + VDS) provider

The ESXi provider (`cyberrange.providers.esxi`) realises a range on **VMware vCenter with
distributed switches** through the vSphere API (amendment A1). It ships two adapters that
implement the T06 contract under provider name `esxi` (a third, `esxi-telemetry`, is
described below):

- **`esxi-compute`** — clones range VMs from approved vCenter templates onto a
  cluster / resource pool / datastore, reconfigures CPU and memory, snapshots and reverts
  (the range-reset checkpoint), powers VMs on and off, and deletes them.
- **`esxi-network`** — creates one VLAN-tagged distributed port group per topology
  segment on the inventory-named VDS, binds VM NICs to it, and sets up TAP mirrors. It
  **never creates, removes, or structurally alters the distributed switch itself or its
  uplinks.** The one reconfigure it ever makes on the switch is adding or removing a
  range-owned VSPAN port-mirroring session — the only API vSphere offers for a mirror —
  which touches neither the switch's structure nor its uplinks.

- **`esxi-telemetry`** — configures *simulated* evidence collection on the collector VM the
  compute adapter cloned (see "Telemetry" below).

### Normalized operations supported, and the documented gaps

The compute adapter supports `compute.vm.clone`, `compute.workload.{configure,snapshot,
revert,power_on,power_cycle,power_off,delete}` and `compute.snapshot.delete`; the network
adapter supports `network.{segment.create,segment.delete,port.bind,port.unbind,
mirror.create,mirror.delete}`. Everything else in the normalized vocabulary is
**deliberately not offered on ESXi** and is rejected fail-closed (`unsupported_operation`,
no substitution):

- `compute.vm.create` — there is no image path without a template (A1: clone from an
  approved template).
- `compute.container.create` — ESXi has no container primitive; a container node runs
  inside a provisioned VM, which the compiler must model as a host VM.
- `network.route.*`, `network.acl.*`, `network.nat.*` — these are L3-appliance concerns,
  not distributed-port-group configuration.

A compiled plan that still emits one of these for an ESXi site fails closed at execution;
the compile-time check that would catch it earlier belongs to the compiler, not this
provider.

Standalone ESXi hosts and standard vSwitches are out of scope: on connect the client
verifies it is talking to vCenter and that the configured VDS exists, and fails closed
otherwise.

Everything in the test suite runs against `FakeVSphereClient`, an in-repo, deterministic
in-memory vCenter. The only code that reaches a live vCenter is `PyVmomiClient`, and only
when a site is explicitly configured for it; `pyVmomi` is an optional dependency
(`pip install .[esxi]`) imported lazily, so `import cyberrange.providers.esxi` works
without it.

## Telemetry (`esxi-telemetry`, T21)

On vCenter the evidence collector is a VM cloned by the compute adapter; this adapter
implements the telemetry family on top of it so every shipped template compiles on an ESXi
site with only `build_esxi_adapters` registered. It is **simulated**: no collector is
contacted, no guest operation is performed, and no credential or collector configuration
text is held. State is provider-neutral `collector` and `telemetry_source` rows in a
`CollectionStore` (in-memory, not durable) that appear in `adapter.provider_inventory()`.

| Operation | Simulated effect |
|---|---|
| `telemetry.collector.attach` (target = VM name) | adds a `collector` row bound to the VM |
| `telemetry.source.configure` | adds a `telemetry_source` row (`syslog`/`endpoint`/`flow`/`pcap`) for a reservation VM (`node`) or segment (`segment`); `filter`/`correlation` are small maps of identifier keys to booleans, integers or single tokens, never free text |
| `telemetry.collection.start/pause/stop` | sets the collector's `collection` state and `running`; a new session is counted only when starting from not-running; a start key is applied once |
| `telemetry.artifacts.export` | returns deterministic artifact references (name, kind, hash, size, opaque `sim://esxi/...` locator) per source |
| `telemetry.source.remove`, `telemetry.collector.detach`, `lifecycle.cleanup` | list the artifact references in the receipt, then remove the rows (sources first); the VM is untouched |
| `lifecycle.stop` | pauses running collectors; removes nothing |

**Ownership.** The adapter only reads the vSphere inventory. A collector VM must be found
among the reservation's VMs, pass the T19 base guard (reservation tag and annotation), be
fully provisioned, and have been cloned from the approved collector template
(`evidence-collector`, bare or `evidence-collector:<version>`; error `not_a_collector_vm`
otherwise). A VM of another reservation or an unowned VM is refused (`outside_context`),
as is an unknown name or a template (`resource_not_found`). Every later operation and
every removal re-proves the VM against the live inventory; a VM that still exists but is
no longer provably the reservation's blocks the call, and nothing changes. If the VM is
gone, start/configure are refused while pause, stop, export and detach still work so
evidence references are never lost.

**Clone-source record.** `clone_vm` records the approved template the VM was cloned from
next to the reservation tag: on the real client as the `cr.template` custom attribute (the
same scheme as `cr.reservation`), on the fake as the VM row's `template` attribute. Both
clients expose it as the `template` attribute of VM inventory rows. Only the clone path
writes it (the fake refuses to change it afterwards; the real client's reconfigure never
touches it), and a missing or malformed value is dropped, so such a VM is never a
collector. The approved collector template must be named `evidence-collector` or
`evidence-collector:<version>`. The record is a vCenter custom attribute, so a vCenter
administrator could still edit it by hand; the platform's own paths cannot.

**Limitations.** Collection state lives in an in-memory `CollectionStore` and is **lost on
restart**. Reconciliation treats missing telemetry rows as nothing to clean up, never as
leftovers to destroy: the adapter only ever removes rows it can see, and it never destroys
a VM or any other vSphere object (the compute adapter owns VM teardown). Real collector
integration (syslog/flow/PCAP agents in the guest) is a later extension; today nothing is
collected.

## Prerequisites

- **vCenter 7 or 8** managing one or more ESXi clusters. Bare ESXi hosts are unsupported.
- **One existing distributed virtual switch (VDS)** whose name matches the site
  inventory's `distributed_switch.name`. The platform never creates or deletes the VDS or
  its uplinks; it only adds and removes distributed **port groups** on it.
- **A VLAN range trunked on the VDS uplinks** (the physical/upstream switch ports carrying
  the uplinks must permit those VLAN IDs). The range appears in the inventory as
  `distributed_switch.range_vlans`; the network adapter refuses any VLAN outside it.
- **Approved VM templates** prepared in a vCenter folder listed under
  `template_locations`. Only templates found in an approved location can be cloned
  (`template_not_found` otherwise — fail closed, approved content only). Prepare each
  template powered off, with VMware Tools and the guest customization you need baked in.
  **Template naming:** the compiler asks for a template by the image's `name:version`
  (e.g. an image `ubuntu-22.04` version `22.04` is requested as `ubuntu-22.04:22.04`), and
  the adapter looks the name up verbatim. Name the approved vCenter template exactly
  `name:version`, matching the topology's `ImageRef`, or the clone is refused.
- **A parent VM folder** (`range_folder`) and **parent resource pool**
  (`range_resource_pool`) under which each reservation's own folder
  (`cr-<reservation>`) and resource pool (`cr-<reservation>-pool`) are created.
- **Clusters and datastores** with capacity, declared in the inventory, from which
  placement picks a target for each clone.

### Minimal vCenter service-account privileges (amendment A1)

Grant only what the adapters use:

- Clone / reconfigure / power / snapshot / delete VMs **in the range folder**.
- Create / delete folders and resource pools **under the range parent**.
- Create / modify / delete **distributed port groups** and **port-mirroring sessions** on
  the **named VDS** (no privilege to create, reconfigure, or delete the VDS itself).
- Read inventory (for reconciliation) and read/set the custom attributes used as the
  reservation ownership tag.

No datacenter-wide administrator rights are required or wanted.

## Configuration

An ESXi site is declared in the inventory YAML (see
`src/cyberrange/inventory/samples/esxi-single-site.yaml`). The connection carries only an
endpoint name and a **secret reference** — never a credential value:

```yaml
provider: esxi
esxi:
  vcenter:
    endpoint: vcenter-east.lab.example.internal
    credentials: {ref: "secret://sites/lab-east/vcenter-service-account"}
    verify_tls: true            # TLS verification is on by default
  datacenter: dc-east
  clusters:    [{name: range-cluster-a, vcpu: 256, memory_mb: 1048576}]
  datastores:  [{name: ds-range-01, free_gb: 8000, clusters: [range-cluster-a]}]
  template_locations: [{name: approved, folder: /dc-east/vm/templates/approved}]
  range_folder:        /dc-east/vm/cyber-range
  range_resource_pool: /dc-east/host/range-cluster-a/Resources/cyber-range
  distributed_switch:
    name: vds-range
    mirroring_sessions_allowed: true   # false -> TAP uses a promiscuous port group
    range_vlans: [{first: 2000, last: 2999}]
```

### Credentials

The secret reference is resolved to a username and password **at the site agent, at
connect time**, from environment variables, and nothing keeps them afterward. The variable
names are derived from the reference (upper-cased, non-alphanumeric runs collapsed to `_`,
with `_USERNAME` / `_PASSWORD` suffixes). For the reference above:

```
CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_USERNAME=svc-cyberrange
CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD=...        # never commit this
```

`env_var_names(secret_ref)` returns the exact pair. Credentials never appear in a
topology, plan, receipt, log line, or test; `VSphereCredentials` redacts its password in
every `repr`/`str`.

## Placement

The compiler chooses a cluster and datastore from the site inventory (capacity and
free-space accounting) and passes them to the clone as `hints` (`cluster`, `datastore`).
The compute adapter validates them against the inventory — the cluster must exist, the
datastore must exist and must be mounted by the chosen cluster — and refuses otherwise
(`placement_rejected`, fail closed). The VM is then cloned onto that datastore and into the
reservation's resource pool (under `range_resource_pool`), not the template's datastore.

## Reconciliation

`client.inventory()` returns provider truth for the whole site: the reservation's VMs and
their snapshots, its folders and resource pools, its distributed port groups (by `cr-`
prefix) and VSPAN mirror sessions, plus the shared, unowned objects (the VDS, its uplink
port groups, the approved templates) projected to stable identity only. Ownership is read
from the reservation custom attribute (VMs, folders, pools, port groups) or from the
reservation packed into the snapshot / mirror-session description. Teardown dispatches by
kind: a VM is powered off then destroyed, a snapshot removed (without its children), a port
group destroyed, a NIC binding removed, and a mirror session removed by a scoped VSPAN
reconfigure that touches only that session.

## Ownership and teardown

Every reservation object carries the reservation ID: VMs live in the reservation's folder
and carry it as a custom attribute / annotation; port groups and mirror sessions carry the
`cr-<reservation>-` name prefix and the annotation. Before any destructive call the adapter
re-proves ownership from both the folder/tag and the name prefix, and refuses
(`outside_context`) otherwise. Cleanup enumerates only the reservation's objects and
refuses to remove a port group still attached to a VM outside the reservation
(`resource_in_use`). A clone sets the reservation tag **as part of the clone**, so a
provider timeout never leaves an untagged orphan: a retry with the same idempotency key
finds the VM and completes instead of cloning again.

## Provider timeouts (plan §9)

`PyVmomiClient.wait_for_task` bounds every vSphere task by the call's `timeout_seconds`. A
task error becomes a `failed` receipt (`provider_error`); exceeding the deadline becomes a
`timed_out` receipt whose `resources_created` truthfully lists what already exists, so the
workflow engine can reconcile from provider inventory and retry within budget with the same
key. The adapter also exposes `client.inventory()` for reconciliation.

## Running against a live vCenter (opt-in)

Tests never contact real infrastructure unless explicitly opted in. To drive a real
vCenter from code:

```python
from cyberrange.inventory import sample_inventory
from cyberrange.providers.esxi import PyVmomiClient, build_esxi_adapters

config = sample_inventory("esxi").site("lab-east").esxi
client = PyVmomiClient(config, site="lab-east")  # reads credentials from the environment
client.connect()  # verifies vCenter + VDS, fails closed
site = build_esxi_adapters(client, clock=clock, ids=ids, audit=audit, approve=approve)
```

### Through the API (T30)

The API composition root (`cyberrange.api.create_app`) builds one composition per
inventory site. An ESXi site uses `FakeVSphereClient` **unless** it is explicitly opted in
to the real client; there is never a silent fallback either way:

```python
from cyberrange.api.settings import EsxiSiteSettings, Settings

settings = Settings(
    inventory_file="/etc/cyberrange/inventory.yaml",  # site entry has provider: esxi
    esxi_sites={"lab-east": EsxiSiteSettings(client="pyvmomi", allow_real_vcenter=True)},
)
```

The environment equivalent is `CYBERRANGE_ESXI_REAL_SITES=lab-east` (comma-separated). The
`pyvmomi` extra must be installed and the credential variables above must be set. Startup
refuses, with a stable code, an opt-in without `allow_real_vcenter`
(`real_vcenter_not_opted_in`), an opt-in for a site that is not ESXi or not in the
inventory (`not_an_esxi_site`, `unknown_esxi_site`), a credential that is not a `secret://`
reference (`invalid_credential_reference`), unresolved credentials
(`credential_unresolved`), and a vCenter without the named VDS (`vds_not_found`). The client
connects during startup, so the API does not come up until vCenter answers.

Inside a composition, simulated stimulus engines and planted range nodes live in an
in-memory overlay (`cyberrange.adapters.backend.OverlayBackend`) that can never replace or
remove a vCenter-backed row; several sites are merged by `SiteRoutedBackend`, which routes
every new row to its reservation's own site. On ESXi sites the compiler also plans a
`compute.vm.clone` of the approved `evidence-collector` image for each collector node (T31).

The end-to-end live smoke test is owned by T18 and is gated behind an opt-in environment
variable; it is the only path that mutates a real vCenter, and it cleans up every object it
creates. For local development and the whole automated suite, build a `FakeVSphereClient`
instead (see `cyberrange.providers.esxi.testing`).

## vCenter under IaC (T57)

On sites wired with `vcenter_iac` (see `cyberrange.providers.esxi.compose`), node creation and
destruction go through the IaC runner instead of direct client calls. The vSphere starter
definitions (`cyberrange.catalog.vsphere_starters`, version 1.1.0 beside the simulated 1.0.0
with the same IDs and parameter schemas) carry a simulated implementation and an OpenTofu one
(`hashicorp/vsphere` 2.9.1).

- **Operations** (power, suspend, resume, snapshot, reset, delete) act only on machines that
  carry the reservation tag and appear in the receipts; an untagged or unknown object is
  `already_absent`, never touched. Suspend and resume are declared in the ESXi manifest only
  for IaC-wired sites (`esxi_compute_manifest(suspend=True)`); the default manifest is unchanged.
- **Verification** runs twice with the same rules (`verify_plan` before apply through
  `PlanVerifiedEngine`, `verify_inventory` on read-back after): a shared port group, a VLAN
  outside the pool, merged planes, and an uplink or route without an approved egress rule are
  each rejected.
- **Teardown order**: VM delete (its NICs go with it), port groups, then VLAN release.
  Resources the engine destroyed are recorded as released so reconcile reports nothing missing.
  A failed engine destroy is retried under a derived key and then compensated by delete by
  receipt, only for resources in that reservation's receipts.
- **Access**: `AccessService` bridges grants to the WireGuard gateway adapter
  (`access_gateway.GatewayGrantPeers`) so `peer_present` is truthful; a `vpn_gateway` connection
  probe is registered on the connection service and never reaches the network by default.

The live run is the opt-in test `tests/e2e/test_live_vcenter_iac.py`; see
`docs/runbooks/vcenter.md`.

## Read-only vCenter monitoring (`VSphereMonitorReader`, T74 / amendment A4.4)

Virtualization monitoring reads inventory, capacity, utilization, triggered alarms, and recent
events from a monitored **virtualization platform** (one vCenter managing clusters, ESXi hosts,
datastores, and VMs) through `VSphereMonitorReader` (`connect()` and `snapshot()`):

- **`FakeVSphereMonitorReader`** — deterministic, sorted in-memory reader used in tests and
  default composition (including `FakeVSphereMonitorReader.from_fake_client(client)` for an
  ESXi site backed by `FakeVSphereClient`), always marking snapshots `simulated=True`.
- **`PyVmomiMonitorReader`** — lazy `pyVmomi` reader that collects clusters, hosts, datastores,
  resource pools, non-template VMs (folder path from the parent chain, provisioned and used
  storage from committed + uncommitted bytes, running time since power-on, guest OS/tools state,
  and cyber-range `cr.reservation` / annotation tag), triggered alarms, and screened events.
  It reads in bounded pages through `PropertyCollector.RetrievePropertiesEx` and
  `ContinueRetrievePropertiesEx` within a clock-bounded timeout, flags truncated polls with
  `partial=True` (cancelling the cursor via `CancelRetrievePropertiesEx` and never presenting a
  partial poll as complete), shares an existing connected `PyVmomiClient` session when attached
  to a configured ESXi site, and tolerates disconnected hosts and VMs without guest tools.

### Minimal read-only vCenter privileges for monitoring

A monitor-only vCenter service account requires **only the built-in vSphere Read-Only role**
assigned on the vCenter root folder (with propagation enabled):

- `System.Anonymous`
- `System.View`
- `System.Read`

Under `System.View` and `System.Read`, vCenter permits `ServiceInstance.RetrieveContent`,
`PropertyCollector.RetrievePropertiesEx` / `ContinueRetrievePropertiesEx` /
`CancelRetrievePropertiesEx` (including reading existing `customFieldsManager.field` definitions,
`customValue` tags, and `triggeredAlarmState`), and `EventManager.QueryEvents`.

**Grant zero mutating privileges to a monitoring account:**

- No `VirtualMachine.*` provisioning, reconfigure, power, snapshot, or guest operations.
- No `Folder.*`, `Resource.*`, `Datastore.*`, `Host.*`, or `DVSwitch.*` / `DVPortgroup.*` writes.
- No `Global.ManageCustomFields` or `Global.SetCustomField` (monitoring reads existing tags only).
- No `Alarm.Acknowledge` or `Alarm.SetStatus` (monitoring never modifies or acknowledges alarms).

Every vSphere call `PyVmomiMonitorReader` can invoke is enforced by test against
`READ_ONLY_VSPHERE_CALLS` (`SmartConnect`, `Disconnect`, `ServiceInstance.RetrieveContent`,
`PropertyCollector.RetrievePropertiesEx`, `PropertyCollector.ContinueRetrievePropertiesEx`,
`PropertyCollector.CancelRetrievePropertiesEx`, and `EventManager.QueryEvents`).

### Opt-in live read-only poll test

`tests/providers/esxi/test_live_vcenter_monitor.py` is skipped in all default gates unless
explicitly opted in with `CYBERRANGE_LIVE_VCENTER_MONITOR=1`, a valid `host` or `host:port`
in `CYBERRANGE_LIVE_VCENTER_ENDPOINT`, a `secret://` reference in
`CYBERRANGE_LIVE_VCENTER_CREDENTIAL_REF` (with its matching `CR_SECRET_*_USERNAME` and
`CR_SECRET_*_PASSWORD` variables set), and the optional `pyvmomi` extra installed.
