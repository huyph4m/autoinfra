# Live vCenter smoke test (opt-in)

`tests/e2e/test_live_vcenter_smoke.py` provisions one small template on a **vCenter site with a
distributed switch** (amendment A1: standalone ESXi hosts and standard switches are not
supported) and fully deprovisions it. It is the only test that mutates real infrastructure.

- It is **skipped** unless every condition below holds. CI sets none of them, so it never runs
  there by default.
- It creates only objects named for its own reservation (a VM folder and resource pool, cloned
  VMs, distributed port groups with VLANs from the site's range) and removes them all through
  the range lifecycle. Whatever fails, a `finally` block tears the range down or releases the
  reservation and then asserts that nothing owned by the reservation remains. If something does
  remain, the failure (whatever else was in flight) carries a `LEFTOVERS:` note naming the
  objects; remove those, and only those, by hand.
- It never modifies the distributed switch itself.
- It has **not been run** by the project; the first run is yours.

## Before you run it

1. A service account with only the privileges in amendment A1: clone, reconfigure, power,
   snapshot and delete VMs in the range folder; create and delete folders and resource pools
   under the range parent; create, modify and delete distributed port groups and mirroring
   sessions on the named switch.
2. In vCenter, the approved templates the compiler asks for, named `name:version` for each
   catalog image of the template you will use (`inline-dut` needs the generator, DUT and target
   images and the `evidence-collector` template), and a VLAN range reserved for the site.
3. An inventory file describing the site as `provider: esxi` (see `docs/providers/esxi.md` for
   the shape: vCenter endpoint, credential reference, cluster, datastore, range folder, range
   resource pool, distributed switch, VLAN range). TLS verification is on; the vCenter
   certificate must verify against the host's trust store.
4. The optional extra installed: `pip install '.[esxi]'`.
5. The compiler plans the evidence-collector VM clone on ESXi sites (T31), which the telemetry
   adapter needs. If a build ever stops planning it, the test **skips itself** with that reason
   before provisioning anything. The test also asserts the plan was placed on the opted-in site,
   so a mixed inventory cannot make it pass vacuously on a mock site.

## Run it

Credentials come from the environment only, never a file in the repository. The variable names
come from the site's credential reference: for `secret://sites/lab-east/vcenter-service-account`
they are the two below. `python -c` prints the exact pair for your reference.

```bash
python -c "from cyberrange.providers.esxi import env_var_names; from cyberrange.domain import SecretRef; print(env_var_names(SecretRef(ref='secret://sites/lab-east/vcenter-service-account')))"
```

Then, from the repository root, in a shell where nothing else is exported:

```bash
export CYBERRANGE_LIVE_VCENTER=1                               # the explicit opt-in
export CYBERRANGE_ESXI_REAL_SITES=lab-east                     # exactly one vCenter site
export CYBERRANGE_INVENTORY_FILE=/path/to/inventory.yaml       # that site, provider: esxi
export CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_USERNAME='svc-cyberrange'
read -rs CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD
export CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD
python -m pytest tests/e2e/test_live_vcenter_smoke.py -rs -v
```

Optional: `CYBERRANGE_LIVE_TEMPLATE=<template id>` to use a template other than `inline-dut`.

`-rs` prints the skip reason. The gate checks, in order: the opt-in value is exactly `1`,
exactly one site is named, the inventory file exists and describes that site as ESXi, both
credential variables are set, and `pyVmomi` is importable. The reason names the first thing
missing and never prints a credential value.

## What a pass means

The range reached `active` (readiness verified, checkpoint recorded), its resources reconciled
with its receipts, teardown archived it with a clean reconciliation, and no object owned by the
reservation remained. It does not mean the platform is production-ready on that site: no
traffic is generated, no appliance is in the path, and one template ran once.

## If it fails or is interrupted

- Run `cyberrange reconcile` with the same environment variables (it connects to the site named
  in `CYBERRANGE_ESXI_REAL_SITES`). It lists anything still owned by a reservation. The smoke
  test keeps its state in memory, so after an interruption the control plane has forgotten the
  reservation and reconcile reports the leftovers as orphans. It only reports; the platform
  will not remove them.
- Orphans are removed by a vCenter administrator, after confirming the object names carry the
  smoke reservation's ID (`cr-res_...`) and nobody uses them. Never remove anything that is not
  named for a reservation.

The test body also runs on every test run against the in-repo fake vCenter
(`tests/e2e/test_live_smoke_rehearsal.py`), so the logic is exercised without infrastructure.
