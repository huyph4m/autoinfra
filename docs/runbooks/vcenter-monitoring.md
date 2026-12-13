# Adding a vCenter for monitoring with a read-only account

Owner: platform administrators (`virtualization.manage` and `connection.manage`). Use to register a
VMware vCenter Server as a monitored **virtualization platform** feeding the Virtualization
dashboard (`/virtualization`) and the Operations Dashboard widgets (`/dashboard`).

## Vocabulary and read-only guarantee (amendment A4.3, A4.4; decisions D20(a), D21, D23)

- **Virtualization platform:** one monitored vCenter managing its datacenters, clusters, ESXi
  hosts, datastores, and VMs (or a simulated site provider). Per decision **D21**, a vCenter is
  always called a **virtualization platform** — never a "tenant" ("tenant" refers solely to an
  organisation such as `acme`).
- **Strictly read-only:** the monitoring collector holds only a `VSphereMonitorReader` restricted
  to read-only vSphere calls (`SmartConnect`, `Disconnect`, `ServiceInstance.RetrieveContent`,
  `PropertyCollector.RetrievePropertiesEx`, `PropertyCollector.ContinueRetrievePropertiesEx`,
  `PropertyCollector.CancelRetrievePropertiesEx`, and `EventManager.QueryEvents`). It never clones,
  reconfigures, powers, migrates, snapshots, deletes, or acknowledges alarms on vCenter.
- **No implicit provisioning site:** adding a virtualization platform in the wizard creates a
  `vcenter` connection and a monitoring registration (optionally linked by name to an existing
  inventory site); provisioning sites remain controlled by the inventory YAML and
  `CYBERRANGE_ESXI_REAL_SITES` (decision **D23**).

## 1. Create a least-privilege read-only vCenter service account

In vSphere, create a dedicated monitoring service account (for example
`svc-cyberrange-monitor@vsphere.local`) and assign **only the built-in Read-Only role** on the
vCenter root folder with propagation enabled:

- `System.Anonymous`
- `System.View`
- `System.Read`

Grant **zero** mutating privileges: no `VirtualMachine.*`, `Folder.*`, `Resource.*`, `Datastore.*`,
`Host.*`, `DVSwitch.*`, `DVPortgroup.*`, `Global.ManageCustomFields`, `Global.SetCustomField`, or
`Alarm.Acknowledge` / `Alarm.SetStatus`.

## 2. Supply write-only `secret://` credentials in the service environment

Safety invariants **8** and **13**: never pass a clear-text password to the UI, CLI, or API. Choose
a platform-scoped secret reference such as `secret://vcenter/lab/east` and supply its username and
password through `CR_SECRET_<REF>_USERNAME` and `CR_SECRET_<REF>_PASSWORD` in the service's secret
environment (or mode-`0600` files under `CR_SECRET_DIR`):

- `CR_SECRET_VCENTER_LAB_EAST_USERNAME` — read-only vCenter account name
- `CR_SECRET_VCENTER_LAB_EAST_PASSWORD` — read-only vCenter password (never committed or logged)

Verify that the platform resolves the reference without exposing any secret value:

```bash
cyberrange settings get secret_values
curl -sS "$API/settings/status" -H "$AUTH"
```

## 3. Register the virtualization platform (three-step wizard or API)

### In the web application (`/settings/virtualization/new`)

Open **Settings** (`/settings`) ▸ **Getting started** ▸ **Add a virtualization platform** (or
**Virtualization platforms** ▸ **Add a virtualization platform**):

1. **Step 1 — Type:** Confirm **VMware vCenter** (populated from `GET /virtualization/platform-types`)
   and select **Next**.
2. **Step 2 — Connection & credentials:** Enter the platform display name, `host` or `host:port`
   endpoint (with no URL scheme, path, or user info), keep **Verify TLS certificate** enabled (with
   an optional CA `secret://` reference), optionally link an existing inventory site name, and
   select or enter `secret://vcenter/lab/east`. Select **Test connection** and wait for `OK` before
   selecting **Next**.
3. **Step 3 — Metrics & polling & Finish:** Choose metric groups (capacity is always enabled; VM
   inventory, utilization history, and vCenter alarms & events), set the polling interval (`60` to
   `3600` seconds), choose visibility (`platform_admins`, `shared` with named tenants, or
   `all_tenants`), and select **Finish**. Confirm the modal naming the exact endpoint and the
   read-only guarantee (*"The platform will read from this vCenter. It never changes it."*). The
   wizard creates the connection and platform record, runs the initial poll, and displays the
   discovered clusters, hosts, datastores, and VMs.

### Equivalent REST API flow

```bash
curl -sS "$API/virtualization/platform-types" -H "$AUTH"
curl -sS -X POST "$API/virtualization/probe" -H "$AUTH" -H "Content-Type: application/json" -d '{"kind":"vcenter","endpoint":"vcenter-east.lab.internal:443","credential_ref":"secret://vcenter/lab/east","username":"svc-cyberrange-monitor@vsphere.local","tls_verify":true}'
curl -sS -X POST "$API/connections" -H "$AUTH" -H "Content-Type: application/json" -d '{"name":"lab-east-vcenter-monitor","connection_type":"vcenter","scope":"platform","endpoint":"vcenter-east.lab.internal:443","settings":{"username":"svc-cyberrange-monitor@vsphere.local"},"credential_ref":"secret://vcenter/lab/east","tls_verify":true}'
curl -sS -X POST "$API/virtualization/platforms" -H "$AUTH" -H "Content-Type: application/json" -d '{"name":"lab-east vCenter","kind":"vcenter","connection_id":"$CONNECTION_ID","visibility":"all_tenants","polling_interval_seconds":300,"real_vcenter_opted_in":true,"confirm_endpoint":"vcenter-east.lab.internal:443"}'
curl -sS -X POST "$API/virtualization/platforms/$PLATFORM_ID/poll" -H "$AUTH" -H "Content-Type: application/json" -d '{}'
```

## 4. Verify monitoring polls, dashboards, and ongoing maintenance

Inspect connection state, platform summary, VM inventory, and dashboard read models:

```bash
cyberrange connections list
cyberrange health
curl -sS "$API/virtualization/platforms" -H "$AUTH"
curl -sS "$API/virtualization/summary" -H "$AUTH"
curl -sS "$API/virtualization/vms" -H "$AUTH"
curl -sS "$API/dashboard" -H "$AUTH"
```

- **Credential rotation:** rotate the monitoring service account password without downtime using
  [Credential rotation](credential-rotation.md) (`CR_SECRET_VCENTER_LAB_EAST_V2_PASSWORD` followed
  by `POST /connections/$CONNECTION_ID/rotate`).
- **Removing a monitored platform:** deleting a platform from `/settings/virtualization` or
  `DELETE /virtualization/platforms/$PLATFORM_ID` deletes only the cyber range's platform record,
  stored snapshots, and utilization history; the vCenter itself is never touched.
