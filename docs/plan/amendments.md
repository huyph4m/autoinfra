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
