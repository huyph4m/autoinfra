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
