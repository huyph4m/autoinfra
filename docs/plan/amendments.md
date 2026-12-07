# Amendments to the implementation plan

Decisions by the project owner that override `implementation-plan.md` where they
conflict. Newest last. Cite as "amendment A1" etc.

## A1 — VMware ESXi is the infrastructure provider (2026-11-17)

Closes the plan's open decision "select the first supported compute and network
providers" (§14) and fixes the "one virtual compute and network provider path" of §4.5
step 2 and §13 phase 2.

- Provisioning and deprovisioning of range infrastructure targets **VMware ESXi hosts
  managed by vCenter**, through the vSphere API (pyVmomi). The environment is vCenter
  with **distributed switches only**; standalone-host and standard-vSwitch paths are out
  of scope.
- Compute: VMs are cloned from approved vCenter templates onto a cluster/resource pool
  and datastore chosen at placement. Power, snapshot, revert (range reset), reconfigure,
  and destroy are supported. Each range's VMs live in a dedicated VM folder and resource
  pool named after the reservation and carry the reservation ID as a custom
  attribute/annotation, which is how the adapter proves ownership before any destructive
  call.
- Network: the platform never creates or removes distributed switches. On an existing,
  inventory-named VDS it creates one **distributed port group per topology segment**,
  VLAN-tagged from the site's allocated VLAN range, named with the reservation ID.
  TAP/SPAN links use a VDS port-mirroring session (or a promiscuous port group where the
  site inventory says mirroring sessions are not permitted). Range port groups get no
  path beyond the VLANs the physical network already isolates; an external path exists
  only when the topology has an approved one.
- Container nodes run inside a provisioned VM; ESXi has no container primitive.
- The mock provider remains: it is the default for tests and for development without a
  hypervisor, and the ESXi adapter must pass the same conformance suite against an
  in-repo fake of the vSphere client. Live ESXi is exercised only by opt-in tests.
- Credentials come from secret references resolved at the site agent (environment
  variables in the MVP); they never appear in topology, plans, receipts, logs, or tests.
- The vCenter service account needs only: clone/reconfigure/power/snapshot/delete VMs in
  the range folder, create/delete folders and resource pools under the range parent, and
  create/modify/delete distributed port groups and mirroring sessions on the named VDS.

Tasks affected: new **T19**; T05 (inventory models the vCenter, clusters, datastores, the
VDS and its VLAN range), T10 (plan steps bind to the site's provider), T18 (opt-in live smoke test).

## A2 — The topology designer follows n8n's editor UX (2026-11-17)

Refines plan §4.1 and §10.1 step 1. The drag-and-drop designer should feel like the n8n
workflow editor:

- Infinite dotted-grid canvas with pan, zoom, fit-to-view, zoom controls, and a minimap.
- Nodes as rounded cards with a type icon, name, subtitle, and status badge; connection
  handles on the card edges; smooth curved edges drawn by dragging handle to handle; a
  "+" on a handle or edge to insert a node in place.
- A searchable, categorised node-creator panel that slides in from the right (and opens
  on Tab), from which components are dragged or clicked onto the canvas.
- Double-clicking a node opens a node-details panel with parameter forms generated from
  the component's config schema (name, role, zone, image, ports, addressing).
- Top bar with editable topology name, revision/status tag, save, validate, and
  submit-for-review; execution-style feedback on the canvas: validation diagnostics as
  node/edge badges, and live provisioning state per node once a range is deploying.
- Sticky notes, multi-select, copy/paste, duplicate, delete, undo/redo, and the familiar
  keyboard shortcuts; a templates gallery to start from.
- Built with **Vue 3 + Vue Flow** (the stack n8n's own canvas uses) and Vite. Original
  code, icons, and styling only — n8n's source, assets, and branding are not copied.
- Edge semantics differ from n8n: links are typed (L2, routed, inline, mirror, OOB,
  site-to-site) and ports are typed, so the editor refuses or flags incompatible
  connections. The canvas remains a view: the server-side topology revision is the source
  of truth, and layout/notes are stored as hints outside the content hash.

Tasks affected: **T17** (rewritten), `pyproject`/repo gains a `frontend/` package.

## A3 — Full-Platform Web Application UI/UX (2026-12-05)

Expands `frontend/` and `src/cyberrange/web/` from the standalone topology designer of
amendment A2 into a unified, single-origin **Vue 3 + Vue Flow + Vue Router + TypeScript +
Vite** single-page application (SPA) served by the FastAPI API at `/` while preserving
`/designer` route compatibility so existing T17 and `tests/web/` suites continue to pass.
Refines plan §4.1, §8.1, §9, §10, §12 and backlog revision 2 decision D8 so literally every
platform capability has a cohesive, n8n-inspired enterprise UI/UX:

- **Cohesive enterprise design system & UX standards:**
  - Single-origin delivery with zero external network requests (`default-src 'none'`;
    self-only CSP; no external CDNs, fonts, icons or analytics). Original code, styling and
    inline SVG icons only.
  - Consistent visual hierarchy, n8n-inspired workspace polish (clean dark/light surface
    contrast, crisp status/safety-class badges, dense-yet-scannable tables, slide-over
    inspector drawers, keyboard-first shortcuts, laptop-to-ultrawide responsive layout).
  - Every interactive control is keyboard-reachable and every screen passes automated WCAG
    accessibility checks (`@axe-core/playwright`).
  - Every destructive or high-impact operation passes through a confirmation dialog; every
    API failure displays its stable machine-readable `code` and a clear human message; stored
    secrets are write-only (`secret://` references only, never echoed or rendered); menus,
    routes and actions strictly respect RBAC permissions and tenant scope (invariants 8,
    13–16).
- **Complete functional surface across eight integrated areas:**
  1. **Application Shell, Sign-in, RBAC Navigation, Shared Design System & Component Kit (`T49`):**
     Persistent left navigation rail (Dashboard, Scenarios, Instances, Knowledge Center,
     Evaluation & POC Operations, Administration), top context bar (active user, tenant,
     session state), sign-in/sign-out and expired-session return-to-route flow,
     permission-gated routes and menu items, automatic feature-module registration under
     `frontend/src/features/<area>/`, CSRF + `Idempotency-Key` API client, bundled-package
     licence inventory, and shared kit (searchable/filterable/sortable/paginated data table,
     JSON-Schema-subset form generator, status badges, confirmation dialog, notifications,
     empty/loading/error states, live-update stream/polling helper).
  2. **Live Operations Dashboard (`T64`):**
     Real-time operational command center backed by `T59` summary and stream endpoints: KPI
     tiles linking to filtered views for scenarios, instances (running, launching, failed,
     expiring within 24 h), live VPN sessions, active users, integration-health roll-up,
     tenant capacity/quota gauges, permission-scoped recent audit activity, reconciliation
     orphan alerts, and platform-administrator tenant filtering.
  3. **Scenarios, Templates Gallery & Revisions/Diff/Approval (`T60`):**
     Scenario catalogue (search, tag, status and owner filters, create, duplicate, archive,
     restore, delete, YAML/package import and export), interactive **Templates Gallery**
     browsing `T51` starter and evaluation templates with variable inputs and one-click
     scenario creation, immutable revision history, readable structural/graph diff viewer,
     and role-gated submit/approve actions.
  4. **n8n-style Visual Designer on Node Definitions + In-Canvas Launch & Executions (`T54`, `T61`):**
     Infinite dotted-grid Vue Flow canvas hosted inside the shell, reading the `T43`
     node-definition palette, generating node parameter forms from the definition's JSON
     Schema subset, marking `T44` node/field/port diagnostics inline, saving drafts with
     optimistic concurrency and layout outside the content hash, and supporting in-canvas
     launch (window, variables, target connection/site), live per-node step state from the
     status stream, executions history with step timelines and compensation details, and
     confirmed in-canvas lifecycle controls (suspend, resume, extend, reset, redeploy failed
     node, teardown).
  5. **Scenario Instances, Lifecycle Ops & Access / VPN Config (`T60`):**
     Fleet instance list and rich instance detail workspace showing live `RangeState`,
     expiry countdown with threshold warning, per-node readiness and step timeline,
     confirmed lifecycle operations (launch, extend, suspend, resume, reset, redeploy single
     failed node, teardown, operator force-clean-up), and access details (copyable
     endpoints, console references, `secret://` reference indicators without secret values,
     and WireGuard/OpenVPN configuration download).
  6. **Knowledge Center (`T62`):**
     Published scenario library with search and category/product/tag filters, audience and
     rights sharing dialog (`private`, named users/groups, `tenant`, `platform`; `view`,
     `use`, `edit`), one-click "Use this scenario" (independent copy opening in the
     designer) and direct "Launch", XSS-safe Markdown demo script reader and split-pane
     versioned editor, HTTP-range-seeking video player plus client-side size-checked
     uploader and external-link display (never server-fetched), attachment list with
     checksum verification status, and entry version/origin lineage.
  7. **Administration Suite (`T63`):**
     Users (invite, edit, enable/disable with last-platform-admin guard, sessions), Roles &
     Permission Catalog Editor (grouped read-only catalog, custom role builder blocking
     unheld permissions with explanation, scoped assignments, effective-permission
     inspector), Connections (type-schema forms, write-only `secret://` credentials, test
     connection probe status/reason, secret rotation, dependent-usage guard on delete),
     Integration Health Board (live status, last check, latency, reason, history, "check
     now", maintenance mode), Node Definitions (package upload, screening report,
     two-person non-author approval, deprecation including platform-template retirement),
     VPN Sessions (tenant session list and single-session revocation), and Audit Log Viewer
     & Export.
  8. **Evaluation & POC Operations UI (`T67`):**
     Dedicated operations screens over the merged MVP evaluation and POC REST endpoints
     (keeping the `runs`, `testcases`, `evidence`, `stimulus`, and `poc` backend packages
     frozen per decision D6): Test-Case Catalog & Explainable Stimulus Resolver preview
     (`POST /testcases/{id}/resolve`, surfacing adapter bindings or `needs_authoring` /
     policy rejections with no silent fallback), Evaluation Runs Console (create from
     resolved plan, manifest-hash multi-role approval, start, live phase timeline,
     synchronous **Emergency Stop**, range quarantine/lift), Evidence & Scorecard Inspector
     (hash-reverified manifest, `EvidenceValidity` badge, scorecard breakdown, verified ZIP
     export, store-unavailable recovery), and POC Charters, Sessions, Stage Gates, Vendor
     Access, Bake-offs & Closeout.

Tasks affected: **T49**, **T54**, **T58**, **T60**, **T61**, **T62**, **T63**, **T64**, **T66** (updated); new **T67**.

## A4 — Settings area, virtualization monitoring and Knowledge Center asset kinds (2026-12-07)

Extends amendment A3 with one new administration area (Settings), one new overview area (Virtualization), two widgets on the Operations Dashboard, and three more kinds of Knowledge Center entry. It refines backlog revision 2 decisions D11 (credentials) and D12 (demo videos) and the knowledge center scope of T55 and T62.

A3's design system and UX standards apply unchanged: single origin, nothing from a CDN, original code, styling, wording and inline SVG icons, every control keyboard-reachable, automated accessibility checks on every screen, a confirmation dialog before every destructive or high-impact action, the stable error `code` shown with a clear message, stored secrets write-only, and menus, routes and actions bound by RBAC and tenant scope.

### A4.0 Reference screens

The reference screens other than `image.png` and `knowledgecenter.png` come from a third-party monitoring product. Take layout and interaction patterns only. Nothing is copied: no icons, wording or styling. The plain-text sketches in this amendment are layout guides, and the figures in them are placeholders.

| File (save under `docs/design/revision-3/`) | Shows | Take from it | Do not take |
|---|---|---|---|
| `image.png` | The current Operations Dashboard: KPI tiles (Scenarios, Running Instances, VPN Connections, Active Users, Integration Health, Capacity & Quota), expiring and failed instances, Tenant Capacity & Quota Utilization, Provider Site Capacity | The baseline the two new widgets join, and the visual language to keep | — |
| `settings.png` | A "Main Settings & Administration" hub: stacked section cards, each with an icon, an upper-case title, a one-line description and a three-column grid of links | The hub layout for Settings home (A4.1) | The links themselves (network-monitoring topics) |
| `virtualsettings.png` | "Add A Virtual Object For Monitoring", step 1 of 3 (Type of Object, Polling & Creds, Metrics): selectable tiles with icon, name and description; NEXT and CANCEL | The three-step wizard and the type tiles (A4.3) | The Hyper-V, standalone ESX host, Proxmox and Nutanix tiles (decision D22) |
| `virtualsettingdetail.png` | Step 2: IP address / hostname, polling engine, polling method, select credential with `<New Credential>`, credential name, user name, password, confirm password; BACK, NEXT, CANCEL | The field set and order for endpoint and credentials | "Polling engine": the platform is one process |
| `newdashboard.png` | "Virtualization Summary": an assets tree by hypervisor; an asset summary (hosts, VMs running and total, physical CPU cores, total RAM, last poll, then per VMware: vCenters, clusters, resource pools, ESX hosts, VMs); recommendations; utilization charts (average CPU load and average memory percent over the last 7 days) with a latest-value legend; potential issues; events with error, warning and information counters, search and paging; active alerts | The panel set and three-column layout of the Virtualization dashboard (A4.4) | The recommendations engine, alert acknowledgement, and the non-VMware sections |
| `knowledgecenter.png` | The current "Publish Scenario to Knowledge Center" modal over the library (search, status and sort filters; Cards / Table switch; "Publish Scenario" button) | The field inventory, which is kept | The layout problems listed in A4.7 |

### A4.1 Settings area (TR-12)

**Navigation.** Add **Settings** as the first entry of the Administration group (`navGroup: 'admin'`, feature id `settings`, route `/settings`), visible with `settings.view`. The existing Administration entries stay in the rail and are also linked from Settings home. Nothing is removed.

**Settings home (`/settings`).** Title "Settings & Administration", a filter box that narrows the links, then six section cards in this order. Each card has an inline SVG icon, an upper-case title, one description line and a three-column grid of links that collapses to one column on narrow screens.

| Section | Description line | Links |
|---|---|---|
| GETTING STARTED | Set up the platform and connect the systems it runs on. | Setup checklist · Add a virtualization platform · Add a connection ↗ · Invite a user ↗ · Set tenant quotas · Turn on schedulers |
| PLATFORM CONFIGURATION | Storage, API, background jobs and schedulers. | Storage & data · API & jobs · Schedulers · Environment & restart status · Advanced |
| VIRTUALIZATION & INFRASTRUCTURE | vCenter platforms, inventory sites, monitoring and the access gateway. | Virtualization platforms · Add a virtualization platform · Monitoring & polling · Inventory sites · Real vCenter opt-in · VPN gateway · Connections ↗ · Integration health ↗ · Node definitions ↗ |
| USERS, TENANTS & ACCESS | Accounts, roles, sign-in policy and quotas. | Users ↗ · Roles & permissions ↗ · Sign-in & session policy · Tenant quotas · Bootstrap administrator · VPN sessions ↗ |
| KNOWLEDGE CENTER | Storage, upload limits and allowed file types. | Storage & limits · Allowed file types |
| SECURITY, SECRETS & AUDIT | Secret references, signing and the audit trail. | Secret references · Credential store · Run-manifest signing · Audit log ↗ · Audit paging |

↗ opens the existing Administration screen (T63). A link the user may not open is not rendered.

```
Settings & Administration                              [ Filter settings...        ]
+--------------------------------------------------------------------------------+
| (icon)  GETTING STARTED                                                        |
|         Set up the platform and connect the systems it runs on.                |
|         > Setup checklist        > Add a virtualization platform  > Add a ...  |
|         > Invite a user          > Set tenant quotas              > Turn on ...|
+--------------------------------------------------------------------------------+
| (icon)  PLATFORM CONFIGURATION                                                 |
|         Storage, API, background jobs and schedulers.                          |
|         > Storage & data         > API & jobs                     > Schedulers |
+--------------------------------------------------------------------------------+
  ... four more cards
```

**Setup checklist.** Read-only statuses, each with a link to the page that fixes it: a platform administrator exists; durable storage (`sqlite`) is in use; at least one tenant quota is set; at least one virtualization platform has polled successfully; the health scheduler is on; the instance sweeper is on; every secret reference in use resolves.

**Configuration pages.** Every page is generated from the settings catalog (A4.2), so a new setting needs no new screen code. One row per setting:

```
Schedulers
---------------------------------------------------------------------------------
Integration health scheduler                         [ on  ]   (Settings) (Live)
Checks each integration on a schedule.                                    Reset
CYBERRANGE_HEALTH_SCHEDULER

Health check period                                  [ 5   ] s (Default)  (Live)
How often the scheduler looks for due checks. 0 < value <= 3600.
CYBERRANGE_HEALTH_PERIOD_SECONDS
---------------------------------------------------------------------------------
                                                        [ Discard ]  [ Save... ]
```

- The row shows the label, help text with the allowed range, a control typed from the catalog (toggle, number with unit, choice, text, list editor, per-tenant quota grid), the variable name in monospace, a **source** badge (Default, Environment or Settings), an **apply** badge (Live, Restart required or Deployment only) and Reset.
- Save shows a before and after summary and asks for confirmation. Leaving with unsaved changes asks first.
- A banner on every Settings page lists the changes that wait for a restart. The UI cannot restart the server.
- A read-only row says why it is read-only and how the value is changed (the variable to set).
- A secret is never shown. Rows that involve one show the `secret://` reference and whether it resolves.

**Environment & restart status.** One page with: changes waiting for a restart; environment variables that a stored value overrides; settings whose stored value equals the default; storage mode, with a warning when it is `memory` because stored settings are then lost on exit.

**Permissions.** `settings.view` reads. `settings.manage` changes, and is approver-grade: reserved to the platform administrator and never grantable to a custom role.

### A4.2 Settings catalog (TR-13)

Every configuration item is one catalog entry: key, page, label, description, type, bounds, default, source variable, apply class, whether it is editable, and whether it carries a secret reference. A test keeps the catalog and `api/settings.py` identical in coverage.

**Precedence (decision D19).** Default, then the environment variable or launcher value, then the value stored in Settings. The last one present wins. Deployment-class items come from the environment only.

**Apply classes.**

| Class | Meaning | Shown as |
|---|---|---|
| `live` | Takes effect without a restart (T71) | Live |
| `restart` | Stored now, effective at the next start | Restart required |
| `deployment` | Decides where the platform's own state lives, or sits at the operator's trust level. Set only in the environment or by mounted file | Deployment only (read-only) |

**Validation.** A candidate value is accepted only if the complete `Settings` object still validates with it, using the validators that guard start-up today. An invalid value is refused with its stable code and nothing is stored. A stored value that no longer validates stops start-up and names the key, and `cyberrange settings unset <key>` recovers.

**Every item of documentation section 2.5, and where it goes.** "Launcher only" means there is no environment variable today.

| Setting | Variable | Default | Allowed | Settings page | Apply | In the UI |
|---|---|---|---|---|---|---|
| `storage` | `CYBERRANGE_STORAGE` | `memory` | `memory`, `sqlite` | Storage & data | Deployment | Read-only. The settings store lives in this storage |
| `data_dir` | `CYBERRANGE_DATA_DIR` | A temporary directory | A path. Required with `sqlite` | Storage & data | Deployment | Read-only |
| `knowledge_dir` | `CYBERRANGE_KNOWLEDGE_DIR` | `knowledge/` under the data directory | A path | Knowledge ▸ Storage & limits | Deployment | Read-only |
| `job_executor` | `CYBERRANGE_JOB_EXECUTOR` | `thread` | `thread`, `inline` | API & jobs | Restart | Editable. `inline` carries a "tests and debugging only" warning |
| `job_workers` | Launcher only | 4 | 1 to 64 | API & jobs | Restart | Editable |
| `max_request_bytes` | `CYBERRANGE_MAX_REQUEST_BYTES` | 2 MiB | 1 KiB to 64 MiB | API & jobs | Restart | Editable |
| `health_scheduler` | `CYBERRANGE_HEALTH_SCHEDULER` | Off | On, off | Schedulers | Live | Editable |
| `health_period_seconds` | `CYBERRANGE_HEALTH_PERIOD_SECONDS` | 5 s | Above 0, up to 3600 s | Schedulers | Live | Editable |
| `instance_sweeper` | `CYBERRANGE_INSTANCE_SWEEPER` | Off | On, off | Schedulers | Live | Editable |
| `instance_sweeper_period_seconds` | `CYBERRANGE_INSTANCE_SWEEPER_PERIOD_SECONDS` | 30 s | Above 0, up to 3600 s | Schedulers | Live | Editable |
| `inventory_file` | `CYBERRANGE_INVENTORY_FILE` | The shipped mock site | A path to an inventory YAML | Inventory sites | Restart | Editable. A value set in the UI must lie inside `inventory/` under the data directory. The page lists the parsed sites read-only |
| `esxi_sites` | `CYBERRANGE_ESXI_REAL_SITES` | None | Names of `provider: esxi` sites in the inventory | Real vCenter opt-in | Restart | Read-only until the owner confirms D20(b). Then editable, with the site name typed to confirm |
| `access_client_pool` | Launcher only | `10.99.0.0/24` | An IPv4 CIDR | VPN gateway | Restart | Editable |
| `access_gateway_endpoint` | Launcher only | `vpn.range.invalid:51820` | `host:port` | VPN gateway | Restart | Editable |
| `access_gateway_public_key` | Launcher only | `SIMULATED-GATEWAY-PUBLIC-KEY` | Public key text | VPN gateway | Restart | Editable. A public key is not a secret |
| `identity_config`: password policy | Launcher only | 12 to 256 characters, 3 of 4 character classes | Per `PasswordPolicy` | Sign-in & session policy | Restart | Editable |
| `identity_config`: lockout | Launcher only | 5 failed attempts, 900 s lock | 1 to 100 attempts; 1 s or more | Sign-in & session policy | Restart | Editable |
| `identity_config`: sessions | Launcher only | 1800 s idle, 43,200 s absolute, last-seen written at most every 60 s | 1 s or more each | Sign-in & session policy | Restart | Editable |
| `identity_config`: tokens | Launcher only | Invitation 7 days, reset 3600 s | 1 s or more each | Sign-in & session policy | Restart | Editable |
| `identity_config`: scrypt cost | Launcher only | Per `ScryptParams` | Per `ScryptParams` | Sign-in & session policy | Restart | Read-only (advanced) |
| `tenant_quotas` | Launcher only | Empty: the policy bundle's limits apply, and a tenant without a limit is denied | Per tenant: `vcpu`, `memory_mb`, `storage_gb`, `physical_duts`, `generator_ports`, `licenses`, `access_grants`, each 0 or more | Tenant quotas | Live | Editable, one row per tenant |
| `knowledge_max_video_bytes` | `CYBERRANGE_KNOWLEDGE_MAX_VIDEO_BYTES` | 500 MB | 1 KiB to 64 GiB | Knowledge ▸ Storage & limits | Live | Editable |
| `knowledge_max_attachment_bytes` | `CYBERRANGE_KNOWLEDGE_MAX_ATTACHMENT_BYTES` | 25 MB | 1 KiB to 4 GiB | Knowledge ▸ Storage & limits | Live | Editable |
| `knowledge_tenant_quota_bytes` | `CYBERRANGE_KNOWLEDGE_TENANT_QUOTA_BYTES` | 5 GB | 1 KiB to 1 TiB | Knowledge ▸ Storage & limits | Live | Editable |
| `knowledge_upload_ttl_seconds` | `CYBERRANGE_KNOWLEDGE_UPLOAD_TTL_SECONDS` | 24 hours | 60 s to 30 days | Knowledge ▸ Storage & limits | Live | Editable |
| `knowledge_max_uploads_per_tenant` | `CYBERRANGE_KNOWLEDGE_MAX_UPLOADS_PER_TENANT` | 20 | 1 to 1000 | Knowledge ▸ Storage & limits | Live | Editable |
| `bootstrap_admin` | `CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN`, `CYBERRANGE_BOOTSTRAP_ADMIN_DISPLAY_NAME`, `CYBERRANGE_BOOTSTRAP_ADMIN_TENANT`, `CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF` | None | — | Bootstrap administrator | Deployment | Read-only status: login, tenant, the reference and whether a platform administrator exists. Never a password |
| `bootstrap_assignments` | `CYBERRANGE_BOOTSTRAP_ASSIGNMENTS` | None | `login:role:tenant`, comma-separated | Bootstrap administrator | Deployment | Read-only list. Approver-grade roles are never granted through the API (invariant 15, decision D17) |
| `signing_key_ref` | Launcher only | `secret://runs/api/manifest-signing` | A `secret://` reference | Run-manifest signing | Restart | Editable reference. The page shows whether it resolves |
| Secret values | `CR_SECRET_<REF>_USERNAME`, `CR_SECRET_<REF>_PASSWORD`, and `_V<n>_PASSWORD` for later versions | — | — | Secret references | Deployment, or entry in the UI through T72 (decision D18) | A status list: each `secret://` reference in use, where it is used, the variable or file names that supply it, and resolved yes or no per version. Never a value |
| `audit_page_max` | Launcher only | 500 | 1 to 5000 | Audit paging | Restart | Editable |
| `probe_seed` | Launcher only | 11 | 0 or more | Advanced | Restart | Editable, labelled "simulation only" |
| `identity` | `CYBERRANGE_IDENTITY` | `none` | `none` only | Environment & restart status | Deployment | Retired. Shown read-only as "Retired". Any other value stops start-up with `identity_setting_retired` |

**Settings added by this revision.** T70 declares them all, so later tasks do not edit `api/settings.py`.

| Setting | Variable | Default | Allowed | Settings page | Apply |
|---|---|---|---|---|---|
| `virtualization_monitor` | `CYBERRANGE_VIRTUALIZATION_MONITOR` | Off | On, off | Monitoring & polling | Live |
| `virtualization_poll_seconds` | `CYBERRANGE_VIRTUALIZATION_POLL_SECONDS` | 300 s | 60 to 3600 s | Monitoring & polling | Live. The default for a new platform; each platform can set its own |
| `virtualization_poll_timeout_seconds` | `CYBERRANGE_VIRTUALIZATION_POLL_TIMEOUT_SECONDS` | 30 s | 5 to 300 s | Monitoring & polling | Live |
| `virtualization_history_days` | `CYBERRANGE_VIRTUALIZATION_HISTORY_DAYS` | 30 | 1 to 365 | Monitoring & polling | Live |
| `virtualization_issue_thresholds` | Launcher only | Host CPU 90 %, host memory 90 %, datastore used 85 % | 1 to 100 % each | Monitoring & polling | Live |
| `knowledge_max_presentation_bytes` | `CYBERRANGE_KNOWLEDGE_MAX_PRESENTATION_BYTES` | 100 MB | 1 KiB to 4 GiB | Knowledge ▸ Storage & limits | Live |
| `knowledge_max_document_bytes` | `CYBERRANGE_KNOWLEDGE_MAX_DOCUMENT_BYTES` | 25 MB | 1 KiB to 4 GiB | Knowledge ▸ Storage & limits | Live |
| `secret_store_key_ref` | `CYBERRANGE_SECRET_STORE_KEY_REF` | None | A `secret://` reference resolved from the environment or a mounted file only | Credential store | Deployment. Read-only status (T72) |

### A4.3 Add a virtualization platform (TR-12)

A three-step wizard at `/settings/virtualization/new`, opened from Settings home and from the Virtualization platforms page. It follows `virtualsettings.png` and `virtualsettingdetail.png`.

```
Add a virtualization platform
  (1) Type  --------  (2) Connection & credentials  --------  (3) Metrics & polling

  Name                      [ lab-east vCenter            ]
  IP address / hostname     [ vcenter-east.lab.internal   ]   host or host:port only
  Verify TLS certificate    [x]      CA reference  [ secret://...            ]
  Linked inventory site     [ lab-east            v ]         optional

  CREDENTIAL
  Select credential         [ <New credential>    v ]
  Credential name           [                     ]
  User name                 [                     ]
  Password                  [ ********            ]
  Confirm password          [ ********            ]

  [ Test connection ]   OK - vCenter 8.0, 41 ms

  [ < Back ]                                             [ Next ]   Cancel
```

| Step | Content | Rules |
|---|---|---|
| 1. Type | Tiles with icon, name and description, one per platform type the API offers. Today: vCenter ("Monitor a vCenter with its datacenters, clusters, ESXi hosts, datastores and VMs") | The tile list comes from the API, never from a list in the screen. With one type, it is preselected (decision D22) |
| 2. Connection & credentials | Name; IP address or hostname; verify TLS (on by default) with an optional CA reference; optional link to an existing inventory site; credential; Test connection | The endpoint is a host or `host:port` with no scheme, path or user information. Next stays disabled until Test connection has passed for the values on screen. Changing a value clears the test result. A failed test shows the status and stable reason code |
| 2. Credential modes | **Existing reference:** pick or type a `secret://` reference; the step shows the variable names that supply it and whether it resolves. **New credential:** credential name, user name, password, confirm password | New credential appears only when the encrypted store is available (T72, decision D18). Passwords are masked, never pre-filled and never shown again. A mismatch is stopped in the browser |
| 3. Metrics & polling | What to collect: capacity (hosts, clusters, datastores; always on), VM inventory, utilization history, vCenter alarms and events. Polling interval, default from Settings. Visibility: platform administrators only, or shared with named tenants | The interval is 60 to 3600 s |
| Finish | A summary, and a confirmation that names the endpoint: "The platform will read from this vCenter. It never changes it." | Finish creates the `vcenter` connection (if new) and the platform record, then runs the first poll and shows what it found: clusters, hosts, datastores, VMs. Cancel at any step creates nothing |

**Virtualization platforms page (`/settings/virtualization`).** A table of platforms: name, type, endpoint, status, last poll, hosts, VMs, polling interval. Actions: poll now, edit, disable or enable, delete. Delete says plainly that only the platform's own records and history are removed and that the vCenter is not touched.

### A4.4 Virtualization monitoring (TR-14)

**Vocabulary (decision D21).** The monitored system, one vCenter with its ESXi hosts, is a **virtualization platform**. "Tenant" keeps its existing meaning, the organisation (for example `acme`). No screen calls a vCenter a tenant.

**Sources.** Every inventory site is a platform without any setup: a `provider: mock` site appears as a platform of kind `simulated`, and a `provider: esxi` site as kind `vcenter`, read through the client the site already has. A vCenter added with the wizard is a monitor-only platform, read through its own read-only reader. A platform backed by the mock provider or by the in-repo fake vCenter is labelled simulated on every screen. Monitoring never writes to a platform.

**What a poll reads.**

| Object | Fields |
|---|---|
| Platform | Name, kind, endpoint host, product version, status (`ok`, `stale`, `unreachable`, `auth_failed`, `not_opted_in`, `disabled`, `no_data`), last poll time and duration, linked inventory site |
| Cluster | Name, datacenter, host count, physical cores, CPU capacity and use, memory capacity and use |
| Host (ESXi) | Name, cluster, connection state, power state, maintenance mode, ESXi version, CPU model, sockets, physical cores, logical threads, CPU use %, memory total and used, uptime, running and total VMs |
| Datastore | Name, type, capacity, free, used %, accessible, clusters |
| VM | Name, power state, **folder path**, datacenter, cluster, host, resource pool, **vCPU**, **memory**, **storage** provisioned and used, **powered-on since** (running time), guest OS family, tools status, reservation tag, and through it the **instance** (id and title), tenant, owner and scenario. Templates are not counted as VMs |
| Alarms and events | Triggered alarms (entity, name, severity, time) and the latest events (time, level, entity, screened message), both bounded |

**VM ownership.** A VM with a reservation tag that matches an instance is a **provisioned VM**. Any other VM is **unmanaged**: it was not created by the cyber range. Unmanaged VMs are shown only to platform administrators, are clearly marked, and are never actionable.

**Visibility (invariant 16).** Platform, cluster, host and datastore figures include every tenant's usage, so only platform administrators see them. This is the rule the Provider Site Capacity section follows today. A tenant user with `virtualization.view` sees only the provisioned VMs of their own tenant's instances, with no host or platform totals and no count of anything else.

**History.** Each poll stores utilization samples per platform, cluster and host (CPU %, memory %) and per datastore (used %). Raw samples are kept for 24 hours and hourly averages for `virtualization_history_days`. Chart ranges: last hour, 24 hours, 7 days, 30 days.

**Issues.** Rule-based and read-only. Each has a stable code, a severity and a subject.

| Code | Fires when | Severity |
|---|---|---|
| `platform_unreachable` | A poll fails | Error |
| `platform_stale` | Two polls in a row are missed | Warning |
| `host_disconnected` | A host is disconnected or not responding | Error |
| `host_in_maintenance` | A host is in maintenance mode | Information |
| `host_cpu_high`, `host_memory_high` | Host use is above the threshold in Settings | Warning |
| `datastore_space_low` | Datastore use is above the threshold in Settings | Warning |
| `vm_powered_off_in_active_instance` | A provisioned VM is off while its instance is active | Warning |
| `vm_tools_not_running` | A running provisioned VM reports no guest tools | Information |
| `unmanaged_vm_in_range_folder` | A VM without a reservation tag sits in the configured range folder | Warning |

**Virtualization dashboard (`/virtualization`).** A new entry "Virtualization" in the Overview group, under Dashboard, visible with `virtualization.view`. Toolbar: platform filter, time range, Poll now, and a link to Settings ▸ Virtualization platforms.

```
Virtualization            [ Platform: All v ] [ Range: 24 h v ] [ Poll now ] [ Settings ]
+-- Assets ---------------+ +-- Virtualization capacity (widget 1) -+ +-- Events & alarms --+
| v vCenter               | | lab-east   OK   polled 2 min ago      | | (x) 3  (!) 1  (i) 42|
|   v lab-east        (o) | | CPU     [#######....]  used / cap     | | [ Search...       ] |
|     v dc-east           | | Memory  [#####......]  used / cap     | | 10:37 error  ...    |
|       v range-cluster-a | | Storage [###........]  used / cap     | | 10:36 warning ...   |
|           esx-01    (o) | | Hosts 12/12   VMs 110 running / 133   | |  < 1 2 3 ... >      |
|           esx-02    (!) | +-- Utilization ------------------------+ +-- Potential issues -+
| v Simulated             | | CPU %     (line chart, top 5)         | | 2 host_cpu_high     |
|     mock-1          (o) | | Memory %  (line chart, top 5)         | | 1 datastore_space...|
+-- Asset summary --------+ |           latest value per series     | | 4 vm_tools_not_...  |
| Overall                 | +---------------------------------------+ +---------------------+
|  Hosts              26  |
|  VMs   156 running/189  |
|  Physical cores    404  |
|  Total RAM   3626.6 GB  |
|  Last poll   2 min ago  |
| vCenter                 |
|  vCenters, clusters ... |
+-------------------------+
+-- Provisioned VMs (widget 2) ---------------------------------------------------------+
| VM | State | Instance | Tenant | Folder | Host | vCPU | RAM | Storage | Running time  |
+---------------------------------------------------------------------------------------+
```

- **Assets tree.** Platform type, platform, datacenter, cluster, host, with a status dot on each node. VMs load on demand under a host. Selecting a node scopes every other panel, and the selection is kept in the URL.
- **Asset summary.** Overall, then per platform type: number of vCenters, clusters, resource pools, ESXi hosts (clustered and standalone), VMs running and total, physical CPU cores, total RAM, last poll.
- **Utilization.** Two line charts, CPU % and memory %, with the five busiest clusters or hosts of the selection, a legend with the latest value per series, and a table alternative for assistive technology.
- **Events & alarms.** Counters for error, warning and information, a search box, a time-ordered list and paging.
- **Potential issues.** A count per rule; a click lists the affected objects.
- **Tenant users** see the Provisioned VMs panel for their own tenant and nothing else on this page.
- **States.** No platform; monitoring switched off, with a link to Settings; no data yet; stale or unreachable, showing the time of the last good poll; simulated, labelled on every panel.

### A4.5 Operations Dashboard widgets (TR-14)

Two widgets join the Operations Dashboard below the KPI tiles. They are the same widgets that head the Virtualization dashboard.

**Widget 1: Virtualization capacity.** Platform administrators only.

```
Virtualization capacity                                   [ Open virtualization > ]
lab-east   (OK)   vCenter   polled 2 min ago
  CPU      [########......]  observed use / capacity     reserved marker
  Memory   [######........]  observed use / capacity     reserved marker
  Storage  [####..........]  observed use / capacity     reserved marker
  Hosts 12 of 12 connected   VMs 110 running of 133
  v Hosts
    Host     State        Cores  CPU %  Memory %  Running VMs  Uptime
    esx-01   connected       32     41        58           14  61 d
    esx-02   maintenance     32      0         3            0  61 d
```

- One block per platform: status badge, kind, last poll.
- Three meters: CPU, memory and storage. Each shows observed use against capacity, with a marker for what platform reservations hold.
- A host list that expands: name, state, physical cores, CPU %, memory %, running VMs, uptime.
- A link to the Virtualization dashboard, scoped to that platform.

**Widget 2: Provisioned VMs.**

| Column | Content |
|---|---|
| VM | Name and power state |
| Instance | Title, linked to `/instances/:id` |
| Tenant | The tenant the instance belongs to (platform administrators only) |
| Platform | The vCenter the VM runs on |
| Folder | The VM's folder path in vCenter, for example `/dc-east/vm/cyber-range/...` |
| vCPU | Configured virtual CPUs |
| RAM | Configured memory |
| Storage | Used and provisioned |
| Running time | Time since power-on |

- Running VMs by default, with a switch to include VMs that are powered off or suspended.
- Sorted by running time, longest first. The dashboard shows the first rows, and "View all" opens the full table on the Virtualization dashboard with the same filter. The full table adds host, cluster, sorting, filtering, paging and CSV export.
- A header line totals the running VMs, vCPUs, memory and storage in view.
- A tenant user sees their own tenant's VMs. The administrator's tenant filter scopes both widgets.

### A4.6 Knowledge asset kinds (TR-15)

A library entry gains a **kind**. Existing entries are kind `scenario` and behave exactly as before.

| Kind (code) | Name in the UI | Content | Rights offered |
|---|---|---|---|
| `scenario` | Scenario | An immutable snapshot of an approved scenario revision, a versioned Markdown demo script, a demo video and attachments. Unchanged from T55 | view, use, edit |
| `blog` | Blog | An ordered list of blocks: text (Markdown), video (uploaded or an external link), document (an uploaded PDF, DOCX or PPTX) and image; plus a cover image | view, edit |
| `presentation` | Presentation (PPTX) | One `.pptx` deck; an outline extracted from it (slide count, slide titles, speaker notes, embedded thumbnail); an optional PDF rendition supplied by the author | view, edit |
| `video_demo` | Video demo | One video (uploaded or an external link), a poster image, chapters (title and timestamp) and a description or transcript in Markdown | view, edit |

**Common to every kind.** Title, summary, category, tags, products, difficulty and change note; audience per D15 (private, named users, tenant, platform); immutable versions; related entries; search over title, tags, summary and body text.

**Lifecycle.** Blog, presentation and video-demo entries start as a **draft**, seen only by the owner and the tenant's curators. Publishing a draft makes version 1. Editing a published entry and publishing again makes the next version. Unpublish and republish work as today. Scenario entries can still be published in one step.

**Rights.** `view` reads, plays and downloads. `edit` changes content and publishes versions. `use` (copy into one's own scenario, and launch) exists only for kind `scenario`.

**Uploads (invariant 14).** The type is decided from the bytes, and the declared type must agree. The allow-list gains `.pptx` and `.docx`. Both are checked as containers before anything is stored: limits on entry count, total uncompressed size and compression ratio; the required parts and content types; and a refusal of macros, embedded OLE objects and ActiveX, external relationships other than hyperlinks, any DOCTYPE or entity declaration, encrypted packages, and unsafe entry names. The server never renders, converts or opens a document in another program, and never follows a link inside one. Outline text is screened like every other reader-facing text.

**External links.** A video link is stored and never fetched by the server, as today.

### A4.7 Knowledge Center UX (TR-16)

**Problems on `knowledgecenter.png`, and the change for each.**

| Seen today | Change |
|---|---|
| One long modal holds every field | Scenario publishing becomes a three-step flow. The other kinds open a full-page entry workspace |
| Labels are centred above the fields. The required asterisk sits on its own line, which pushes the left column out of line with the right | Labels left-aligned above the field, the required marker inline with the label, help text under the field, and the error beside the field with its stable code |
| "Approved Scenario" expects a typed ID (`scn_000001`) | A searchable picker that lists approved scenarios by title, owner and latest approved revision |
| "Memory (MB) / Storage (GB)" puts two inputs under one label | One label per input, with its unit. Values are prefilled from the scenario and can be changed |
| Tags and demonstrated products are comma-separated text | Chip inputs with suggestions from existing values |
| Category is free text | A choice from existing categories, with "add new" |
| One action, "Publish Scenario" | A "New" menu with the four kinds |
| Filters: search, status, sort | Kind tabs with counts, plus category, product and difficulty filters. Tab, filters and view are kept in the URL |

**Library (`/knowledge`).**

```
Knowledge Center                                         [ Cards | Table ]  [ + New v ]
[ All 24 ] [ Scenarios 9 ] [ Blogs 7 ] [ Presentations 5 ] [ Video demos 3 ]
[ Search... ] [ Category v ] [ Product v ] [ Difficulty v ] [ Status v ] [ Sort v ] Reset
+----------------+ +----------------+ +----------------+ +----------------+
| SCENARIO       | | BLOG           | | PRESENTATION   | | VIDEO DEMO     |
| Segmented WAF  | | Tuning IPS ... | | NGFW POC deck  | | EDR walkthrough|
| intermediate   | | 6 min read     | | 24 slides      | | 12:40          |
| 45 min, 4 vCPU | | acme-ngfw      | | acme-ngfw      | | 4 chapters     |
| [Use] [Launch] | | [Read]         | | [Open]         | | [Play]         |
+----------------+ +----------------+ +----------------+ +----------------+
```

**Entry workspace (`/knowledge/:id`, and `/knowledge/:id/edit`).** The same frame for every kind. The main area is the reader or the editor of that kind. A side panel holds Details, Sharing and Versions. The header shows the kind, status and version, with Save draft, Preview, Publish and Unpublish.

```
< Knowledge Center / Tuning IPS thresholds     BLOG  Draft  v2   [Save draft] [Preview] [Publish]
+-- Editor --------------------------------------------+ +-- Details ----------------+
| [ + Text ] [ + Video ] [ + Document ] [ + Image ]    | | Title *     [           ] |
| :: Text block      (Markdown | Preview)       ^ v x  | | Summary     [           ] |
| :: Video block     upload or link             ^ v x  | | Category *  [         v ] |
| :: Document block  tuning-guide.pdf  1.2 MB   ^ v x  | | Tags        (waf) (ips) +  |
+------------------------------------------------------+ +-- Sharing ----------------+
                                                         | Audience [ Tenant     v ] |
                                                         | Right    [ View       v ] |
                                                         +-- Versions ---------------+
```

**One editor per kind.**

| Kind | Editor | Reader |
|---|---|---|
| Scenario | A three-step publish flow: (1) Source: approved scenario and revision. (2) Details: metadata, duration and resources. (3) Sharing & publish: audience, right, change note. Then the workspace with tabs Overview, Demo script (the split-pane Markdown editor), Video, Attachments and Versions | Overview with Use and Launch, the script reader, the video player and the attachments, as today |
| Blog | A block editor. Add, reorder (pointer and keyboard) and delete blocks. A text block is Markdown with a toolbar and a safe live preview. A video block is an upload or an external link. A document block is an upload | An article layout: cover, reading time, blocks in order. A document block shows name, type, size, checksum status and Download |
| Presentation | A deck uploader with drag and drop, a size check before sending, and progress. After the server accepts the deck: slide count, slide titles and speaker notes, read-only. An optional PDF rendition upload. Replacing the deck makes a new version | The slide outline with notes, a search within the outline, the thumbnail when there is one, and Download PPTX and Download PDF |
| Video demo | An upload or an external link, a poster image, a chapters table (title and timestamp, kept in time order), and a Markdown description | The player with a chapter list that seeks, and the description |

**Form standard for every Knowledge Center form.** A label above each field, left-aligned. One field per label. Required marker inline. Help text under the field. Errors beside the field. Chip inputs for lists. Searchable pickers instead of typed IDs. A guard on unsaved changes. Every input has a programmatic label.

### A4.8 Permissions

T70 adds these to the permission catalog. Default holders are a proposal for the built-in roles.

| Permission | Allows | Default holders | In a custom role |
|---|---|---|---|
| `settings.view` | Read Settings | Platform administrator | Yes |
| `settings.manage` | Change and reset settings | Platform administrator | No (approver-grade) |
| `virtualization.view` | Read the Virtualization dashboard and the two widgets, within the visibility rules of A4.4 | Platform administrator, `range_operator`, `tenant_admin` | Yes |
| `virtualization.manage` | Add, change, poll, disable and delete virtualization platforms | Platform administrator | No (approver-grade) |
| `secret.write` | Enter a credential (T72) | Platform administrator; `tenant_admin` inside the tenant's own namespace | No (approver-grade) |

The Knowledge Center keeps `knowledge.view`, `knowledge.publish` and `knowledge.manage` for all four kinds.

### A4.9 Not in this amendment

- Hypervisors other than vCenter: Hyper-V, Proxmox, Nutanix and standalone ESXi hosts.
- Any change to a monitored platform. Monitoring is read-only: no power, migration, snapshot or alarm acknowledgement from the dashboard.
- A recommendations engine, alert acknowledgement, and notifications by email.
- Registering a provisioning site from the wizard (decision D23).
- Rendering or converting Office files on the server, showing slides as images in the browser, and WYSIWYG HTML editing.
- Restarting the server from the UI.
- New Python or npm dependencies, except the one encryption dependency of T72 if the owner approves it.
- Changes to the frozen evaluation packages (decision D6).

