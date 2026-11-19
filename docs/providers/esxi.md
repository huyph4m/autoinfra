# VMware ESXi (vCenter + VDS) provider

The ESXi provider (`cyberrange.providers.esxi`) realises a range on **VMware vCenter with
distributed switches** through the vSphere API (amendment A1). It ships two adapters that
implement the T06 contract under provider name `esxi`:

- **`esxi-compute`** — clones range VMs from approved vCenter templates onto a
  cluster / resource pool / datastore, reconfigures CPU and memory, snapshots and reverts
  (the range-reset checkpoint), powers VMs on and off, and deletes them.
- **`esxi-network`** — creates one VLAN-tagged distributed port group per topology
  segment on the inventory-named VDS, binds VM NICs to it, and sets up TAP mirrors. It
  **never** creates, reconfigures, or removes a distributed switch or its uplinks.

Standalone ESXi hosts and standard vSwitches are out of scope: on connect the client
verifies it is talking to vCenter and that the configured VDS exists, and fails closed
otherwise.

Everything in the test suite runs against `FakeVSphereClient`, an in-repo, deterministic
in-memory vCenter. The only code that reaches a live vCenter is `PyVmomiClient`, and only
when a site is explicitly configured for it; `pyVmomi` is an optional dependency
(`pip install .[esxi]`) imported lazily, so `import cyberrange.providers.esxi` works
without it.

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

The end-to-end live smoke test is owned by T18 and is gated behind an opt-in environment
variable; it is the only path that mutates a real vCenter, and it cleans up every object it
creates. For local development and the whole automated suite, build a `FakeVSphereClient`
instead (see `cyberrange.providers.esxi.testing`).
