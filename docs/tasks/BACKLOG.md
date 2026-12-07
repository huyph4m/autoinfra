# Task backlog

Derived from `docs/plan/implementation-plan.md` as amended by `docs/plan/amendments.md`
(A1: VMware ESXi provider; A2: n8n-style designer; A3: full-platform web application UI/UX; A4: settings area, virtualization monitoring, knowledge asset kinds). Process: `docs/process.md`.
Only the orchestrator edits this file.

Every task shares this definition of done: acceptance criteria each proven by a test;
`pytest`, `ruff check .`, `ruff format --check .` pass; changes confined to "Owns";
conventions and safety invariants in `CLAUDE.md` respected; committed on the task branch.
Tests for package `cyberrange.<pkg>` go in `tests/<pkg>/`, which the task also owns.

## Status

| ID | Task | Wave | Depends | Status |
|---|---|---|---|---|
| T01 | Domain model, lifecycles, shared kernel | 1 | — | merged |
| T02 | Audit trail | 2 | T01 | merged |
| T03 | Policy, roles, safety classification | 2 | T01 | merged |
| T04 | Topology validation, revisions, diff | 2 | T01 | merged |
| T05 | Inventory, IPAM, reservations, quotas | 2 | T01 | merged |
| T06 | Adapter framework and mock provider | 2 | T01 | merged |
| T07 | Evidence store and scorecard | 2 | T01 | merged |
| T08 | Access: user VPN and site-to-site | 2 | T01 | merged |
| T09 | Component catalog and topology templates | 3 | T04 | merged |
| T10 | Topology compiler and execution plan | 3 | T04 T05 T06 | merged |
| T11 | Stimulus adapters: TRex, Ostinato, Atomic Red Team, Caldera | 3 | T06 | merged |
| T12 | Test-case catalog and resolver | 3 | T03 T04 T06 | merged |
| T13 | Durable workflow engine and range lifecycle | 4 | T02 T05 T06 T10 | merged |
| T14 | Run controller, run manifest, emergency stop | 4 | T02 T03 T04 T06 T07 T11 T12 T13 | merged |
| T15 | POC charter, blueprints, bake-off | 5 | T03 T07 T08 T09 T10 T12 T13 T14 | merged |
| T16 | REST API | 5 | T02–T14 | merged |
| T17 | n8n-style visual topology designer (web) | 6 | T16 | merged |
| T18 | CLI, end-to-end scenarios, runbooks | 7 | T15 T16 T19 T30 | merged |
| T19 | VMware ESXi (vCenter + VDS) provider adapter | 3 | T06 | merged |
| T20 | Compiler operation-support check for provider sites | 4 | T10 T19 | merged |
| T21 | Telemetry adapter for vCenter (ESXi) sites | 4 | T06 T19 | merged |
| T22 | Align shipped test-case catalog with the real stimulus adapters | 5 | T11 T12 T14 | merged |
| T23 | Access integration: revoke before teardown, compiler site-to-site wiring | 5 | T08 T10 T13 T20 | merged |
| T24 | Templates, components and stimulus roles aligned; template-to-run test | 5 | T09 T11 T14 T22 | merged |
| T25 | Resolver: control-class, target-OS and volume compatibility | 5 | T12 T22 T24 | merged |
| T26 | Remove planted range nodes at teardown; single-provider e2e | 6 | T14 T24 | merged |
| T27 | Absent-tolerant power-off; run-controller target hardening | 6 | T06 T19 T26 | merged |
| T28 | Hardening follow-ups from T25–T27 reviews | 6 | T25 T27 | merged |
| T29 | POC API routes and run-controller POC guard | 6 | T15 T16 | merged |
| T30 | API composition for ESXi (vCenter + VDS) sites | 6 | T16 T19 T21 T29 | merged |
| T31 | Policy, compiler and range-route follow-ups from T16/T29 reviews | 6 | T16 T29 | merged |
| T32 | POC hardening follow-ups from the T29 review | 7 | T29 T30 T31 | merged |
| T33 | Emergency disconnect/quarantine API; remaining §10 scenario clauses | 8 | T18 T32 | merged |
| T34 | Before real infrastructure: quarantine lift, config-drift stop, evidence-store failure | 9 | T33 | merged |
| T35 | Real evidence-store hardening and small cleanups | 10 | T34 | merged |
| T36 | Evidence recovery route, bounded read-back, verifier docs | 11 | T35 | merged |
| T37 | API status-code polish from the T36 review | 12 | T36 | folded into T45 |

Revision 2 (3 December 2026; extended 5 December 2026 by amendment A3) adds T38–T67 for the
target requirements and full-platform web UI/UX; see the "Revision 2" part at the end of
this file for its status table, decisions and specs.

Revision 3 (7 December 2026, amendment A4) adds T68–T86 for the Settings area, virtualization
monitoring and Knowledge Center asset kinds (TR-12 to TR-16); see the "Revision 3" part at
the end of this file for its status table, decisions, wave plan and specs.

---

## T01 — Domain model, lifecycles, shared kernel

**Plan:** §3 (planes, components), §4.2, §4.3 lifecycle states, §9 run lifecycle, §11 safety classification, §8.1 roles.
**Owns:** `src/cyberrange/domain/`, `tests/domain/`

The shared kernel every other package imports. Models only — no services, no I/O.

Scope:
- `common`: `CyberRangeError(code, message, details)` base plus `ValidationError`-style
  subclasses (`NotFoundError`, `ConflictError`, `PolicyDeniedError`,
  `InvalidTransitionError`, `InvariantViolationError`); `Clock` protocol with
  `SystemClock` and `FixedClock` (advanceable); `IdFactory` protocol with a
  deterministic sequential implementation and a random one, producing prefixed IDs
  (`top_`, `rev_`, `res_`, `run_`, …); `canonical_json(obj)` and
  `canonical_hash(obj) -> "sha256:<hex>"` that are stable across key order and work on
  pydantic models.
- `enums`: `Plane` (management, control, lab_data, access, evidence, external_poc);
  `NodeType` and `NodeRole` covering VM, container, router, switch, security appliance,
  traffic source, target workload, sensor, collector, access gateway, jump host,
  database, endpoint, external enclave — with roles such as generator, inline DUT,
  passive sensor, endpoint, application, database, jump host, collector;
  `LinkType` (l2_segment, routed, inline_forwarding, tap_mirror, oob_management,
  encrypted_site_to_site); `PortType`; `ControlClass` (ids, ips, firewall_ngfw,
  database_firewall, edr); `SafetyClass` (standard_training, controlled_validation,
  live_fire_poc, prohibited) with ordering; `Role` (trainee, trainer, evaluator,
  vendor_operator, range_operator, tenant_admin, auditor);
  `EvidenceValidity` (valid, invalid, partial, failed).
- `topology`: `Port`, `Node`, `Link`, `Topology` (name, tenant, nodes, links, variables,
  declared expected flows source-role → target-role with required inspection node,
  egress policy defaulting to deny) with the attributes of plan §4.2. Structural
  validation only (unique IDs, links reference existing node ports); semantic validation
  is T04. Round-trips to/from YAML and JSON losslessly. No provider commands or
  credentials can be expressed — secrets only as `SecretRef`.
- `reservation`: `Reservation` (owner, tenant, time window, quota request, resource
  locks, access grants, approval status, expiry policy), `ResourceLock`, `TimeWindow`
  (with overlap test).
- `manifest`: frozen `RunManifest` with the fields of §4.2/§6.1/§9 (pinned topology and
  test-case revisions, adapters and versions, profiles, seed, parameters, limits, policy
  version, approvals, schedule, correlation ID) and a content hash method.
- `lifecycle`: `RangeState` (Draft → Validating → WaitingForApproval → Scheduled →
  Provisioning → Configuring → ReadinessVerification → Active → Expiring → Teardown →
  Archived, plus Degraded, Invalid, Stopped) and `RunState` (Draft → Approved → Planned →
  Provisioning → Ready → Executing → Collecting → Scoring → Cleaning → Closed, plus
  Degraded, Invalid, Stopped), each with an explicit transition table and a generic
  `StateMachine` that records a transition history and raises `InvalidTransitionError`.
  Degraded/Invalid/Stopped are reachable from any non-terminal state; terminal states
  have no exits; from Degraded/Invalid/Stopped the only ways forward are to
  teardown/cleaning (and Degraded may return to the state it came from).
- `audit`: frozen `AuditEvent` (id, timestamp, actor, action, subject type/id, tenant,
  correlation ID, outcome, details) and the `AuditSink` protocol, with a
  `NullAuditSink` and a list-backed `RecordingAuditSink` for tests.

Acceptance:
1. `canonical_hash` is identical for semantically equal inputs with different key order and differs on any value change.
2. A topology round-trips YAML → model → YAML → model with equal hash.
3. Every legal transition in both lifecycles succeeds and every other pair raises `InvalidTransitionError`; tested exhaustively over the state product.
4. `RunManifest` and `AuditEvent` are immutable; mutation raises.
5. A topology with a dangling link endpoint or duplicate node ID is rejected.
6. `FixedClock` and the sequential ID factory make two identical runs produce identical objects.
7. `cyberrange.domain` re-exports the public names so other packages import from one place; `docs/domain.md` (owned by this task) lists them.

**Also owns:** `docs/domain.md`

---

## T02 — Audit trail

**Plan:** §9 lifecycle audit, §3 control-plane rule, §11 evidence and data.
**Owns:** `src/cyberrange/audit/`, `tests/audit/`

Scope: append-only, hash-chained audit log implementing `AuditSink`. Each stored record
carries a sequence number, the previous record hash, and its own hash. `AuditStore`
protocol with in-memory and sqlite implementations. Query by correlation ID, tenant,
subject, actor, action, time range. `verify_chain()` detects any modification, deletion,
or reordering. JSON Lines export (for the organisation audit platform) with a trailing
chain digest. No update or delete API exists.

Acceptance:
1. Appended events are returned in order with a valid chain; both stores pass the same test suite.
2. Tampering with any stored field, removing a row, or swapping two rows in sqlite makes `verify_chain()` fail and name the first bad sequence number.
3. The sqlite store survives close and reopen with the chain intact and continues the sequence.
4. Queries filter correctly and are tenant-scoped: a tenant-filtered query never returns another tenant's events.
5. Export then re-import-and-verify succeeds; an edited export fails verification.
6. Concurrent appends from multiple threads produce a gap-free, valid chain.

---

## T03 — Policy, roles, safety classification

**Plan:** §11 (both tables), §8.1, §2 non-goals, §6.2 step 2.
**Owns:** `src/cyberrange/policy/`, `tests/policy/`

Scope: a pure, deterministic policy engine returning explainable `PolicyDecision`
objects (allow / deny / approval_required, with reasons, the rule IDs that fired, and the
policy version).
- Authorization: role + attribute checks (tenant, project, site, reservation membership,
  time window). Default deny. Roles alone never grant access to a range — reservation
  membership and window are required.
- Safety classification rules per §11: required approver roles per class; prohibited is
  always denied with no override; controlled validation needs a named target and bounded
  duration; live-fire POC needs charter, route matrix, named stop authority, and
  security/network approval.
- Approval model: `ApprovalRequest`/`Approval` with approver role checks,
  no self-approval, expiry, and binding to the hash of the thing approved (approval is
  void if the content changes).
- Egress policy evaluation: default deny; reject default routes, RFC1918-wide or other
  over-broad prefixes, management-plane and cross-tenant destinations.
- Quota policy primitives (limits per tenant/role) consumed by T05.
- Versioned `PolicyBundle` loaded from YAML with a content hash; a default bundle ships
  in the package.

Acceptance:
1. Table-driven tests cover every role × action in the default bundle; anything not explicitly allowed is denied.
2. A trainee is denied any action on another tenant's or another reservation's range, and outside the access window.
3. Each safety class enforces exactly its §11 approval rule; `prohibited` cannot be approved by any role combination.
4. Self-approval, wrong-role approval, expired approval, and approval of since-changed content are all rejected.
5. Egress evaluation rejects `0.0.0.0/0`, `::/0`, over-broad prefixes, and management/cross-tenant targets, and allows an exact approved prefix.
6. Every decision carries reasons, rule IDs, and the policy bundle version/hash; identical input gives an identical decision.

---

## T04 — Topology validation, revisions, diff

**Plan:** §4.1, §4.2, §10.1 steps 2–3, §7 placement patterns.
**Owns:** `src/cyberrange/topology/`, `tests/topology/`

Scope:
- Semantic validator producing a full list of structured diagnostics (code, severity,
  node/link refs, message) rather than failing on the first: typed port/link
  compatibility; overlapping subnets; unreachable declared flows; **bypass detection** —
  a declared source→target flow whose required inspection node is not on *every*
  lab-data path between them; passive sensors (IDS) must attach only by tap/mirror links
  and must not be on any forwarding path; inline DUTs must have exactly an ingress and an
  egress forwarding attachment; missing observation point (no collector/sensor for a
  flow); plane separation (management/OOB links never join lab-data segments; evidence
  path is out of band); egress default-deny (external enclave nodes require an
  encrypted site-to-site link and an explicit egress allowance); image/licence approval
  via an injected `ApprovalLookup` protocol.
- Immutable revision store: `submit` creates a draft revision; `approve` freezes it with
  a content hash and monotonically increasing revision number; approved revisions can
  never be modified or deleted; a revision with error diagnostics cannot be approved.
  In-memory and sqlite stores. Export/import as YAML for Git review.
- Human-readable graph diff between two revisions: nodes/links/ports/attributes added,
  removed, changed, plus a rendered text form.

Acceptance:
1. Each validation rule has a passing topology and a minimal failing topology asserting the specific diagnostic code.
2. A topology where one of two parallel paths skips the DUT is flagged as bypass; removing the bypass link clears it.
3. An IDS placed inline, or attached with a non-mirror link, is rejected; a tap-attached IDS passes.
4. Approving a revision with errors fails; an approved revision's content cannot change and its hash is stable across store reopen.
5. Diff of a revision against itself is empty; diffs report adds/removes/changes precisely for nodes, links, and attributes.
6. Validation is deterministic: diagnostics are in a stable sorted order.

---

## T05 — Inventory, IPAM, reservations, quotas

**Plan:** §4.2 reservation, §4.3 steps 2–3, §9 duplicate-request behaviour, §4.5 step 2.
**Owns:** `src/cyberrange/inventory/`, `tests/inventory/`

Scope:
- Site inventory: sites with capacity (vCPU, memory, storage), physical DUTs, generator
  ports with speeds, licences, supported adapter families, isolation tier, maintenance
  windows. Each site names its compute/network **provider** (`esxi` or `mock`,
  amendment A1) and, for ESXi, models the vCenter, datacenter, clusters with capacity,
  datastores with free space, approved template locations, the distributed switch, and
  the VLAN range usable for range port groups (connection
  details only as an endpoint name plus `SecretRef`). Loaded from YAML; a sample
  single-site ESXi inventory and a mock-provider inventory ship with the package.
- Allocators: IPAM (non-overlapping subnets from pools, per-tenant), VLAN/VXLAN IDs,
  VRF names, DNS names. Release returns resources; double release is an error.
- Reservation service: time-window-aware exclusive locks on DUTs, generator ports,
  licences; capacity accounting across overlapping windows; quota checks; approval status
  and expiry handling; **idempotency keys** (same key + same request → same reservation;
  same key + different request → conflict). In-memory and sqlite stores; all
  check-and-allocate operations are atomic.
- Emits audit events via `AuditSink`.

Acceptance:
1. Two overlapping reservations for the same exclusive DUT/port: the second fails with a conflict naming the holder; non-overlapping windows both succeed.
2. Capacity is never oversubscribed under concurrent reservation attempts (threaded test against sqlite).
3. Repeating a request with the same idempotency key returns the same reservation and allocates nothing more; a differing payload with that key is rejected.
4. IPAM never hands out overlapping subnets; released subnets become reusable; pool exhaustion is a clear error.
5. Quota excess is rejected before any allocation; a failed reservation leaves no partial locks or allocations behind.
6. Expiring or releasing a reservation frees every lock and allocation it held, and only those.
7. Reservations and allocations survive sqlite reopen.

---

## T06 — Adapter framework and mock provider

**Plan:** §4.4, §5.1 normalized lifecycle, §5.2 capability manifest, §3 adapter runner failure behaviour, §14 "tool adapters behave inconsistently".
**Owns:** `src/cyberrange/adapters/`, `tests/adapters/`

Scope:
- `CapabilityManifest` model with every field group of §5.2, plus approval status and a
  signature/checksum field verified on registration.
- Adapter contract (abstract base / protocol) for the normalized lifecycle:
  discover → validate placement → reserve/attach → configure → start → observe →
  pause/stop → export artifacts → release → cleanup. Every call takes an idempotency key
  and a reservation-bound `WorkloadContext` (scoped, short-lived credential *references*
  only) and returns a frozen `ExecutionReceipt` (resource IDs created, status,
  structured error code, timestamps). Adapters emit health, progress, limits.
- Family interfaces: compute, network, physical lab, access, traffic/attack, telemetry.
- `AdapterRegistry`: register only manifests that are approved and whose checksum
  verifies; lookup by family/capability; version pinning.
- Mock provider: in-memory compute and network adapters (create/clone/configure/
  snapshot/power/delete VMs and containers; segments, routes, ACLs, NAT, port binding,
  mirror/TAP), a mock physical-lab adapter and a mock telemetry adapter. Deterministic,
  with **fault injection** (fail the Nth call, time out, fail on cleanup, partial create)
  and an inspectable provider-state inventory for reconciliation tests.
- Reusable **conformance suite** (a pytest-parametrizable set of checks any adapter must
  pass): idempotent repeat calls, cleanup receipts for everything created, safe stop,
  health reporting, structured errors, refusal to act outside its `WorkloadContext`.

Acceptance:
1. The mock adapters pass the conformance suite; a deliberately broken sample adapter (leaks a resource, non-idempotent start) fails it.
2. Repeating any lifecycle call with the same idempotency key returns the same receipt and creates nothing new.
3. After `cleanup`, the mock provider inventory holds nothing created under that context; cleanup never removes resources of another context.
4. Each fault-injection mode produces a structured error receipt, and the provider inventory truthfully shows any partial resources.
5. The registry rejects unapproved manifests, bad checksums, and duplicate name+version; lookups are deterministic.
6. A `WorkloadContext` carrying a raw secret value instead of a reference is rejected.

---

## T07 — Evidence store and scorecard

**Plan:** §9 evidence package and reliability behaviours, §6.1 scorecard, §6.2 step 6, §7 scorecard, §11 evidence and data.
**Owns:** `src/cyberrange/evidence/`, `tests/evidence/`

Scope:
- Content-addressed, tenant-segregated artifact store (filesystem directory backend +
  in-memory) with sha256 on write, verification on read, retention class, and
  redaction/restriction flag. No overwrite, no delete API except policy-driven disposal
  that leaves a tombstone record.
- `EvidencePackage` builder: run manifest, lifecycle audit extract, traffic/endpoint
  ground truth, DUT and target evidence, scorecard; a package manifest listing every
  artifact hash plus a package digest; export to a directory/zip and `verify` of an
  exported package.
- Evidence qualification: given required evidence sources (from the test case), observed
  artifacts, clock-drift measurements, and phase timeline, classify each phase and the
  run as valid / invalid / partial / failed per §9 (telemetry loss or drift over
  threshold ⇒ invalid, never pass/fail).
- Scorecard: correlate ground-truth stimulus records with DUT observations by
  correlation ID and time window; compute detection/decision correctness, false
  positives, latency (alert/enforcement), throughput/loss, target availability;
  expected-vs-observed table. Measures are only computed for qualified phases.
  Versioned report history with reviewer-controlled release.

Acceptance:
1. Stored artifacts verify; a modified file on disk is detected on read and by package verification.
2. Tenant A cannot read or list tenant B's artifacts.
3. A missing required evidence source yields `partial`/`invalid` with the missing source named — never a pass or fail verdict.
4. Clock drift beyond the threshold invalidates the affected phase only.
5. Scorecard maths is correct on a hand-computed fixture (true/false positives, missed, latency percentiles, loss).
6. Exported package verifies; removing or altering any artifact, or the manifest, fails verification.
7. Disposal leaves a tombstone and never removes artifacts under a retention hold.

---

## T08 — Access: user VPN and site-to-site

**Plan:** §8 (all), §10.2, §10.5, §9 emergency behaviours.
**Owns:** `src/cyberrange/access/`, `tests/access/`

Scope (all simulated — render configurations as text, never touch interfaces or run
`wg`/`openvpn`; key material is produced by an injected `KeyProvider` whose test
implementation returns obvious fakes, and private keys appear only as secret references):
- Common access adapter interface with WireGuard and OpenVPN backends: issue an
  individual, time-bound grant bound to identity, reservation, tenant, routes, expiry;
  render the client config; revoke; list active sessions; emergency disconnect of all
  sessions for a reservation with quarantine flag (evidence untouched).
- Route policy: routes computed from the reservation (assigned jump host or lab
  segment), never from role alone; allowlist; reject default routes, management-plane
  prefixes, other tenants' prefixes; bandwidth limit and source-address validation
  fields; no shared accounts (one grant per identity per reservation).
- Site-to-site: `RouteMatrix` (exact source/destination prefixes, ports/protocols,
  bandwidth and rate limits, DNS, MTU, NAT, ownership, window, expiry, stop authority);
  validation rejecting default routes, broad advertisements, overlap with range or
  other-tenant space unless a NAT design is specified, missing stop authority; per-POC
  tenant VRF; tunnel state machine; **teardown order: withdraw routes → revoke
  credentials → remove keys and firewall rules → verify no path remains**, producing a
  hashed teardown record.
- Audit events for login, session, route assignment, violation, revocation, emergency
  disconnect, under the reservation correlation ID.
- Provide an access-family adapter (T06 contract, `access.*` vocabulary, passing the
  conformance suite) so the merged compiler can realise `external_enclave` nodes and
  `encrypted_site_to_site` links, which it currently rejects as `unsupported_element`
  (T10 review). Wiring the compiler to it is a follow-up change to `compiler/`, owned by
  the orchestrator or a dedicated task.

Acceptance:
1. A trainee grant contains only the assigned jump-host/lab routes; requesting management, cross-tenant, or default routes is rejected.
2. Grants expire by clock; expired or revoked grants are not listed as active and cannot be re-rendered.
3. A second grant for the same identity+reservation returns the existing one (idempotent); two identities never share key references.
4. Emergency disconnect revokes every session of the reservation, sets quarantine, and emits audit events.
5. Route-matrix validation rejects each of: default route, over-broad prefix, unhandled overlap, missing expiry, missing stop authority.
6. Site-to-site teardown executes in the mandated order (asserted via recorded steps), fails closed if route withdrawal fails (credentials are still revoked, record marks incomplete), and the teardown record hash verifies.
7. Rendered WireGuard and OpenVPN configs contain the allowed routes only and no private key material.

---

## T09 — Component catalog and topology templates

**Plan:** §4.1 (palette, templates, variables), §13 MVP definition, §7 control types.
**Owns:** `src/cyberrange/catalog/`, `tests/catalog/`
**Depends:** T04

Scope: a curated component catalog (YAML data in the package) of approved node types
with port definitions, image/firmware versions and approval status, licence needs,
config schema, health checks — and an `ApprovalLookup` implementation for T04.
Template engine: a template is a parameterised topology with a declared variable schema
(type, bounds, allowed values) exposing only approved change points (cohort size,
duration, DUT mode, port speed, traffic scale); instantiation yields a `Topology` that
is then validated by T04. Ship the MVP templates: trainee sandbox, inline IPS/NGFW
(routed and transparent DUT modes), passive IDS; plus EDR and database-firewall
templates as additional control-class patterns.

Modelling rules enforced by the merged T04 validator (see `docs/reviews/T04.md`):
management goes on `oob_management` links (a dual-homed guest spanning both sides of a
DUT is a bypass); each telemetry exporter links directly to its collector (no shared
evidence segment); flows from remote users are declared from the access gateway or jump
host; a routing VM needs role `forwarding`; an inline DUT has exactly two lab-data
forwarding links.

Acceptance:
1. Every shipped template, instantiated with defaults and with each boundary variable value, passes T04 validation with zero errors.
2. Out-of-range, unknown, or wrongly typed variables are rejected; templates cannot be instantiated with variables they do not declare.
3. Cohort-size scaling produces per-trainee isolated segments with non-overlapping addressing.
4. The inline template places the DUT on every source→target path; the IDS template attaches the sensor by mirror only (asserted through T04 diagnostics being clean and by graph inspection).
5. An unapproved or unknown component/image in a topology is reported through the `ApprovalLookup`.
6. Catalog and template files are schema-validated at load; a malformed file fails with a precise error.

---

## T10 — Topology compiler and execution plan

**Plan:** §4.3 steps 1–4 and 6, §10.1 steps 4 and 7, §3 compiler failure behaviour.
**Owns:** `src/cyberrange/compiler/`, `tests/compiler/`
**Depends:** T04, T05, T06

Scope: compile an *approved* topology revision into a frozen, hashable
`ExecutionPlan`.
- Reject unapproved or invalid revisions before any side effect, preserving diagnostics
  and the source revision ID.
- The merged T05 inventory accounts capacity per site, not per vCenter cluster or
  datastore; placement must check that each VM fits a single cluster and datastore with
  free capacity, and pick them deterministically (T05 review nit 8).
- Site selection by capacity, physical ports, throughput, isolation tier, device
  availability, supported adapters, maintenance windows — deterministic, with an
  explanation of why each candidate was accepted or rejected.
- Resolve allocations through T05 (compute, IP space, VLAN/VXLAN, VRF, DNS, access
  routes, appliance interfaces, generator ports) and bind each node/link to an adapter
  from the T06 registry — the compute/network adapter is the one registered for the
  selected site's provider (`esxi` per amendment A1, or `mock`); the compiler itself
  stays provider-neutral and emits only normalized commands. Container nodes on an ESXi
  site compile to a container-host VM step plus a container step.
- Emit plan steps as a DAG in the order of §4.3 step 4 (reserve → segments → compute →
  appliances → access and tools → telemetry → bootstrap → readiness checks), each step
  with adapter, normalized command, parameters, dependencies, deterministic idempotency
  key, timeout, retry budget, and its compensating action.
- Derive the teardown plan in reverse dependency order per §4.3 step 6 / §10.1 step 7
  (stop stimuli → revoke access → collect evidence → detach tools → remove workloads →
  release networks and addresses → revoke secrets → reconcile).
- Produce the expected connectivity matrix (allowed and prohibited paths) used by
  readiness checks. Include as prohibited: lab-data traffic forwarded through collectors
  or the OOB management network between hosts on opposite sides of an inspection node —
  the T04 validator deliberately does not flag those shared out-of-band paths, so
  readiness must prove they do not forward (T04 review nit 12).

Acceptance:
1. Compiling the same revision against the same inventory state twice yields plans with identical hashes and idempotency keys.
2. Unapproved or invalid revisions are rejected with no allocation made (inventory state unchanged).
3. The plan DAG is acyclic, every dependency precedes its dependent, and the stage ordering of §4.3 holds; teardown is a valid reverse order with access revoked before addresses are released.
4. When no site satisfies the constraints, compilation fails with per-site reasons; when allocation fails midway, everything allocated for this compile is released.
5. Every step that creates something has a compensating action; every node and link in the revision is covered by at least one step.
6. The connectivity matrix lists declared flows as allowed and management/cross-zone paths as prohibited.

---

## T11 — Stimulus adapters: TRex, Ostinato, Atomic Red Team, Caldera

**Plan:** §5 (all), §6.3, §10.3 safeguards, §9 generator-violation behaviour.
**Owns:** `src/cyberrange/stimulus/`, `tests/stimulus/`
**Depends:** T06

Scope: four traffic/attack-family adapters implementing the T06 contract, each split
into adapter logic and a `Driver` protocol with a **simulated driver only** (no network
clients, no subprocesses; emulation content is identifiers and metadata — technique IDs,
profile names, stream definitions as declarative field specs — never payloads or
executable commands). Each ships a capability manifest.
- TRex: reserve ports, map logical source/sink roles, accept STL/ASTF profile
  references, enforce rate and duration budgets; evidence: throughput, loss, latency,
  flow counters, port health, profile version.
- Ostinato: bind interfaces, validate declarative stream definitions, bounded crafted
  streams; evidence: stream counters, capture references, profile version, errors.
- Atomic Red Team: run vetted technique IDs from an allowlist on named range-owned
  endpoints; enforce OS prerequisites, cleanup, safety tier, snapshot-before rule;
  evidence: technique result, timestamps, cleanup state, telemetry references.
- Caldera: controller and agents deployed only inside the range; approved adversary
  profile and planner references; evidence: operation status, ATT&CK mapping, agent
  evidence, stop and cleanup receipt.
- Shared safety layer: rate/duration/volume budgets, target ownership check (targets
  must be nodes of the reserved topology flagged range-owned), egress check, and an
  **emergency stop** that halts the stimulus and returns a stop receipt while retaining
  results so far.
- Simulated drivers generate seeded, reproducible ground-truth records.

Acceptance:
1. All four adapters pass the T06 conformance suite.
2. A request exceeding rate, duration, or volume budget is rejected before start; a running stimulus stops itself when the duration budget is reached.
3. A target not in the reserved topology, not range-owned, or with unmet OS prerequisites is rejected.
4. A technique ID or adversary profile outside the approved allowlist is rejected; nothing is substituted.
5. Atomic Red Team runs record cleanup state and refuse to start without a snapshot receipt when the technique requires one.
6. Emergency stop mid-run yields a stop receipt and preserves partial ground truth; cleanup afterwards leaves the mock inventory empty.
7. Same seed and inputs give byte-identical ground-truth records.

---

## T12 — Test-case catalog and resolver

**Plan:** §6 (all), §10.3 steps 1–5, §5 integration approach.
**Owns:** `src/cyberrange/testcases/`, `tests/testcases/`
**Depends:** T03, T04, T06

Scope:
- Models and YAML catalog for `TestCase` (objective, variants, target control class,
  prerequisites, safety class, expected observations, assertions, cleanup),
  `StimulusRequirement` (source/destination roles, protocol or endpoint behaviour,
  volume, duration, required path, expected telemetry — tool-independent), and
  `BindingRule` (predicate, preferred adapters, fallback order, policy restrictions,
  resource/licence constraints). Immutable versioned test-case revisions.
- Ship 12–16 curated test cases across IPS/NGFW, IDS, EDR, and database firewall
  families, described at the level of intent and metadata (e.g. "baseline business HTTP
  mix", "malformed-header protocol variation", "ATT&CK T1082 discovery visibility") and
  the §6.3 initial binding rules.
- Resolver: validate topology roles and inspection path (via T04), then filter adapters
  by approval, capability, capacity, placement, interface mapping, licence, target OS,
  tenant policy, and safety class (via T03); compose a multi-tool bundle when a test
  case has several requirements; output a frozen, explainable `StimulusPlan` (selected
  tools, roles, timing phases baseline/stimulus/recovery/cooldown, rate ceilings,
  expected telemetry, rationale per choice, rejected candidates with reasons, fallback
  used, approval requirement).
- Authorized compatible override: a user may pick another adapter only from the
  eligible set; the override is recorded.
- Egress: evaluate the topology's egress allowances with the merged policy engine
  (`PolicyEngine.evaluate_egress_rules`), whose default minimum prefix (/24, /64) is
  deliberately stricter than T04's authoring check (/8, /32); a denial must surface as an
  explained resolver rejection, not an exception (T03 review nit 1).
- **No silent fallback**: if any requirement has no eligible approved binding, the result
  is `NEEDS_AUTHORING` naming the unmet requirement; no plan is produced.

Acceptance:
1. Resolution is deterministic: identical inputs give an identical plan hash, independent of registry insertion order.
2. Each §6.3 binding row is exercised: the preferred engine is chosen when eligible, and the plan explains why.
3. Removing the only eligible adapter for a requirement yields `NEEDS_AUTHORING` (no substitution); removing a preferred adapter with an approved fallback uses the fallback and records it.
4. A topology lacking the required role or inspection path is rejected with the specific reason.
5. An override outside the eligible set is rejected; a valid override is recorded in the plan.
6. A test case whose safety class requires approval produces a plan flagged approval-required with the T03 decision attached; a prohibited class is refused.
7. Every shipped test case loads, validates, and resolves against a matching shipped-style topology fixture with the mock/stub manifests.

---

## T13 — Durable workflow engine and range lifecycle

**Plan:** §4.3 steps 5–6, §3 workflow failure behaviour, §9 reliability behaviours, §10.1 steps 5–7, §12 orphaned-resource target.
**Owns:** `src/cyberrange/workflow/`, `tests/workflow/`
**Depends:** T02, T05, T06, T10

Scope:
- Durable workflow engine over sqlite (and in-memory): persists every step state
  transition before and after the side effect; executes plan DAG steps through adapters
  with idempotency keys, per-step timeouts, bounded retries with backoff (via `Clock`),
  and compensation in reverse order on failure. A crashed/restarted engine resumes from
  persisted state without repeating completed side effects.
- Schedule `ReservationService.expire_due()` from the workflow (T05 only expires on
  call), and screen every caller-supplied string (actor, reasons) before any committed
  state change, since T05 builds audit events after commit (T05 review nits 5, 11, R2).
- The merged T10 plan: execute `plan.steps` in stored (topological) order, resolving each
  `PlanStep.adapter` pin via the registry; step IDs are revision-derived, so key durable
  state by (plan or reservation ID, step ID); teardown relies on provider cascade plus the
  final per-family `lifecycle.cleanup`; release the plan's reservation after teardown to
  free IP/VLAN/VRF/DNS (see the compiler module docstring and `docs/reviews/T10.md`).
- Range lifecycle service driving `RangeState`: provision → configure → readiness
  verification (connectivity matrix, collector reachability, time sync, expected deny
  paths, access restriction via mock checks) → Active with a reset checkpoint; reset;
  expiry; teardown using the compiled reverse plan; archive. A failed readiness check
  leaves the range inaccessible.
- Failure handling: on unrecoverable failure either roll back fully or stop in a safe
  state with an explicit list of operator actions — never silent leftovers.
- Reconciliation: compare provider inventory with receipts; report orphans (in provider,
  not in any manifest) and missing resources; **only ever delete resources recorded in
  that reservation's receipts**.
- Everything audited.

Acceptance:
1. A standard template provisions to Active and tears down to Archived against the mock provider, leaving provider inventory and T05 allocations empty.
2. For a fault injected at each plan step in turn, the workflow compensates and leaves zero resources, or stops with explicit operator actions listing exactly what remains (asserted against provider inventory).
3. Killing the engine mid-plan (simulated by discarding the object) and resuming from sqlite completes without duplicating any resource.
4. Submitting the same provision request twice yields one workflow and one resource set.
5. Retries stop at the budget; a step timeout triggers compensation.
6. Reconciliation reports a planted orphan and does not delete it; teardown never touches a resource belonging to another reservation.
7. A failed readiness check ends in a non-Active state with no access granted, evidence and audit retained.

---

## T14 — Run controller, run manifest, emergency stop

**Plan:** §6.2 steps 5–6, §9 (lifecycle and reliability behaviours), §10.3 steps 6–7.
**Owns:** `src/cyberrange/runs/`, `tests/runs/`
**Depends:** T02, T03, T04, T06, T07, T11, T12, T13

Scope:
- Build a signed `RunManifest` from an approved `StimulusPlan` (pinning topology and
  test-case revisions, adapters and versions, profiles, seed, limits, policy version,
  approvals, schedule, correlation ID); signing via an injected `Signer` protocol with an
  HMAC test implementation keyed by a secret *reference*. A run cannot start without
  required approvals bound to the manifest hash.
- Run controller driving `RunState`: dry health check → baseline → stimulus → recovery →
  cooldown/observation on a synchronized timeline with one correlation ID passed to every
  adapter; collect ground truth and artifacts into T07; score; clean up (stop adapters,
  revoke run identity, save evidence).
- Safety monitors evaluated between/within phases: traffic-path violation, target health
  threshold, telemetry loss, clock drift, configuration drift versus the manifest. Each
  maps to the §9 behaviour: emergency stop + revoke runner identity + isolate source
  while retaining evidence; or pause/mark phase invalid; or flag drift.
- Operator emergency stop at any point.
- Driving the merged T11 stimulus adapters (see the `cyberrange.stimulus` package
  docstring and `docs/reviews/T11.md`): plant the reserved topology's range-owned
  `lab_data` nodes, tenant-scoped, via `plant_range_node`; put an opaque `secret://`
  `engine_control` reference in every stimulus `WorkloadContext`; verify the Atomic Red Team
  snapshot receipt against the T13 reset checkpoint (T11 only checks its format); issue a
  settling call at each phase end; export ground truth before cleanup; expect
  `engine_busy` on a mid-run configure.
- T12 resolves against stand-in manifests in `testcases/fixtures.py`; once T11 is merged,
  resolve against the real T11 manifests and align or retire the stand-ins. Ship or build
  at least one multi-requirement test case so a bundled run is exercised (T12 review).
- Calling T07 `qualify()`: pass the complete phase timeline and every required evidence
  source from the test case — it trusts both, so an empty `required` or a source scoped to
  a missing phase qualifies as valid with nothing enforced (T07 review nit). Reject
  observations whose `observed_at` precedes `sent_at` before scoring.
- Idempotent run requests.

Acceptance:
1. A happy-path run goes Draft → … → Closed, producing a verified evidence package and a `valid` scorecard, with the same correlation ID on every adapter call and artifact.
2. A run without required approval, or whose manifest changed after approval, cannot start.
3. Manifest signature verifies; any field change breaks it; two runs from the same plan and seed produce identical manifests apart from run ID and timestamps.
4. Each safety monitor trigger produces its §9 behaviour, the run ends Stopped/Invalid/Degraded as appropriate, evidence collected so far is retained, and cleanup still runs.
5. Telemetry loss or drift during a phase yields an invalid/partial result, never pass or fail.
6. Emergency stop halts all running adapters, and a second stop is a no-op.
7. A duplicate run request returns the existing run and does not start a second stimulus.

---

## T15 — POC charter, blueprints, bake-off

**Plan:** §7 (all), §10.4, §11 live-fire class.
**Owns:** `src/cyberrange/poc/`, `tests/poc/`
**Depends:** T07, T09, T12, T14

Scope: `PocCharter` (product baseline, topology mode, scope, permitted test cases,
scorecard definition, data handling, duration, safety mode, stop authority) with
approval via T03; control-class blueprints mapping IDS/IPS/NGFW/DB-firewall/EDR to
placement pattern, primary measures, and special gate (each gate an executable check);
mandatory baseline phase before any negative stimulus; observe-only → enforcement gate;
bake-off: N candidates each get the **same pinned manifest inputs in separate ranges**
(never a shared chain), then a comparison report across scorecards that refuses to
compare runs whose pins differ or whose evidence is not valid; vendor JIT management
access scoped to a separate management boundary (no generator, cross-tenant,
control-plane, or unapproved target access); closeout checklist.

Also (from T23/T25 reviews): the approved charter is the source of the site-to-site route
matrix — implement a production `RouteMatrixSource` (the compiler's injectable source in
`compiler/access_wiring.py`) that reads the matrix from the approved charter bound to the
reservation, fails closed when none is approved, and never invents defaults. Bake-off
candidates must each resolve with no control-class or OS mismatch (T25 resolver codes).

Acceptance:
1. A POC cannot be provisioned without an approved charter; test cases outside the charter are refused.
2. Each control-class special gate passes on a conforming topology and fails on a violating one.
3. Negative stimulus cannot start before a healthy baseline; enforcement cannot be enabled without the explicit gate.
4. Two candidates receive manifests identical in every pinned field; the comparison refuses mismatched pins and non-valid evidence.
5. A vendor operator's access request for generator, control-plane, or another tenant's resources is denied; management-zone access is time-bound.
6. Closeout records vendor access revocation, DUT restore, secret/licence removal, and release.

---

## T16 — REST API

**Plan:** §3 portal/API component, §4.1, §10 scenarios, §13 orchestrator acceptance gate.
**Owns:** `src/cyberrange/api/`, `tests/api/`
**Depends:** T02–T14

Scope: FastAPI application with a composition root wiring all services (in-memory by
default, sqlite via settings). Versioned routes under `/api/v1` for: catalog and
templates; topologies (create, validate, diagnostics, submit, approve, revisions, diff);
reservations; ranges (provision, state, reset, teardown, reconcile); test cases and
resolve (plan preview with explanation); runs (create, approve, start, state, timeline,
emergency stop); evidence (package, scorecard, export); access grants; audit query;
health. Authentication via a pluggable identity dependency (a header-based test identity
provider for the MVP, clearly marked non-production); every route authorises through T03
and is tenant-scoped; errors map `CyberRangeError.code` to stable HTTP problem responses;
idempotency via `Idempotency-Key` header on mutating routes. OpenAPI schema exported to
`docs/openapi.json` by a test-checked script.

**Also owns:** `docs/openapi.json`

Integration notes for T16 (from reviews): expose `TeardownResult` fields
(`reservation_released`, `already_absent`, `empty_evidence_exports`, `unverified_steps`)
truthfully; a POC reservation's runs must go through `cyberrange.poc.PocSessionService`
(T15, merging separately) — until T15 merges, refuse run requests on reservations bound to a
charter rather than calling the run controller directly, and leave POC routes for a
follow-up; enforce RBAC before calling access services (T08) and pass the same parameters on
grant repeats; `RangeLifecycleService` re-exports (`AccessSweeper`, `AccessSweepResult`,
`StepNote`) may be imported from `cyberrange.workflow.lifecycle`.

Acceptance:
1. An API test walks template → topology → validate → approve → reserve → provision → resolve → run → evidence → teardown end to end.
2. Unauthenticated requests get 401; wrong role 403; cross-tenant access to any resource is 404/403 and never leaks existence details.
3. Invalid topologies return diagnostics; domain errors return the documented problem shape with the stable code.
4. Repeating a mutating request with the same `Idempotency-Key` returns the same resource.
5. Emergency stop endpoint stops a running run and is restricted to authorised roles.
6. `docs/openapi.json` matches the app (test fails when stale).

---

## T17 — n8n-style visual topology designer (web)

**Plan:** §4.1, §10.1 step 1, §2 principle "the canvas is not the source of truth"; **amendment A2** (read it first — it is the UX specification).
**Owns:** `frontend/`, `src/cyberrange/web/`, `tests/web/`
**Depends:** T16

Scope: a single-page topology editor with the look and interaction model of the n8n
workflow editor, built with Vue 3 + Vue Flow (`@vue-flow/core`, `background`,
`controls`, `minimap`) + TypeScript + Vite in `frontend/`, building into
`src/cyberrange/web/static/` (git-ignored) and served by the API at `/designer`. All
assets are bundled — no CDN or other external requests at runtime. Original code, icons,
and styling; nothing copied from n8n.
- Canvas: dotted grid, pan/zoom/fit, zoom controls, minimap; rounded node cards with type
  icon, name, subtitle (role · zone), status badge, and typed port handles; smooth curved
  typed edges drawn handle-to-handle, styled per link type; "+" on a handle to add and
  connect a node in one step; sticky notes.
- Node creator: right-hand sliding panel (button and Tab key), searchable and grouped by
  category, fed by the catalog API; drag or click to add.
- Node details panel on double-click: forms generated from the component config schema;
  port and addressing editing; link details panel for link type, zone, bandwidth.
- Typed connections: incompatible port/link combinations are refused at drag time with a
  reason; server validation diagnostics appear as badges on the offending nodes/edges and
  in a problems drawer that focuses the element on click.
- Top bar: editable name, revision/status tag, save draft, validate, submit for review;
  templates gallery with a variable form; revision list and visual diff; YAML/JSON
  import/export; when a range is provisioning, per-node live state from the API.
- Editing: multi-select, copy/paste, duplicate, delete, undo/redo, keyboard shortcuts.
- The server topology is authoritative; layout positions and sticky notes are stored as
  hints outside the topology content hash; no provider commands or credentials.

Acceptance:
1. Playwright tests (Chromium is preinstalled; run with `--trace off`) cover: open the node creator, search, add two nodes, connect them by dragging handles; an incompatible connection is refused with a message; load a template from the gallery; validation errors show as badges and in the problems drawer; edit a parameter in the node details panel; undo/redo; save and reload round-trips including positions.
2. Exported YAML loads through the domain model with a hash identical to the server's stored draft; moving nodes or adding sticky notes does not change the topology content hash.
3. No network request leaves the app origin (asserted in Playwright).
4. `npm run build`, `npm run lint`, and `npm run test` (unit tests for the graph ↔ topology mapping and the connection-compatibility rules) pass; the API serves the built app at `/designer` and returns a clear message when it has not been built.
5. Screenshots of the editor (empty canvas, populated topology with diagnostics, node creator open, node details open) are saved to `docs/designer/` for orchestrator review of the n8n-like UX.

**Also owns:** `docs/designer/`

---

## T18 — CLI, end-to-end scenarios, runbooks

**Plan:** §10 (all five scenarios), §12 runbooks and service targets, §13 acceptance gates, §14 first-30-days mock exercise.
**Owns:** `src/cyberrange/cli.py`, `tests/e2e/`, `tests/cli/`, `docs/runbooks/`, `docs/acceptance.md`, `src/cyberrange/evidence/` and `tests/evidence/` (T07 gaps only)
**Depends:** T15, T16, T19, T30

Scope:
- Known T07 gaps to close here or in a follow-up before `verify` ships:
  `verify_package_zip` raises on a truncated/corrupt archive instead of reporting
  `ok=False`, and `ReportHistory.release()` on an already-released report supersedes it
  (see `docs/reviews/T07.md`).
- `cyberrange` CLI (argparse): validate a topology file, diff revisions, instantiate a
  template, compile a plan (dry run), run a full mock scenario, verify an evidence
  package, daily health check and orphan reconciliation report, serve the API.
- End-to-end tests, one per plan §10 scenario, against the mock provider: (1) authoring →
  provisioning → teardown with injected partial failure; (2) trainee/trainer remote
  access including isolation and expiry; (3) test-case selection and stimulus resolution
  through to scorecard; (4) two-candidate IPS/NGFW bake-off; (5) site-to-site POC
  including fail-closed route withdrawal. Scenario 1 additionally runs against the ESXi
  adapter backed by the T19 fake vSphere client, and an **opt-in live smoke test**
  (skipped unless `CYBERRANGE_ESXI_HOST` and credential env vars are set) provisions and
  fully deprovisions one small template on a real ESXi host.
- `docs/acceptance.md`: a matrix mapping each §13 acceptance gate to the tests that
  demonstrate it (mock-level) and stating plainly what still needs real infrastructure.
- `docs/runbooks/`: daily health check, pre-event readiness, emergency response,
  closeout — written against the actual CLI/API commands.

Acceptance:
1. Each of the five scenario tests passes and asserts its scenario's "evidence and acceptance"/"safeguards" paragraph from the plan.
2. After every e2e test, provider inventory, allocations, and active access grants are empty, and the audit chain verifies.
3. CLI commands have tests for success and failure exit codes; `cyberrange scenario run` produces a verifiable evidence package on disk.
4. `docs/acceptance.md` references only tests that exist (checked by a test).
5. Runbook command snippets are exercised by a test that extracts and runs them in dry-run mode.

---

## T19 — VMware ESXi (vCenter + VDS) provider adapter

**Plan:** §4.4 compute and network families, §4.3 steps 5–6, §9 provider-timeout behaviour; **amendment A1** (read it first).
**Owns:** `src/cyberrange/providers/esxi/`, `src/cyberrange/providers/__init__.py`, `tests/providers/`, `docs/providers/esxi.md`
**Depends:** T06

Scope: compute and network adapters for ESXi hosts managed by **vCenter with distributed
switches**, implementing the T06 contract and capability manifest, registered under
provider name `esxi`. Standalone hosts and standard vSwitches are not supported: on
connect the adapter checks it is talking to vCenter and that the configured VDS exists,
and fails closed otherwise.
- A narrow `VSphereClient` protocol expressing only the operations the adapters need
  (connect/about, find template, clone VM to cluster/resource pool/datastore/folder,
  reconfigure CPU/memory/NICs with distributed-port backing, power on/off,
  snapshot/revert/remove, destroy VM, create/remove folder and resource pool,
  create/reconfigure/remove distributed port group with VLAN and security policy,
  create/remove VDS port-mirroring session, list inventory under a folder and port
  groups by name prefix, wait for task). Two implementations: `PyVmomiClient` (real;
  imports `pyVmomi` lazily so the package works without the optional `esxi` extra; TLS
  verification on by default; credentials resolved from `SecretRef` → environment at
  connect time, never stored or logged) and `FakeVSphereClient` (in-memory vCenter model
  with datacenter, clusters, datastores, one or more VDS; deterministic; same
  fault-injection modes as the T06 mock provider).
- Compute adapter: clone from approved template, configure, power, snapshot for the reset
  checkpoint, revert, destroy. Every VM is placed in the reservation's folder and
  resource pool and tagged with reservation ID and idempotency key; idempotent create
  finds the existing VM by that key.
- Network adapter: one distributed port group per segment on the inventory-named VDS with
  the allocated VLAN, named `cr-<reservation>-<segment>`; TAP links via a port-mirroring
  session, or a promiscuous port group when the site forbids mirroring sessions; port
  group security policy defaults to reject promiscuous/MAC change/forged transmits. The
  adapter **never creates, reconfigures, or removes a distributed switch or its uplinks**,
  and refuses a VLAN outside the site's range-allocated VLAN range.
- **Ownership guard**: before any destructive call the adapter verifies the VM is in the
  reservation's folder and tagged with that reservation ID, or that the port group /
  mirror session carries the reservation's name prefix and annotation; otherwise it
  refuses with a structured error. Cleanup enumerates only those objects, and refuses to
  delete a port group that still has ports connected to VMs outside the reservation.
- vSphere task failures and timeouts map to structured error receipts that truthfully
  list partial resources; the adapter exposes provider inventory for reconciliation.
- Conformance subject (T06 review R3-1): the provider-truth `inventory` view must give
  shared or unowned objects (the VDS, uplink port groups, templates) only stable identity
  and ownership/running state — no config versions, counters, timestamps, or transient
  vSphere task objects — otherwise correct adapters fail the strict outside-reservation
  comparison.
- `docs/providers/esxi.md`: prerequisites (vCenter 7/8, VDS, the minimal service-account
  privileges from amendment A1, template preparation, cluster/datastore selection, VLAN
  range trunked on the VDS uplinks), configuration, and how to run the live smoke test.

Acceptance:
1. Both adapters pass the T06 conformance suite against `FakeVSphereClient`.
2. Provisioning then cleanup of a multi-VM, multi-segment range leaves no range objects in the fake; a pre-existing unrelated VM, distributed port group, and the VDS itself are byte-for-byte unchanged.
3. A destructive call on a VM outside the reservation folder, a VM tagged for another reservation, or a port group without the reservation's prefix/annotation is refused and nothing changes; no code path can delete or reconfigure a VDS (asserted by the fake recording zero such calls across the whole test suite).
4. Repeating create with the same idempotency key returns the same receipt and one VM/port group; a clone interrupted after the VM exists (fault injection) is completed, not duplicated, on retry.
5. Each fault mode (task error, timeout, failure during cleanup, partial NIC attach) yields a structured error receipt and an accurate partial-resource list.
6. Snapshot then revert restores the recorded VM state in the fake; reset uses it.
7. Connecting to a non-vCenter endpoint, a missing VDS, or requesting a VLAN outside the allocated range fails closed with a structured error.
8. `import cyberrange.providers.esxi` works without `pyVmomi` installed (tested by blocking the import); `PyVmomiClient` is unit-tested against stubbed `pyVmomi` objects for call shape, and no test or log output contains a credential value.

---

## T20 — Compiler operation-support check for provider sites

**Plan:** §3 compiler failure behaviour ("reject invalid plans before side effects"), §4.3 step 1; amendment A1. Raised by the T19 review (`docs/reviews/T19.md`, integration analysis).
**Owns:** `src/cyberrange/compiler/`, `tests/compiler/`
**Depends:** T10, T19

The compiler binds adapters per family but never checks that the bound adapter's manifest
declares the operation each step needs. On an ESXi site, a container node
(`compute.container.create`) or a routed link (`network.route.add/remove`) therefore
compiles and reserves resources, then fails at execution time with
`unsupported_operation` — fail-closed, but after side effects.

Scope: at bind time, verify every emitted step's (and compensation's and teardown step's)
operation is declared by the bound adapter's manifest; otherwise reject the compile before
any reservation with `unsupported_operation`, naming each node/link, the operation, the
site, and the adapter. Keep the rejection explainable for the API and the designer.

Acceptance:
1. Compiling a topology with a container node or routed link against an ESXi site with the T19 adapters registered fails with `unsupported_operation` before any reservation or allocation (inventory unchanged), naming the elements.
2. The same topology compiles against a mock site whose adapters declare those operations.
3. Every step, compensation, and teardown step in a successful plan is declared by its bound adapter's manifest (property test over the shipped templates once T09 lands, and over existing compiler fixtures now).

---

## T21 — Telemetry adapter for vCenter (ESXi) sites

**Plan:** §4.4 telemetry family, §9 evidence path; amendment A1. Raised by the T09 review (`docs/reviews/T09.md`, integration finding 1).
**Owns:** `src/cyberrange/providers/esxi/telemetry.py`, `src/cyberrange/providers/esxi/site.py`, `src/cyberrange/providers/esxi/manifests.py`, `src/cyberrange/providers/esxi/testing.py`, `src/cyberrange/providers/esxi/__init__.py`, `tests/providers/`, `docs/providers/esxi.md`
**Depends:** T06, T19

Every shipped template has an evidence-collector node, but `build_esxi_adapters` registers
only compute and network adapters, so every template fails to compile on a vCenter site
with `adapter_not_registered` (telemetry). On vCenter the collector itself is a VM cloned
by the compute adapter; what is missing is the telemetry-family adapter that configures
collection on it.

Scope: an `esxi-telemetry` adapter implementing the T06 telemetry family
(`telemetry.collector.attach/detach`, `source.configure/remove`, `collection.start/pause/stop`,
`artifacts.export`) for vCenter sites. It binds to collector VMs and sources that the
compute/network adapters created for the same reservation (ownership checked against the
vSphere inventory, fail closed), and records collection configuration and artifact
references as simulated, provider-neutral state — it never contacts a real collector or
shells into a guest. `build_esxi_adapters` registers it alongside compute and network, with
a sealed manifest. Document in `docs/providers/esxi.md` that real collector integration
(syslog/flow/PCAP agents in the guest) is a later extension.

Acceptance:
1. The adapter passes the T06 conformance suite against the fake vSphere client.
2. Every shipped T09 template compiles on the ESXi sample inventory using only `build_esxi_adapters` (no mock adapters registered), and still compiles on the mock site.
3. Attaching to a collector VM of another reservation, an unowned VM, or a non-collector VM is refused and nothing changes.
4. No credentials, guest commands, or raw collector configuration text appear in receipts, inventory rows, or audit details.

---

## T22 — Align shipped test-case catalog with the real stimulus adapters

**Plan:** §6.1–6.3, §13 MVP (10–20 curated test cases). Raised by the T14 worker report.
**Owns:** `src/cyberrange/testcases/`, `tests/testcases/`, `src/cyberrange/runs/catalog.py`, `tests/runs/`
**Depends:** T11, T12, T14

T12 shipped its catalog and binding rules against stand-in manifests (`testcases/fixtures.py`)
whose vocabulary differs from the merged T11 adapters: adapter names (`trex-traffic` vs
`trex`), capability tags (`stateful`, `replay` vs `traffic.stateful`, `packet.craft`, …),
and profile/technique/adversary names not on the T11 allowlists. Against the real
manifests 12 of the 15 shipped cases resolve to `NEEDS_AUTHORING` and 3 to `REJECTED`. T14
worked around this with its own six-case catalog in `runs/catalog.py`.

Scope: rewrite `testcases/data/test_cases.yaml` and `binding_rules.yaml` (and the §6.3
rows) in the real T11 vocabulary; retire `testcases/fixtures.py` stand-ins in favour of the
real T11 manifests in tests; fold T14's `runs/catalog.py` cases (including the
multi-requirement bundle) into the single shipped catalog and remove the duplicate, updating
T14 tests to use it. Keep all T12 guarantees: no silent fallback, no hard-coded tool names
in resolver logic, prohibited content refused at load, metadata-only content.

Acceptance:
1. Every shipped test case resolves to a plan (not NEEDS_AUTHORING or REJECTED) against the real T11 manifests on a matching topology, and runs end to end through the T14 controller to a verified evidence package.
2. All T12 acceptance tests pass against the real T11 manifests; no stand-in manifests remain.
3. There is exactly one shipped catalog; `runs/catalog.py` is removed or reduced to a thin loader of it.
4. At least one shipped multi-requirement test case bundles two or more tools.

---

## T23 — Access integration: revoke before teardown, compiler site-to-site wiring

**Plan:** §4.3 step 6 (teardown order: stop stimuli → revoke access → …), §8.2, §10.5; invariant 7. Raised by the T08 review (`docs/reviews/T08.md`, integration findings).
**Owns:** `src/cyberrange/workflow/lifecycle.py`, `tests/workflow/`, `src/cyberrange/compiler/`, `tests/compiler/`, `tests/e2e/test_site_to_site.py`
**Depends:** T08, T10, T13, T20

1. **Lifecycle ordering.** `RangeLifecycleService._teardown` runs the whole compiled
   teardown and only then calls the `AccessRevoker`, so users and tunnels stay live while
   workloads and segments are removed. Revoke access before any teardown step that removes
   workloads or networks (immediately after stopping stimuli); if revocation raises, stop
   before anything is removed and leave the range in Teardown with the reservation held.
   Cover `teardown` and `expire_due`, and add a lifecycle test asserting the order against a
   mock-provider range with `ReservationAccessRevoker`.
2. **Compiler wiring.** Realise `external_enclave` nodes and `encrypted_site_to_site` links
   with the T08 access adapter instead of `unsupported_element`: emit `access.tunnel.create`
   and `access.route.assign` steps with their compensations, `REVOKE_ACCESS` teardown steps
   ordered before workload and network removal, and supply a route matrix. The route matrix
   comes from the topology's external enclave declaration plus the reservation (exact
   prefixes, ports/protocols, bandwidth, rate limits, DNS, MTU, NAT, expiry, stop
   authority); if the domain model cannot carry it, fail closed with a clear error and
   report the needed domain change rather than inventing defaults. The T20 operation-support
   check must keep passing. Also schedule the T08 `sweep_expired` calls (grants and tunnels)
   from the lifecycle's expiry path, and build the access scope's management and tenant
   prefixes from authoritative inventory/reservation data (T08 review).
3. **End to end.** `tests/e2e/test_site_to_site.py`: a live-fire POC topology with an
   external enclave compiles, provisions, validates the tunnel, and tears down in the
   mandated order on the mock provider, leaving no access, tunnel, route or allocation.

Acceptance:
1. Teardown revokes all grants and tunnels before any workload or network removal step runs; a failing revocation leaves the range in Teardown, removes nothing, and keeps the reservation held.
2. A topology with an external enclave and site-to-site link compiles against a site with the access adapter registered, and is still rejected with `unsupported_operation` on a site without it.
3. The site-to-site e2e test passes, and the teardown record from T08 verifies.

---

## T24 — Templates, components and stimulus roles aligned; template-to-run test

**Plan:** §4.1 templates, §6.2 resolver, §7 control-class placements (database firewall between application and synthetic database), §13 MVP. Raised by the T22 review (`docs/reviews/T22.md`, follow-ups).
**Owns:** `src/cyberrange/catalog/`, `tests/catalog/`, `src/cyberrange/stimulus/manifests.py`, `src/cyberrange/stimulus/trex.py`, `src/cyberrange/stimulus/ostinato.py`, `tests/stimulus/`, `src/cyberrange/testcases/data/`, `tests/testcases/`, `tests/e2e/test_template_to_run.py`
**Depends:** T09, T11, T14, T22

The shipped test cases resolve only on hand-built test topologies: no shipped component has
the `traffic_sink` role the cases target, no template defines the generator→sink flows the
cases need, and the T11 traffic manifests list no `database` destination role, so the
database-firewall cases cannot target a database as plan §7 describes.

Scope: align roles across the three layers so a test case resolves on an instantiated
shipped template. Add the missing destination roles (including `database`) to the TRex and
Ostinato manifests (re-sealed; conformance must still pass), add the roles/flows the
templates need, retarget the database-firewall cases at the database, and add an
end-to-end test that, for each shipped template, instantiates it, validates and approves
the revision, compiles on the mock site, provisions through the T13 lifecycle, resolves
every compatible shipped test case against it, runs it through the T14 controller to a
CLOSED, VALID, verified package, and tears down to an empty inventory. Also add a
resolver-side volume check if it is a small, contained change in `testcases/`; otherwise
report it.

Acceptance:
1. Every shipped test case resolves on at least one instantiated shipped template, with no fallback or override.
2. The template-to-run e2e test passes for every template with at least one compatible case, ending with an empty provider inventory and released allocations.
3. Database-firewall cases target a `database`-role node between application and database.
4. All T09, T11 and T22 acceptance tests still pass.

---

## T25 — Resolver: control-class, target-OS and volume compatibility

**Plan:** §6.2 step 2 (filter by capability, placement, target OS, …, safety class), §7, §9. Raised by the T24 review (`docs/reviews/T24.md`, finding 1).
**Owns:** `src/cyberrange/testcases/`, `tests/testcases/`, `tests/e2e/test_template_to_run.py`, and (rework, after T26 merged) `tests/runs/`
**Depends:** T12, T22, T24, T26

The resolver never checks the test case's control class against the topology (IDS and NGFW
cases resolve and score CLOSED/VALID on an IPS range — the wrong control is evaluated) or the
target OS against the target node (a Windows-only technique resolves on a Linux endpoint and
only fails at adapter configure time), and it does not check `max_volume_bytes`.

Scope: reject with explainable, stable codes when the topology's inspection node(s) do not
match the case's control class, when no eligible target node satisfies the requirement's
target OS, and when a binding's implied volume exceeds the adapter's volume budget (fall
through to the next candidate or NEEDS_AUTHORING as for other capacity limits). Then make
`tests/e2e/test_template_to_run.py` use the resolver's own verdicts instead of its
hand-written compatibility table, and assert that incompatible cases are rejected with the
right codes.

Acceptance:
1. An IDS or NGFW case on an IPS-only topology, and vice versa, is rejected with a control-class code; compatible pairs still resolve.
2. A Windows-only requirement on a Linux-only target set is rejected (or NEEDS_AUTHORING) with an OS code before any run.
3. An over-volume binding never reaches a plan; it falls through or is NEEDS_AUTHORING.
4. The template-to-run e2e uses only the resolver to decide compatibility and still passes for every template.

---

## T26 — Remove planted range nodes at teardown; single-provider e2e

**Plan:** §4.3 step 6, §12 orphaned-resource target; invariant 3. Raised by the T24 review (finding 2).
**Owns:** `src/cyberrange/runs/`, `tests/runs/`, `tests/e2e/test_template_to_run.py`
**Depends:** T14, T24

The run controller plants `range_node` rows for stimulus targets and nothing removes them;
the template-to-run e2e hides this by using separate providers for the lifecycle and the
stimulus adapters. Remove (or never create) planted target rows when a run's range is torn
down, verify stimulus targets correspond to nodes the lifecycle actually provisioned, and
make the e2e use one shared provider ending with an empty inventory.

Also (T23 review): a manual teardown of a range left INVALID by a failed provision stalls
on `compute.workload.power_off` of a VM that was never created. Teardown steps for
resources that do not exist must complete as already-absent (idempotent, recorded), never
stall — if the fix belongs in `workflow/`, report it rather than changing it.

Acceptance:
1. After teardown, no planted `range_node` rows remain for the reservation.
2. A stimulus target that the lifecycle did not provision is refused before any engine starts.
3. The template-to-run e2e uses a single provider and ends with an empty provider inventory.

---

## T27 — Absent-tolerant power-off; run-controller target hardening

**Plan:** §4.3 step 6, §9 provider-timeout/teardown behaviour; invariant 3. Raised by the T23 and T26 reviews (`docs/reviews/T26.md`, teardown stall and nits 1–4).
**Owns:** `src/cyberrange/adapters/mock/compute.py`, `src/cyberrange/providers/esxi/compute.py`, `tests/adapters/`, `tests/providers/`, `src/cyberrange/runs/controller.py`, `tests/runs/test_planted_targets.py`, `tests/e2e/test_teardown_after_failed_provision.py`, and (rework) `src/cyberrange/adapters/mock/telemetry.py`, `src/cyberrange/adapters/mock/physical.py`, `src/cyberrange/providers/esxi/telemetry.py`
**Depends:** T06, T19, T26

1. A range whose provision failed cannot be torn down: `compute.workload.power_off` on a
   VM that was never created (or is still partial) raises instead of reporting it absent,
   so the teardown workflow stops. Make `power_off` in the mock and ESXi compute adapters
   absent-tolerant and idempotent — a missing workload returns `already_absent`, a partial
   one is powered off or reported as such — matching `delete`. Check
   `telemetry.collection.stop` and `physical.pdu.power_off` for the same gap.
2. Run-controller target hardening (T26 review nits 1–4): require a provisioned target row
   to be running/present; validate the `planted_by` stamp type and treat malformed rows as
   foreign; match targets by name *and* tenant across the whole inventory, not the first
   name match; make planted-row removal run in a `finally` so an earlier cleanup failure
   cannot strand rows.

Acceptance:
1. Provision with an injected clone fault, then teardown, ends SUCCEEDED/ARCHIVED with the reservation released, on the mock provider and the ESXi fake.
2. Both compute adapters still pass the T06 conformance suite, and `power_off` on a missing or partial workload is covered by tests.
3. Each hardening item has a test that fails without the fix.

---

## T28 — Hardening follow-ups from T25–T27 reviews

**Owns:** `src/cyberrange/providers/esxi/compute.py`, `src/cyberrange/providers/esxi/base.py`, `src/cyberrange/adapters/mock/base.py`, `tests/providers/`, `tests/adapters/`, `src/cyberrange/workflow/lifecycle.py`, `tests/workflow/`, `tests/e2e/test_teardown_after_failed_provision.py`, `src/cyberrange/runs/controller.py`, `tests/runs/`
**Depends:** T25, T27

1. ESXi `compute.workload.power_off` lost its kind check: a `resource_id` naming the
   reservation's own folder or resource pool succeeds and stamps `power=off` on it. Reject
   non-workload kinds with `invalid_parameters` (consider centralising the kind check in both
   adapters' `find` helpers); tests on both adapters, including a foreign `resource_id` on ESXi
   telemetry stop/export.
2. `TeardownResult.reservation_released` is `False` when provisioning's rollback already
   released the reservation, but `True` on the replay path. Make it mean "the reservation is
   not held after teardown" (or add an explicit reservation-state field) consistently on every
   path, and restore the `reservation_released is True` assertion in
   `tests/e2e/test_teardown_after_failed_provision.py`.
3. A stopped VM still counts as a provisioned stimulus target (T26 nit 1): require the target
   workload to be present and running, and update the `tests/runs/test_snapshots.py` fixture
   to power the cloned endpoint on.
4. Make `World.request` in `tests/runs/conftest.py` raise instead of silently falling back to
   the default range when no stored revision matches (T25 nit 2), and stop reading the
   resolver's private catalog.
5. Teardown should surface an `already_absent` evidence export (operator-visible note in the
   teardown result or audit) so an empty export is distinguishable from a clean one.

Acceptance: each item has a test that fails without the fix; all suites pass.

---

## T29 — POC API routes and run-controller POC guard

**Plan:** §7, §10.4, §10.5. Raised by the T15 review (`docs/reviews/T15.md`, integration findings).
**Owns:** `src/cyberrange/api/`, `tests/api/`, `docs/openapi.json`, `src/cyberrange/runs/controller.py`, `src/cyberrange/workflow/lifecycle.py`, `tests/runs/`, `tests/workflow/`, `src/cyberrange/policy/`, `tests/policy/`, `src/cyberrange/poc/session.py`, `tests/poc/`
**Depends:** T15, T16

`RunController.request_run/start` and `RangeLifecycleService.provision` are directly callable
for reservations bound to a POC charter, which bypasses the T15 session gates. Add a guard so
those calls refuse (fail closed, stable code) for a charter-bound reservation unless invoked
through `PocSessionService` / `PocProvisioner`; add `/api/v1/poc/...` routes for charters,
sessions, gates, bake-offs, vendor access and closeout that use only the T15 services and
source run records, receipts, scorecards and reservations from the stores, never from request
bodies; map live-fire requesters to named stop authorities. Also (T15 review round 2):
add a T03 action (e.g. `poc.session_attest`) and route `PocSessionService` attestations through
it instead of the explicit role check; map the authenticated charter evaluator to the
`EVALUATOR` role; note `attach_range` takes `actor: Principal`.

Acceptance:
1. Requesting, starting or provisioning a run for a charter-bound reservation outside the POC services is refused.
2. The POC routes drive a charter from creation through closeout in an API test, with RBAC and tenant scoping as in T16.
3. No POC route accepts a run record, receipt, scorecard or reservation from the request body.

---

## T30 — API composition for ESXi (vCenter + VDS) sites

**Plan:** amendment A1, §6. Raised by the T16 review (`docs/reviews/T16.md`).
**Owns:** `src/cyberrange/api/` except `routes/access.py`, `routes/ranges.py` and `routes/poc.py` (T31); `tests/api/` except `test_access.py` and `test_ranges.py`; `docs/openapi.json`; `src/cyberrange/runs/`, `tests/runs/`, `src/cyberrange/stimulus/`, `tests/stimulus/`, `src/cyberrange/adapters/`, `tests/adapters/`
**Depends:** T16, T19, T21, T29

The T16 composition root refuses any site whose provider is not mock
(`unsupported_site_provider`), so the project owner's vCenter cannot be driven through the
API. Make ESXi sites composable:
- Per site, build the adapters with `build_esxi_adapters(client, ...)` and register them in
  the workflow `AdapterRegistry` with `site=`; support several sites (the root currently
  requires exactly one).
- An explicit setting chooses `FakeVSphereClient` (the default) or
  `PyVmomiClient(EsxiSiteConfig, site=...)`. The real client is used only for a site whose
  inventory entry is `provider: esxi` and only when enabled for that site; there is never a
  silent fallback between them, and a misconfigured site refuses to start.
- Credentials only via `VCenterEndpoint.credentials` (a `SecretRef`) resolved inside
  `PyVmomiClient`; no secret values in settings, logs or tests.
- Introduce a provider-inventory protocol so `RunController`, `SimulatedRangeProbe`, the
  snapshot inventory and the stimulus adapters stop depending on `MockProvider` concretely,
  with mock and ESXi implementations.
- (T29 review nit 1) `RunController` and `RangeLifecycleService` accept `poc_guard=None`,
  which allows everything. Make the composition root always wire the guard for every site
  (mock and ESXi), and add a test that `build_services` passes the same guard to both.

Acceptance:
1. An API test provisions, runs and tears down a range on an ESXi site backed by `FakeVSphereClient`, with evidence export.
2. Settings that would select `PyVmomiClient` without an explicit per-site opt-in, or with a non-`secret://` credential, are refused at startup with a stable code.
3. Mixed mock + ESXi inventories compose; existing mock-only behaviour is unchanged.
4. No test contacts a real vCenter.

---

## T31 — Policy, compiler and range-route follow-ups from T16/T29 reviews

**Plan:** §9, §10.2, §10.4. Raised by the T16 and T29 reviews (`docs/reviews/T16.md`, `docs/reviews/T29.md`).
**Owns:** `src/cyberrange/policy/`, `tests/policy/`, `src/cyberrange/compiler/`, `tests/compiler/`, `src/cyberrange/api/routes/access.py`, `src/cyberrange/api/routes/ranges.py`, `src/cyberrange/api/routes/poc.py`, `tests/api/test_access.py`, `tests/api/test_ranges.py`, `tests/api/test_t31_*.py`, `src/cyberrange/poc/vendor.py`, `tests/poc/`, `tests/api/test_esxi_composition.py` (collector stand-in removal, round 2)
**Depends:** T16, T29

1. Policy treats a released (or expired/cancelled) reservation as approved; make it fail
   closed at the source and drop the API route workaround once covered.
2. The compiler never records requested access grants on the reservation/plan, so the API can
   grant VPN access only to the reservation owner. Record requested grantees (trainees,
   plan §10.2) at compile time and let the grant route issue grants to recorded grantees only.
3. Teardown and reset are accepted while a run is active on the range, so a run can close
   `valid` on a range torn down or reverted mid-run (T16 review round 2). Refuse them with 409
   `range_busy` while the reservation has an active job or a non-closed run (or stop the run
   first, explicitly); test with the held-run pattern from `tests/api/test_emergency_stop.py`.
4. (T29 F4) Plain `/ranges/{id}/teardown` on a POC (charter-bound) reservation skips the
   six-step closeout, including vendor revocation (invariant 7). Refuse it with 409
   `poc_closeout_required`, or revoke vendor grants first — pick one and test it.
5. (T29 F1) There is no way to record a vendor's reservation grant, so the vendor flow cannot
   run end to end through the API. Add one (approved, tenant-scoped, audited) and drive the
   vendor request → approve → activate → check → revoke flow in an API test without
   writing to stores directly.
6. (T29 nit 3) A store error inside the POC guard surfaces as a generic 500; raise a typed
   error (`poc_guard_unavailable`) that still fails closed.

Acceptance: each item has a test that fails without the fix; all suites pass.

---

## T32 — POC hardening follow-ups from the T29 review

**Plan:** §7, §10.4. Raised by the T29 review (`docs/reviews/T29.md`).
**Owns:** `src/cyberrange/domain/` (orchestrator-approved change: error class only), `src/cyberrange/runs/controller.py`, `src/cyberrange/workflow/lifecycle.py`, `src/cyberrange/policy/`, `tests/policy/`, `src/cyberrange/api/routes/poc.py`, `src/cyberrange/api/sites.py`, `src/cyberrange/api/services.py`, `src/cyberrange/api/context.py`, `src/cyberrange/api/schemas.py`, `src/cyberrange/api/routes/`, `src/cyberrange/poc/`, `src/cyberrange/compiler/`, `tests/compiler/`, `tests/poc/`, `tests/api/`, `docs/openapi.json`, `tests/api/test_esxi_composition.py`, `tests/runs/`, `tests/workflow/`
**Depends:** T29, T30, T31

1. (F2) Define one `PocSessionRequiredError` in `cyberrange.domain` and use it from both the
   run controller and the lifecycle (today two classes share the code).
2. (F3) Add a T03 action `poc.charter_view` and use it for charter reads instead of the
   composite rule.
3. (nits 2, 4, 5) Keyed-replay tests for POC run start, release, provision and bake-off
   create; a test pinning the compile-time charter binding; an API-level
   `stop_authority_mismatch` test. Document per-candidate `starts_at` in the route.
4. (T29 nit 1, strict half) Make `poc_guard` a required constructor argument of
   `RunController` and `RangeLifecycleService` (no allow-all default).
5. (T30 nits 5–7) Remove the unreachable `unsupported_site_provider` branch in
   `api/sites.py`; give startup `connect()` a timeout and disconnect already-connected
   clients when composition fails part-way; add a mixed-inventory run on the mock site.
6. (T31 review) Raise the typed `poc_guard_unavailable` inside `PocReservationGuard.refuses`
   itself so the run routes, controller and lifecycle are covered; let `Gate` carry the
   reservation state (drop `require_for_record`); add `access_grants` to
   `ReservationCreateRequest` so API-created reservations record grantees; give the charter
   an explicit vendor-operator list instead of reading `agreed_by`; count collector VM
   capacity in the reservation's compute demand; route `RUN_START` in `api/routes/runs.py`
   through the reservation-state policy check.

Acceptance: each item has a test that fails without the change; all suites pass.

---

## T33 — Emergency disconnect/quarantine API; remaining §10 scenario clauses

**Plan:** §10, §11. Raised by the T18 review (`docs/reviews/T18.md`).
**Owns:** `src/cyberrange/api/routes/access.py`, `src/cyberrange/api/routes/reservations.py`, `src/cyberrange/api/schemas.py`, `src/cyberrange/access/`, `tests/access/`, `tests/api/test_t33_*.py`, `tests/api/test_t32_access_grants.py`, `docs/openapi.json`, `tests/e2e/`, `docs/runbooks/emergency-response.md`, `docs/acceptance.md`
**Depends:** T18, T32

1. Expose `AccessService` emergency disconnect and quarantine as audited, RBAC-gated API
   routes (served deployment, not CLI-local state); update the emergency runbook to use them
   and drop the manual workaround.
2. Assert the plan §10 clauses the T18 e2e tests do not yet cover: 10.1 image/config versions
   in evidence; 10.2 source-address validation and bandwidth limits; 10.3 monitor-triggered
   stop + invalidate on path, telemetry, target-health or time-sync failure, and range-owned
   endpoints for Atomic Red Team / Caldera; 10.4 stop on boundary crossing, target-health
   breach or evidence-collection failure; 10.5 overlapping address space. Fix the
   `docs/acceptance.md` row that cites a test for bypass behaviour it does not exercise.

3. (T32 review nits 2–3) A committed test that `access_grants` on reservation create counts
   against the access-grant quota; restrict grantee targets to nodes an access scope can
   grant (not collectors/sensors).

Acceptance: each item has a test that fails without the change; `docs/acceptance.md` stays
truthful (checked by its test); all suites pass.

---

## T34 — Before real infrastructure: quarantine lift, config-drift stop, evidence-store failure

**Plan:** §10.2, §10.4, §11. Raised by the T33 review (`docs/reviews/T33.md`) as needed before
real-infrastructure use.
**Owns:** `src/cyberrange/policy/`, `tests/policy/`, `src/cyberrange/access/`, `tests/access/`, `src/cyberrange/api/routes/access.py`, `src/cyberrange/runs/`, `tests/runs/`, `tests/api/test_t34_*.py`, `tests/api/routes_table.py`, `tests/e2e/`, `docs/openapi.json`, `docs/runbooks/emergency-response.md`, `docs/acceptance.md`
**Depends:** T33

1. Quarantine lift over the API, guarded by a new T03 action `access.quarantine.lift` held by
   tenant admin and security approver only — never the member trainer whose lab is
   quarantined; requires a reason; audited; idempotent.
2. Product configuration drift detected during a run stops the run immediately and marks it
   invalid (plan §10.4), keeping evidence.
3. An evidence (artifact) store failure mid-run stops the run, leaves validity `invalid`, and
   never loses already-collected evidence; exercise it in an e2e test.
4. (T33 nits) Require `tenant=` on `AccessService.emergency_disconnect`; optional
   `build_services` probe override so e2e tests stop reaching into `controller._probe`.

Acceptance: each item has a test that fails without the change; `docs/acceptance.md` moves
the items out of "Not yet demonstrated"; all suites pass.

---

## T35 — Real evidence-store hardening and small cleanups

**Plan:** §8, §10.4. Raised by the T34 review (`docs/reviews/T34.md`); schedule with the first
real artifact-store backend.
**Owns:** `src/cyberrange/evidence/`, `tests/evidence/`, `src/cyberrange/runs/controller.py`, `tests/runs/`, `src/cyberrange/api/services.py`, `tests/api/test_t35_*.py`, `tests/e2e/`, `frontend/src/`
**Depends:** T34

1. An `ArtifactStore.ping()` (or write-probe) so a store that reads back but silently fails
   writes is caught mid-run, not only at the next write.
2. Recovery: re-ingest a verified exported package's refused artifacts into the store, audited,
   without changing the package hash; mark refused entries in the package manifest.
3. Test or remove the read-back rotation in `_check_store`.
4. `build_services(probe=..., artifacts=...)` overrides so e2e tests stop reaching into
   `controller._probe` / `controller._artifacts`.
5. Add `MonitorKind.EVIDENCE_STORE` to the designer's frontend types.

Acceptance: each item has a test that fails without the change; all suites pass.

---

## T36 — Evidence recovery route, bounded read-back, verifier docs

**Plan:** §8, §9. Raised by the T35 review (`docs/reviews/T35.md`).
**Owns:** `src/cyberrange/api/routes/runs.py`, `src/cyberrange/api/schemas.py`, `src/cyberrange/policy/`, `tests/policy/`, `tests/api/test_t36_*.py`, `tests/api/routes_table.py`, `docs/openapi.json`, `src/cyberrange/cli.py`, `tests/cli/`, `src/cyberrange/runs/controller.py`, `tests/runs/`, `tests/web/test_designer_contract.py`, `docs/evidence-format.md`, `docs/runbooks/`, `tests/e2e/test_runbooks.py`
**Depends:** T35

1. `POST /runs/{id}/evidence/recover` over `RunController.recover_evidence`, gated by a new
   T03 action (operator / tenant admin / security approver; never trainee or vendor),
   tenant-scoped (identical 404s), idempotent, audited; optional CLI command against the
   served API only if it fits the existing CLI pattern. Document it in the closeout runbook.
2. Bound the per-sample read-back (e.g. verify newly stored artifacts plus a bounded rotating
   sample of older ones) so cost does not grow with run length; keep a test that every stored
   artifact is eventually checked.
3. `docs/evidence-format.md`: the package manifest and digest rule (including
   `refused_by_store` excluded while empty) for external verifiers.
4. Fold the T35 monitor-vocabulary drift guard into `tests/web/test_designer_contract.py`
   and remove the duplicate.

Acceptance: each item has a test that fails without the change; all suites pass.

---

## T37 — API status-code polish from the T36 review

**Plan:** §9. Raised by the T36 review (`docs/reviews/T36.md`). Low priority; nothing here is a
safety gap (all paths fail closed and are audited).
**Owns:** `src/cyberrange/api/errors.py`, `src/cyberrange/api/routes/runs.py`, `tests/api/test_t37_*.py`, `docs/openapi.json`
**Depends:** T36

1. `recovery_unbound` answers 409 (state precondition), not 422.
2. Evidence recovery while the artifact store is unavailable answers 503 with a stable code
   (and `Retry-After`), not 500; still audited, still writes nothing.

Acceptance: each item has a test that fails without the change; all suites pass.

---

# Revision 2 — target requirements of 3 December 2026

Active integration branch: **`agy/cyber-range-mvp`** (branched from `claude/cyber-range-mvp`
at `d06cac5` on 5 December 2026).

Source: the owner's handover of 3 December 2026 ("autoinfra orchestrator handover, backlog
revision 2"), re-baselined on the merged MVP (T01–T36 on `claude/cyber-range-mvp`) and
extended by **amendment A3** (5 December 2026, full-platform web application UI/UX). The
handover was written from a copy dated 23 November, before any task had merged, so its task
numbers T23–T43 collide with merged tasks. Its new tasks are carried here as **T38–T67**
(including **T67** from amendment A3 so the merged evaluation & POC backend capabilities also
have complete web UI/UX);
each spec names the handover task or amendment it comes from ("H-T26" = handover T26). Where the merged
code already meets part of a handover spec, only the remainder is specified. The handover's
acceptance criteria are kept in substance; the vocabulary below is binding.

## Target requirements

| ID | Requirement | Done when |
|---|---|---|
| TR-1 | Provision and deprovision infrastructure from scenarios | A user launches an approved scenario and gets running infrastructure, and teardown removes everything that launch created and nothing else. |
| TR-2 | Create scenarios by drag and drop, in the manner of the n8n editor | A user builds a scenario on a canvas by dragging nodes from a panel, connecting them through handles and setting parameters in a node details panel. |
| TR-3 | Manage scenarios | A user can list, search, tag, open, duplicate, version, approve, archive, delete, export and import scenarios. |
| TR-4 | Manage scenario instances and their lifecycle | A user can see every instance with its state, and can launch, suspend, resume, extend, reset and tear it down. |
| TR-5 | Define nodes (switch, router, firewall, WAF, proxy, VM, Docker, workstation and more) as infrastructure as code | A new kind of node is added by registering an IaC-backed definition, with no change to platform code. |
| TR-6 | Knowledge center: store and share scenarios; store demo videos and demo scripts | A user publishes a scenario with its demo script and video, chooses who can see and use it, and a colleague finds it and launches it. |
| TR-7 | Manage users | An administrator can invite, edit, disable and review users. |
| TR-8 | Manage connections | An administrator can create, test, rotate, disable and delete connections to external systems, and no credential is ever shown again after entry. |
| TR-9 | Manage roles | An administrator can see what each role may do, create roles from a permission catalog and assign them to users. |
| TR-10 | Manage integration health | The platform checks each integration on a schedule, shows its status and history, and refuses to launch onto one that is down. |
| TR-11 | Dashboard | One page shows scenarios, running instances, VPN connections and active users live, scoped to what the viewer may see. |

## Decisions (revision 2)

| # | Decision | Answer (owner, 3 Dec 2026) |
|---|---|---|
| D5 | How T01 proceeds | Moot: T01 merged; the handover's two real kernel findings (YAML alias expansion, no input limits) become T38. R3-1, R3-3 and R3-5(b) were re-measured and do not reproduce on the merged kernel. |
| D6 | Order of work | Re-baseline: target requirements first. The evaluation track (T07, T11, T12, T14, T15) and site-to-site access are already merged; their backend packages are frozen (maintenance only) and not extended by revision 2, while amendment A3 adds `T67` to surface their merged REST endpoints in the unified web UI. |
| D7 | Nodes as IaC | (a) IaC lives in versioned, approved node-definition packages; a scenario references a definition by ID, version and digest. (b) OpenTofu 1.8 (MPL-2.0, vSphere provider) creates and destroys VMs and networks; ansible-core 2.17 (GPL-3.0, executed as an external binary, never imported) configures guests; Docker Compose v2 (Apache-2.0) runs container nodes. (c) The IaC engine creates and destroys; the vCenter provider keeps discovery, tagging, read-back and operations on running machines. (d) The IaC runner's live engine is a second real-infrastructure exception, on the conditions of the vCenter one. |
| D8 | Front end | Keep amendment A2's stack (Vue 3, Vue Flow, Vue Router, TypeScript, Vite, Playwright) and expand via amendment A3 across the whole web application: one unified SPA served by the API at `/` (preserving `/designer` route compatibility), nothing from a CDN; front-end lint, type check, unit tests and build are gates. |
| D9 | Where users come from | Default: built-in local accounts behind a pluggable identity interface (T40). SSO (T65) waits for the owner's issuer and one approved token-verification dependency. |
| D10 | Roles | Default: built-in roles fixed; custom roles composed from a fixed permission catalog; platform-level roles added to the built-ins. |
| D11 | Connection credentials | Default: operator-managed secret store (environment variables or mounted files; the existing `CR_SECRET_<REF>_*` convention); connections hold only `secret://` references. Typing a secret into the UI needs an encrypted store and a dependency; not in scope until decided. |
| D12 | Demo videos | Default: both an external link (never fetched by the server) and upload to platform storage, with a configurable size limit (default 500 MB). |
| D13 | "Manage connections" | Default: both — external-system connections (T46) and VPN sessions (T56, T63). |
| D14 | Instance operations and approval | Default: suspend, resume, extend, reset, redeploy one failed node. Launches of the lowest safety class within quota are approved by policy and recorded; higher classes keep the plan §11 approvers. |
| D15 | Sharing | Default: audiences private / named users or groups / tenant / platform; rights view / use / edit; "use" makes an independent copy with its origin recorded. |
| D16 | Live VPN gateway | Yes: WireGuard, reached through a connection, opt-in like the vCenter exception (T56). |

## Glossary

| Word | Meaning | Name in code |
|---|---|---|
| Scenario | A named, versioned design drawn on the canvas: nodes, links, settings, title, tags, notes | `Topology` revisions (T04); wrapper `Scenario` is new (T47) |
| Scenario instance | One provisioned copy of an approved scenario revision for an owner and a time window | `Reservation` + range in `RangeState` (T05, T13); instance service is new (T53) |
| Node | One element on the canvas | `Node` |
| Node definition | The versioned, approved package that says what a kind of node is, which parameters it takes and which IaC creates it | New (T39, T43, T52) |
| Connection | A saved, named connection to an external system (vCenter, container host, VPN gateway, Git source, secrets backend) | New (T46) |
| VPN connection | A user's live VPN session into an instance | Access grant and session (T08, T56) |
| Integration | A connection plus the adapter that uses it, with a health status | Adapter + capability manifest (T06); health is new (T50) |
| Knowledge center | The library of published scenarios with demo scripts, videos and attachments, and their sharing rules | New (T55) |
| Run, test case, evidence, scorecard | The evaluation track | T07, T11, T12, T14, T15 (frozen) |

In `docs/plan/implementation-plan.md` "scenario" means one of the five §10 use-case flows;
cite those as "plan use cases".

## Revision 2 conventions

- `<web>` is `frontend/src/`. Browser tests live in `frontend/e2e/<area>/`; front-end unit
  tests beside the code they test. Python tests that check the served bundle stay in
  `tests/web/`.
- Feature tasks that add API routes own `src/cyberrange/api/routers/<package>.py` and
  `tests/api/<package>/` (router discovery arrives with T45; before it, routes go in
  `src/cyberrange/api/routes/`). The orchestrator regenerates `docs/openapi.json` at merge.
- Screen tasks own `<web>/features/<area>/` and register routes and menu entries through the
  shell (T49) without editing a shared file.
- `src/cyberrange/domain/` changes only through T38, T39 or a later kernel task dispatched
  when no other task is in flight.
- Every task: a `Protocol` per store with in-memory and sqlite implementations tested by one
  parametrised suite where durability matters; injected `Clock` and ID factory;
  `CyberRangeError` subclasses with stable codes; an audit event for every state change.

## Milestones

| Milestone | Tasks | Demonstration for the owner |
|---|---|---|
| M0 Verifiable foundation | CI, T38, T39 | Green CI on the integration branch with the revised kernel. |
| M1 Platform core | T40 T41 T42 T43 T44 T45 T46 T47 T48 | Through the API: sign in, register and approve a node definition, create and approve a scenario, create a role and a connection. Every call audited. |
| M2 Walking skeleton | T49 T50 T51 T53 T54 T58 T60 T61 | In the browser, from a container: sign in, drag nodes, connect, save, launch, watch node states, suspend and resume, tear down. Simulated provider. |
| M3 Real infrastructure | T52 T56 T57 | The same scenario provisions on the owner's vCenter from IaC-defined nodes and is torn down leaving nothing behind; a user reaches it through the WireGuard gateway; a launch onto a down integration is refused with the reason. |
| M4 Knowledge, administration, dashboard, operations UI | T55 T59 T62 T63 T64 T67 | Publish a scenario with script and video, share it, launch it as another user; manage users, roles and connections on screen; the dashboard shows scenarios, running instances, VPN connections and active users; evaluation runs, test cases, evidence scorecards and POC charters/bake-offs are operable in the browser. |
| M5 Release readiness | T66, T65 (if D9) | `docs/acceptance.md` shows a passing end-to-end test for each of TR-1 to TR-11; runbooks exist. |

The designer (T54) is shown to the owner as soon as it merges, before T61.

## Revision 2 status

| ID | Task | From | Milestone | Depends | Targets | Status |
|---|---|---|---|---|---|---|
| T38 | Kernel input limits: YAML aliases, document size, value length | H-T01 adj. | M0 | — | all | merged |
| T39 | Domain revision for the target requirements | H-T23 | M0 | T38 | TR-4 TR-5 TR-9 | merged |
| T40 | Identity, users and sessions | H-T28 | M1 | T39 (started in parallel) | TR-7 | merged |
| T41 | Policy: permission catalog, platform roles, custom roles, policy-approved launch | H-T03 adj. | M1 | T39 | TR-9 TR-4 | merged |
| T42 | Lifecycle operations: extend, suspend, resume, reset, redeploy | H-T05 adj., H-T13 adj. | M1 | T39 | TR-4 | merged |
| T43 | Node definition registry and starter definitions | H-T09 | M1 | T39 T41 | TR-5 | merged |
| T44 | Topology and compiler on node definitions | H-T04 adj., H-T10 adj. | M1 | T43 | TR-1 TR-2 TR-5 | merged |
| T45 | API foundation: sessions, CSRF, router discovery, list conventions | H-T16 adj. (+T37) | M1 | T40 T41 | all | merged |
| T46 | Connections, secret references, adapter connection and health probe | H-T30, H-T06 adj. | M1 | T45 | TR-8 TR-10 | merged |
| T47 | Scenario service | H-T26 | M1 | T44 T45 | TR-3 | merged |
| T48 | Role and permission management | H-T29 | M1 | T41 T45 | TR-9 | merged |
| T49 | Web application shell and sign-in | H-T34 | M2 | T45 | TR-2 | merged |
| T50 | Integration health | H-T31 | M2 | T46 | TR-10 | merged |
| T51 | Scenario templates and starter scenarios on definitions | H-T24 | M2 | T43 T47 | TR-3 | merged |
| T52 | IaC runner: simulated engine and opt-in live engines | H-T25 | M3 | T44 T46 | TR-1 TR-5 | merged |
| T53 | Instance service | H-T27 | M2 | T42 T47 T50 | TR-1 TR-4 | merged |
| T54 | Designer: authoring inside the shell on node definitions | H-T17 adj. | M2 | T43 T47 T49 | TR-2 | merged |
| T55 | Knowledge center service | H-T32 | M4 | T47 T48 | TR-6 | merged |
| T56 | VPN sessions and live WireGuard gateway adapter | H-T43, H-T08 adj. | M3 | T46 | TR-4 TR-11 | merged |
| T57 | vCenter under IaC: operations adapter, network verification, provisioning path | H-T19–T22 adj. | M3 | T52 T53 | TR-1 | in_progress |
| T58 | Packaging, deployment and operations | H-T40 | M2 | T45 T49 | — | pending |
| T59 | Dashboard read models and API | H-T33 | M4 | T40 T50 T53 T56 | TR-11 | merged |
| T60 | Scenario and instance screens | H-T35 | M2 | T49 T53 | TR-3 TR-4 | merged |
| T61 | Designer: launch from the canvas and executions | H-T41 | M2 | T53 T54 | TR-1 TR-2 TR-4 | merged |
| T62 | Knowledge center screens | H-T36 | M4 | T49 T55 | TR-6 | merged |
| T63 | Administration screens | H-T37 | M4 | T43 T46 T48 T49 T50 T56 | TR-5 TR-7 TR-8 TR-9 TR-10 | merged |
| T64 | Dashboard screen | H-T38 | M4 | T49 T59 | TR-11 | merged |
| T65 | Single sign-on provider (waits for D9 issuer + dependency) | H-T39 | M5 | T45 | TR-7 | pending (gated) |
| T66 | Target acceptance: CLI, end-to-end per target, runbooks, acceptance matrix | H-T18 adj. | M5 | T51 T55 T57 T59 T60 T61 T62 T63 T64 T67 | all | pending |
| T67 | Evaluation & POC operations screens | A3 | M4 | T49 | eval / POC (§6–§7, §9, §10.3–§10.5) | merged |

T37 (API status-code polish) is folded into T45 as its criterion 9.

## Traceability

| Target | Services and API | Screens | Proved by | Still needs real infrastructure |
|---|---|---|---|---|
| TR-1 | T06, T10, T13, T44, T52, T53; T57 | T60, T61 | T53 c1; T52 c1–4; T66 rows (a)(b) | One run on the owner's vCenter with the live engine (T57, opt-in) |
| TR-2 | T43, T47 | T49, T54, T61 | T54 c1–10; T66 c6 | Nothing |
| TR-3 | T04, T47, T51 | T60 (incl. templates gallery) | T47 c1–7; T60 c1, c7 | Nothing |
| TR-4 | T05, T13, T39, T42, T53 | T60, T61 | T39 c3; T42; T53 c3, c4, c7; T61 c3 | Suspend, resume, reset on real machines (T57, opt-in) |
| TR-5 | T39, T43, T52 | T54 (panel), T63 (definitions) | T43 c1–2; T52 c4; T66 row (b) | A definition executed by the live engine (T52, opt-in) |
| TR-6 | T55 | T62 | T55 c1–8; T62 c1; T66 row (c) | Nothing |
| TR-7 | T40, T65 | T49, T63 | T40 c1–8; T63 c1 | Company SSO (T65, opt-in) |
| TR-8 | T46 | T63 | T46 c1–8; T63 c3 | A test connection to the owner's vCenter |
| TR-9 | T41, T48 | T63 | T48 c1–7; T63 c2 | Nothing |
| TR-10 | T46, T50 | T63 | T50 c1–7; T66 row (d) | Probes against the owner's vCenter and gateway |
| TR-11 | T56, T59 | T64 | T59 c1–7; T64 c1–4; T66 row (e) | Live VPN sessions from the gateway (T56, opt-in) |

In addition to TR-1 to TR-11, **T67** (amendment A3) provides full web UI/UX over the merged
MVP evaluation and POC track (`T07`, `T11`, `T12`, `T14`, `T15`, `T29`, `T33`–`T36`) so every
backend capability is operable from the unified SPA.

---

## T38 — Kernel input limits: YAML aliases, document size, value length

**From:** H-T01 adjustment, criteria 9–10 (the handover's §4.2 findings that reproduce on the merged kernel).
**Owns:** `src/cyberrange/domain/`, `tests/domain/`, `docs/domain.md`, `src/cyberrange/api/sites.py` and `src/cyberrange/audit/export.py` (switch to the kernel loaders), `tests/api/test_t38_*.py`, `tests/audit/test_t38_*.py`
**Depends:** —

Measured on the merged kernel: `domain.common.serialization.load_yaml` accepts anchors and
aliases; hashing and the secret screen over the expanded result cost ~7× per nesting level
(0.11 s at 5 levels, 0.73 s at 6). A 50 MB document is accepted (12 s to parse). Free-form
string values have no maximum length. Scenario import and the knowledge center take YAML
from users, so this is on the main path.

Acceptance:
1. Every YAML loader in the platform rejects anchors and aliases with a structured error, before any construction is walked. A document with ten nested alias levels (fixture from the handover: `a0: &a0 [1,...]`, `a{i}: &a{i} [*a{i-1},...]`) is rejected in under one second.
2. The YAML and JSON loaders reject a document larger than a configured byte limit before parsing it, with a structured error naming the limit.
3. Free-form string values in node config, topology variables, run parameters and audit details have a maximum length; a longer value is rejected with a structured error that does not echo the value.
4. A grep-style test fails if any module under `src/` calls `yaml.load`/`yaml.safe_load` or `json.loads` on external input other than through the kernel loaders (allow-list documented in the test).
5. Every existing suite still passes; shipped YAML data files contain no anchors.

---

## T39 — Domain revision for the target requirements

**From:** H-T23. **Plan:** §4.2, §4.3, §8.1. Decisions D7(a), D10, D14.
**Owns:** `src/cyberrange/domain/`, `tests/domain/`, `docs/domain.md`; mechanical call-site updates elsewhere required by renamed types (list them in the review request).
**Depends:** T38

Scope (models only):
- Node definitions: frozen `NodeDefinition` (identity, version, display name, category, coarse kind, ports, parameter schema in a documented JSON Schema subset, default resources, health checks, engine descriptor — engine name, entry point, declared inputs and outputs — approval status). `NodeDefinitionPin` (ID, version, digest). `Node` gains an optional `definition` pin. `DefinitionLookup` protocol resolving a pin and reporting unknown / unapproved / deprecated.
- Open node vocabulary: `NodeType` stays a coarse kind for validation rules; the user-visible label comes from the definition. Firewall, WAF, proxy and workstation either become kinds or map to existing kinds — decide with the reviewer, record the mapping in `docs/domain.md`.
- Structured node settings: `Node.config` accepts nested objects and lists within depth and size limits; the secret and command screens apply at every depth.
- Lifecycle (D14): `RangeState` gains `SUSPENDED` and `RESETTING`. New transitions: Active ⇄ Suspended; Active → Resetting → ReadinessVerification; Expiring → Active (extension before teardown begins); Validating → Draft and WaitingForApproval → Draft. Stopped stays the emergency stop with no way back to Active.
- Reservation extension: a method returning a new frozen `Reservation` with a later end and the same ID and correlation ID.
- Roles as data (D10): a `RoleRef` identifier replaces the closed `Role` type on `AccessGrant`, `ApprovalRecord` and `Principal`; built-in role identifiers stay exported constants, with platform roles added (`platform_admin`, `scenario_author`, `knowledge_curator`, `viewer`). A `Permission` identifier type with the dotted shape of audit action names.
- Shared vocabulary: ID prefixes for scenario, instance, node definition, connection, library entry, asset, user, session, role; `Visibility` (private, shared, tenant, platform); `HealthStatus` (healthy, degraded, down, unknown).

Acceptance:
1. A topology whose nodes pin definitions round-trips YAML → model → YAML → model with an equal hash. A pin with a malformed digest is rejected.
2. Nested node settings within the limits are accepted and deeply immutable. A secret-like or command-like key at any depth is rejected. Depth or size beyond the limit is rejected with a structured error.
3. The lifecycle test stays exhaustive over the state product and covers the new states and transitions listed above; Stopped has no path to Active; every pair outside the table raises `InvalidTransitionError`.
4. Role references accept built-in and custom identifiers of the documented shape and reject malformed ones. `AccessGrant` and `ApprovalRecord` round-trip with a custom role. Existing policy behaviour is unchanged for built-in roles (all existing suites pass).
5. Extending a reservation returns a new immutable reservation with the same ID and correlation ID and a later end; an end that is not later is rejected.
6. `cyberrange.domain` re-exports the new names, `docs/domain.md` lists them, the public-API test passes.
7. Every existing suite passes.

---

## T40 — Identity, users and sessions

**From:** H-T28. **Plan:** §8.1, §11. Decision D9.
**Owns:** `src/cyberrange/identity/`, `tests/identity/`
**Depends:** T39

Scope: `User` (ID, login name, display name, e-mail, tenant memberships, status invited / active / disabled, created / last sign-in / last activity). `UserStore` (in-memory, sqlite). Local identity provider: scrypt (stdlib) with a per-user salt, a password policy, `Clock`-driven lockout after repeated failures, single-use expiring invitation and reset tokens stored hashed. Sessions: opaque random token (from an injected token source) stored hashed, idle and absolute expiry, revocable singly or per user. `IdentityProvider` protocol so SSO can be added (T65). Administration operations: invite, update, disable, enable, reset credentials, list with search and filters. Activity tracking for "active users", written at most once per interval. Bootstrap of one platform administrator at first start from a `secret://` reference. Error messages and timing do not reveal whether a login exists. (Routes: T45.)

Acceptance:
1. Passwords and tokens are never stored or logged in clear: the test inspects the sqlite file, audit events and log output for planted values.
2. Sign-in fails with the same response for an unknown user and a wrong password. The account locks after the configured failures and unlocks when the lock expires on the `FixedClock`.
3. Sessions expire by idle and absolute time and can be revoked singly and per user; a disabled user's sessions stop working at once.
4. Invitation and reset tokens work once, expire, and are invalidated by a newer token.
5. Creating, updating, disabling, enabling, listing and searching users is tenant-scoped and audited. Disabling the last active platform administrator is refused.
6. The active-users query returns users seen within an interval; the last-seen write is throttled.
7. Bootstrap creates the first administrator once; a second start neither creates another nor resets the first.
8. Both stores pass the same suite; data survives closing and reopening the sqlite file.

---

## T41 — Policy: permission catalog, platform roles, custom roles, policy-approved launch

**From:** H-T03 adjustment. **Plan:** §8.1, §11. Decisions D10, D14.
**Owns:** `src/cyberrange/policy/`, `tests/policy/`
**Depends:** T39

Acceptance:
1. Every state-changing action in the default bundle maps to exactly one permission identifier in a permission catalog (grouped by area, with a description); the bundle fails to load if a rule names a permission the catalog lacks.
2. The built-in roles include the platform roles (platform administrator, scenario author, knowledge curator, viewer) beside the range roles. A custom role composed of catalog permissions is evaluated exactly like a built-in role with the same permissions (supplied through a `RoleResolver` protocol, so T48 can store them).
3. A launch of a scenario in the lowest safety class within quota is approved by rule and the decision records the rule ID. Any higher class still requires the plan §11 approver roles, and no custom role satisfies them; prohibited stays rejected with no override.
4. Every existing policy and API suite passes unchanged.

---

## T42 — Lifecycle operations: extend, suspend, resume, reset, redeploy

**From:** H-T05 adjustment (criterion 8), H-T13 adjustment (criteria 8–9). Decision D14.
**Owns:** `src/cyberrange/inventory/`, `tests/inventory/`, `src/cyberrange/workflow/`, `tests/workflow/`, `src/cyberrange/adapters/` (only the operation contract and mock provider for suspend/resume/snapshot/revert), `tests/adapters/`, `tests/api/test_ranges.py` (reset now walks Resetting)
**Depends:** T39

Acceptance:
1. Extending a reservation re-checks capacity and exclusive locks over the added time. When taken, it fails with a conflict naming the holder and leaves the original reservation unchanged. A suspended instance keeps its reservation and addresses.
2. Suspend, resume, extend, reset and redeploy-one-node each run as a durable workflow with idempotency keys and the provision workflow's failure handling. After resume the instance has the same addresses. Reset returns it to its checkpoint. Redeploy touches only the resources of the named node (receipts prove it).
3. Each operation moves the range through the T39 lifecycle states and emits one state event per step; every operation is audited with the reservation correlation ID.
4. An extension made while Expiring and before teardown starts returns the range to Active and cancels the pending expiry.
5. Both workflow stores pass the suite; a crash mid-operation resumes correctly.

---

## T43 — Node definition registry and starter definitions

**From:** H-T09 (respecified). **Plan:** §4.1, §4.4, §13. Decision D7(a).
**Owns:** `src/cyberrange/catalog/`, `tests/catalog/`, `src/cyberrange/api/routes/definitions.py`, `tests/api/definitions/`; also (orchestrator, review round 0) the router registration in `src/cyberrange/api/app.py`, rows for the new routes in `tests/api/routes_table.py`, `docs/openapi.json`, and the two definition permissions in `src/cyberrange/policy/catalog.py` (+ `tests/policy/`): `definition.manage` (platform_admin, scenario_author, template_owner) and `definition.approve` (restricted; platform_admin and security_approver)
**Depends:** T39 T41

Scope: the curated component catalog becomes a registry users can extend. Definition package: a manifest (`NodeDefinition` of T39), an `iac/` folder for the declared engine, optional icon and readme; limits on total size, file size and file types; no symlinks; no path traversal. `DefinitionStore` (in-memory; sqlite with a filesystem blob store). Versions immutable; states draft, in review, approved, deprecated; approval by a different identity holding the permission (T41); digest covers manifest and every file. The registry implements `DefinitionLookup` and the existing `ApprovalLookup`. Screening at submit: manifest schema; parameter schema uses only the supported JSON Schema subset; the kernel secret screen over every text file; a pluggable `PackageRule` protocol for engine rules (T52). Starter definitions for switch, router, firewall, WAF, proxy, VM, Docker container and workstation, each with ports, parameter schema, icon, category, health checks and a simulated-engine implementation. Existing components remain usable (map them to definitions or keep both, decided with the reviewer; existing templates and e2e suites must still pass). Palette data (category, icon, keywords, parameter schema) and import/export of a package. Routes: register, list/palette, get, submit, approve, deprecate, export, import.

Acceptance:
1. Each of the eight starter definitions loads and validates; a topology using all eight passes T04 validation with zero errors.
2. A new kind of node is added by registering a package only: a test registers a ninth definition at run time and uses it in a topology; no platform code changes.
3. Versions are immutable; a changed package under an existing version is rejected; export then import reproduces the digest.
4. An author cannot approve their own definition. Unapproved or deprecated definitions are reported through the lookup, never substituted. Every state change is audited.
5. Screening rejects, with a precise diagnostic that never echoes a secret: an embedded credential, a file type outside the allow-list, an oversize package, a path-traversal entry, a symlink.
6. A parameter schema with an unsupported keyword is rejected at submit; a malformed manifest fails with a precise error.
7. The palette endpoint returns approved definitions by category with search, tenant-scoped, and never returns `iac/` content to a user without the manage-definitions permission.

---

## T44 — Topology and compiler on node definitions

**From:** H-T04 adjustment (criteria 7–8), H-T10 adjustment (criteria 7–8).
**Owns:** `src/cyberrange/topology/`, `tests/topology/`, `src/cyberrange/compiler/`, `tests/compiler/`; widened by the orchestrator: `tests/catalog/test_definition_registry.py` (give pinned nodes valid config), `tests/api/test_reservations.py` (default expiry policy, criterion 6), and the definition wiring in `src/cyberrange/api/services.py` (after T45 merges into this branch), with the matching registry use in `api/routes/topologies.py`, `api/routes/definitions.py` and `tests/api/definitions/conftest.py`
**Depends:** T43

Acceptance:
1. A node that pins a definition is validated through `DefinitionLookup`. An unknown, unapproved or deprecated definition, a digest mismatch, a parameter value outside the schema, and a port the definition does not declare each produce their own diagnostic code.
2. Every diagnostic names the node and the field or port where it applies, so the designer can mark it on the canvas and in the node details panel.
3. Each node step of the execution plan names the pinned definition (ID, version, digest) and the engine that realises it; its inputs are the validated parameters plus compiler context (names, attachments, addresses, connection reference). A plan compiled earlier is unaffected by a later definition version.
4. Each definition's declared outputs (management address, console reference, credential references) are part of the plan's expected results. The teardown plan removes every node through the engine that created it.
5. Topologies without definition pins behave exactly as before (all existing suites pass).
6. (From T42) Compiled reservations carry the expiry policy (extension allowance, grace) from the request or site defaults, so instance extension is not refused with `extension_limit` by default; a test proves an extension within the allowance succeeds end to end.

---

## T45 — API foundation: sessions, CSRF, router discovery, list conventions

**From:** H-T16 adjustment; absorbs T37.
**Owns:** `src/cyberrange/api/` (existing files; new `api/routers/` package), `tests/api/core/`, `tests/api/identity/`, `docs/openapi.json`, `scripts/` for the OpenAPI export if needed
**Depends:** T40 T41

Scope: sessions from T40 as the identity dependency (cookie for browsers, bearer for the CLI); the header-based test identity becomes a test fixture only. Authorisation through T41 on every route. Problem responses with stable codes. Router discovery for modules under `api/routers/`. Shared pagination, filtering and sorting conventions. Request size limits. Same-origin, HttpOnly/Secure/SameSite session cookie and a CSRF token for browser sessions. Identity routes: sign-in, sign-out, current user, user administration (invite, update, disable, enable, reset, list, sessions, revoke). OpenAPI export script.

Acceptance:
1. Unauthenticated → 401; without permission → 403; another tenant's resource → identical 404/403 that does not reveal existence.
2. Domain errors return the documented problem shape with the stable code; an invalid topology returns its diagnostics.
3. Repeating a mutating request with the same `Idempotency-Key` returns the same resource.
4. A router module placed in `api/routers/` is served without editing any other file. A test walks every registered route and fails for a route with no authorisation dependency.
5. Every list route follows the shared pagination, filtering and sorting conventions; one contract test runs against all of them.
6. A browser-session state change without a valid CSRF token is rejected; the session cookie is HttpOnly, Secure and SameSite.
7. The header-based test identity cannot be switched on by configuration outside the test suite. The designer and CLI keep working through sessions (existing web and e2e suites updated accordingly within this task's Owns, or flagged to the orchestrator).
8. `docs/openapi.json` matches the application; the test fails when it is stale.
9. (T37) `recovery_unbound` answers 409; evidence recovery while the artifact store is unavailable answers 503 with a stable code and `Retry-After`, still audited, still writing nothing.

---

## T46 — Connections, secret references, adapter connection and health probe

**From:** H-T30, H-T06 adjustment. Decisions D11, D13.
**Owns:** `src/cyberrange/connections/`, `tests/connections/`, `src/cyberrange/api/routers/connections.py`, `tests/api/connections/`, `src/cyberrange/adapters/`, `tests/adapters/`; widened by the orchestrator: `src/cyberrange/policy/catalog.py` and `tests/policy/` (service permissions `connection.use`, `connection.manage`), the connection-service wiring in `src/cyberrange/api/services.py`, `tests/api/routes_table.py`, `OWN_SUITE` in `tests/api/core/test_list_conventions.py`, `docs/openapi.json`
**Depends:** T45

Scope: `Connection` (ID, name, type, scope tenant or platform, endpoint and non-secret settings validated by the type's schema, credential as `SecretRef`, TLS verification on by default with optional pinned-CA reference, status, owner). Types come from adapter capability manifests: simulated provider, vCenter, container host, VPN gateway, Git source. `SecretStore` protocol with a resolver chain; shipped stores: operator-managed (env vars / mounted files, compatible with the existing `CR_SECRET_<REF>_*` convention) and in-memory for tests. Test-connection via the adapter probe with a time-out and sanitised result. Usage index (scenarios, instances, definitions). Rotation to a new secret version. Separate use and manage permissions. Adapters: every adapter exposes a side-effect-free health probe (status, latency, stable reason code, within a time-out) checked by the conformance suite, and receives endpoint and credentials only through a connection reference in `WorkloadContext`, declaring the connection type and settings schema it needs; adapter families are extensible so an IaC engine family can register (T52). Existing ESXi site configuration keeps working (map sites to connections).

Acceptance:
1. No API response, log line, audit event, error or stored record contains a secret value (planted marker searched everywhere).
2. Creation validates settings against the type schema; unknown type, missing required setting, or a secret in a non-secret field is rejected.
3. Test-connection returns healthy / degraded / down with a stable reason within the time-out for each simulated outcome; a TLS verification failure is down and never accepted silently.
4. Delete is refused while referenced, listing what refers to it. A disabled connection makes new launches fail closed with a clear reason; existing instances can still be torn down.
5. A user who may use but not manage a connection can select it for a launch and read only its name and type.
6. Resolving through env and file stores works; a missing or unreadable secret is a structured error naming the reference, not the value.
7. After rotation new operations use the new version; running operations finish with the version they started with.
8. Connections are tenant-scoped; a platform-scoped connection is usable by a tenant only when shared with it.
9. Every adapter passes the extended conformance suite (health probe, connection reference).

---

## T47 — Scenario service

**From:** H-T26. **Plan:** §4.1.
**Owns:** `src/cyberrange/scenarios/`, `tests/scenarios/`, `src/cyberrange/api/routers/scenarios.py`, `tests/api/scenarios/`; widened by the orchestrator: `src/cyberrange/api/routes/topologies.py` (legacy topology and revision routes resolve a revision to its scenario and apply scenario rights; orphaned lineages visible to administrators only), the validation budget in `src/cyberrange/topology/` so every validating path is guarded, `src/cyberrange/api/services.py` wiring, `tests/api/routes_table.py`, `OWN_SUITE` in `tests/api/core/test_list_conventions.py`, `docs/openapi.json`. Scenario approval needs `topology.approve` only (no author/approver separation in revision 2); two-person control would be a later policy task; also the revision lookups in `src/cyberrange/api/routes/reservations.py` and `src/cyberrange/api/routes/poc.py` (scenario use right, identical 404 before any status check)

**Carried from T44 review:** accepted schema patterns with three overlapping quantifiers still cost about 1.5 s per match on a 256-character value. Add a total validation budget per scenario, or tighten `pattern_is_safe` to two quantifiers or 128 characters, and test that a scenario with many such fields validates within the budget.
**Depends:** T44 T45

Scope: `Scenario` wraps T04 revision history: title, summary, tags, owner, tenant and project, status (draft, in review, approved, archived), working draft, revisions, and a layout document (positions, sticky notes, viewport) stored outside the topology content hash. Operations: create (blank, from template, from library entry, by import), rename and retag, save draft (optimistic concurrency), validate, submit, approve (T41), diff, duplicate, transfer ownership, archive and restore, delete, export and import as one package (topology YAML, layout, metadata). Lists with search by title and tag, filters by owner and status, sorting, pagination.

Acceptance:
1. Create, rename, retag, duplicate, archive and restore work through service and API; a duplicate has a new identity and the same topology hash.
2. The list supports search, filters, sorting and pagination; results are tenant-scoped and never include a scenario the user may not view.
3. Saving the layout never changes the topology hash. Saving a draft with a stale version is rejected with a conflict naming the current version.
4. Approved revisions stay immutable; a scenario with error diagnostics cannot be submitted; approval follows T41.
5. Delete is refused while any instance of the scenario is not archived (through an `InstanceLookup` protocol, stubbed until T53). Archive hides from default lists and keeps revisions and audit trail.
6. Export then import reproduces topology hash, layout and metadata. An oversize document, a secret-like value or an unknown node definition is rejected with diagnostics.
7. Every state-changing call emits an audit event with the actor and the scenario ID.

---

## T48 — Role and permission management

**From:** H-T29. Decision D10.
**Owns:** `src/cyberrange/rbac/`, `tests/rbac/`, `src/cyberrange/api/routers/rbac.py`, `tests/api/rbac/`; widened by the orchestrator: `src/cyberrange/policy/catalog.py` and `tests/policy/test_permission_catalog.py` (administration permissions `user.manage`, `role.view`, `role.manage`, `role.assign`), `src/cyberrange/api/routers/identity.py` (user administration gated by `user.manage`), the role-source wiring in `src/cyberrange/api/services.py` and `src/cyberrange/api/routes/definitions.py`, the bootstrap-assignment setting in `src/cyberrange/api/settings.py` (decision D17), `/rbac` rows in `tests/api/routes_table.py` and `OWN_SUITE` in `tests/api/core/test_list_conventions.py`, and `docs/openapi.json`. Route-table coverage is never weakened by exclusion. **D17 (orchestrator):** approver-grade built-in roles are never minted through the API; the operator seeds initial assignments through configuration (`bootstrap_assignments`: user, built-in role, tenant), applied idempotently at start-up and audited with a system actor, the same trust level as `bootstrap_admin`
**Depends:** T41 T45

Scope: the permission catalog read-only, grouped by area; built-in roles read-only; custom roles as named, versioned permission sets (stored; implements T41's `RoleResolver`); assignments binding a user to a role at platform, tenant or project scope; effective-permission query with explanations; the guards of invariant 15. Changes take effect on the next request.

Acceptance:
1. The catalog lists every permission the policy bundle references and nothing else; a test fails if a registered route requires a permission the catalog lacks.
2. Built-in roles cannot be edited or deleted. A custom role can be created and changed, and deleted only when unassigned.
3. Assignments are scoped; a role assigned in one tenant grants nothing in another; cross-tenant administration requires platform scope.
4. Nobody grants, through a role or an assignment, a permission they do not hold. Removing the last platform administrator is refused.
5. The effective-permission query names, per permission, the assignment and role that grant it; identical input gives identical output.
6. No custom role approves a prohibited-class action or stands in for a built-in approver in a safety approval.
7. Every change is audited with actor, target and the role content hash before and after; a revoked assignment stops working on the next request.

---

## T49 — Web application shell and sign-in

**From:** H-T34. Decision D8; amendment A3.
**Owns:** `frontend/` project files (package manifest, lock file, build/lint/test config), `frontend/src/shell/`, `frontend/src/main.ts`, `frontend/src/App.vue`, `frontend/e2e/shell/`, `src/cyberrange/web/`, `tests/web/shell/`; moving the existing designer under `frontend/src/features/designer/` without behaviour change; widened by the orchestrator: `tests/web/test_designer_contract.py` (designer path update), `frontend/tests/unit/` (import updates + shell unit tests), `frontend/e2e/serve.py` (session-based E2E server support).
**Depends:** T45

**Approved front-end dependencies (added before dispatch on `task/setup-agy-memory-ui-plan`):**
- `vue-router` — `4.6.5` (`^4.6.5` in `dependencies`), licence `MIT` — client-side SPA routing, permission-gated navigation guards, expired-session return-to-route redirects, and modular feature-route registration across the unified application shell while preserving `/designer` route compatibility.
- `@axe-core/playwright` — `4.14.1` (`^4.14.1` in `devDependencies`), licence `MPL-2.0` (dev/test-only; never bundled in production output) — automated WCAG accessibility assertions on every shell and feature screen in Playwright browser suites.

Scope: cohesive n8n-inspired enterprise application frame and shared design system / component kit per amendment A3 (left navigation rail: Dashboard, Scenarios, Instances, Knowledge center, Evaluation & POC operations, Administration; top context bar with user/tenant/session status; main workspace area). Sign-in, sign-out, expired-session handling. Route guards by permission. API client mapping domain problem responses, sending the CSRF token and idempotency keys. Shared component kit: data table (search, filter, sort, pagination); form generated from the supported JSON Schema subset (reused by the node details panel and connection settings); status and safety-class badges; confirmation dialog; toast/banner notifications; empty / loading / error states; a live-update stream/polling helper. Accessibility baseline (`@axe-core/playwright`), responsive laptop-to-ultrawide layout, translatable strings (English first). Feature registration so each screen task (`T54`, `T60`–`T64`, `T67`) adds routes and menu entries without editing a shared file. Served by the FastAPI API at `/` while preserving `/designer` route compatibility (`src/cyberrange/web/`); no external network request (`default-src 'none'`; self-only CSP). Licence inventory of bundled packages.

Acceptance:
1. Sign-in, sign-out and session expiry work end to end in a browser test; an expired session returns the user to sign-in and then to the page they were on.
2. A user without a permission does not see the menu entry and cannot open the route by address.
3. A feature module added under `features/` appears in navigation and routing without editing a shared file.
4. The schema form renders the supported field types, validates as the user types, and returns values that pass server validation; an unsupported keyword fails at build or test time.
5. The application loads and works with no external network request.
6. Automated accessibility checks pass on every shell page; every interactive control is keyboard-reachable.
7. Every destructive action passes through the confirmation component; an API error is shown with its stable code and a readable message.
8. The licence inventory lists every bundled package with version and licence; the build fails for a package missing from it.
9. The existing designer suites (unit, Playwright, `tests/web/`) still pass at the designer's new route.

---

## T50 — Integration health

**From:** H-T31.
**Owns:** `src/cyberrange/integrations/`, `tests/integrations/`, `src/cyberrange/api/routers/integrations.py`, `tests/api/integrations/`; widened by the orchestrator: `src/cyberrange/connections/secrets.py` (finding 8), a public system probe on `ConnectionService` in `src/cyberrange/connections/service.py`, the scheduler start in the `src/cyberrange/api/app.py` lifespan behind a `Settings` flag in `src/cyberrange/api/settings.py` (off by default; T58 turns it on in deployment), `src/cyberrange/api/services.py` wiring, `src/cyberrange/policy/catalog.py` and `tests/policy/` (`integration.view`, `integration.manage`), `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`

**Carried from T46 review (finding 8):** the secret reference to store key mapping lets a final segment `v<n>` alias a credential version (`secret://tenants/acme/vc1/v2` at version 1 and `secret://tenants/acme/vc1` at version 2 share a key). It stays inside one namespace. Refuse a final segment matching `v[0-9]+` in `connections/secrets.py`, or use a version separator that cannot occur in a segment, with a test.
**Depends:** T46

Scope: integration = connection + adapter; the platform's own parts (database, blob store, workflow engine, secret store) count too. Scheduled probes driven by the injected `Clock` and a scheduler (no real timers in tests). Per integration: status, last check, latency, reason code, sanitised detail, consecutive failures, next check, history trimmed by retention. Damped status changes. Checks beyond reachability: credential validity, API version in range, certificate expiring soon, licence or capacity signals. One event per status change. A pre-flight gate (for T53) refusing a launch onto an integration that is down or in maintenance, warning on degraded. "Check now" and maintenance mode.

Acceptance:
1. With simulated probes an integration moves healthy → degraded → down and back per thresholds; one failed probe does not flip the status.
2. Status, last check, latency, reason and history are returned per integration; history is trimmed to retention.
3. A hanging probe is cut off at the time-out and recorded down with reason `timeout`; an exception in one probe stops neither the scheduler nor other probes.
4. A certificate expiring soon and an API version out of range are each degraded with their own reason code.
5. The pre-flight gate refuses a launch onto a down or maintenance integration with the reason, and allows it with a warning when degraded.
6. A status change emits exactly one event; repeated identical results emit none. Maintenance mode and "check now" are audited.
7. Probe details never contain a secret or an endpoint with credentials; visibility follows permissions.

---

## T51 — Scenario templates and starter scenarios on definitions

**From:** H-T24.
**Owns:** `src/cyberrange/catalog/templates.py`, `src/cyberrange/catalog/data/templates/`, `tests/catalog/templates/`, `src/cyberrange/api/routers/templates.py`, `tests/api/templates/`
**Depends:** T43 T47

Scope: starter scenarios built only from T43 starter definitions, chosen for demos: single-VM sandbox; web application behind a WAF and a proxy; segmented network with a router, a firewall, a switch and N workstations (variable). Existing evaluation templates stay. Creating a scenario from a template goes through T47.

Acceptance:
1. Every shipped template, instantiated with defaults and with each boundary value of each variable, passes T04 validation with zero errors.
2. Out-of-range, unknown or wrongly typed variables are rejected; an undeclared variable cannot be supplied.
3. The workstation-count variable produces that many workstations with non-overlapping addressing.
4. Instantiation is deterministic: same template and variables give the same topology hash.
5. Template files are schema-validated at load; a malformed file fails with a precise error.
6. Creating a scenario from a template through the API yields a draft scenario owned by the caller, with the template and its version recorded as origin.

---

## T52 — IaC runner: simulated engine and opt-in live engines

**From:** H-T25. **Plan:** §4.4, §5.1, §11. Decision D7(b)(d).
**Owns:** `src/cyberrange/iac/`, `tests/iac/`, `docs/runbooks/iac.md`
**Depends:** T44 T46

Scope: an adapter of the T06 contract that realises a node from its approved definition: private working directory from the digest-pinned definition files; inputs rendered into the engine's variable format; plan then apply; declared outputs captured; engine state kept per instance; destroy from that state only. `IacEngine` protocol: a deterministic simulated engine for default gates (interprets declared resources, fault injection, inspectable inventory) and live engines for OpenTofu 1.8, ansible-core 2.17 and Docker Compose v2, each running the pinned binary in an isolated worker process. `StateStore` (in-memory, filesystem): per instance and node, tenant-scoped, secret material. Credentials from the node's connection (T46), resolved at run time and passed only to the engine process; output streamed to the step log with redaction. Engine rule set for T43 screening: allow-listed providers / modules / collections with pinned versions; rejection of constructs that execute arbitrary local commands (`local-exec`, `external` data sources, Ansible `shell`/`command`/`raw`/`script`, Compose `privileged`, host mounts, host network — final list in the runbook). Limits: time-out, cancellation, concurrency cap, working-directory removal after each run. Runbook: adding an engine binary and its provider mirror, the worker's network reach, recovering an instance whose state is lost.

Acceptance:
1. The runner passes the T06 conformance suite against the simulated engine; no default test runs a real binary or opens a network connection.
2. Apply then destroy leaves the simulated inventory and state store empty for that instance; destroy never touches another instance; destroy with no recorded state is a reported no-op.
3. Repeating apply with the same idempotency key creates nothing new and returns the same receipt; a failure part-way yields a structured error receipt and a truthful list of what exists.
4. Only an approved definition whose digest matches the pin runs; a changed file, an unapproved or a deprecated version is refused before any side effect.
5. No secret value appears in receipts, logs, events, state listings or errors (planted marker).
6. The rule set rejects a deny-listed construct or a non-allow-listed provider, naming the file and line.
7. A run exceeding its time-out is cancelled, reported and compensated; its working directory is gone afterwards.
8. Live-engine tests are opt-in behind an explicit marker and configuration and never run in the default gate.

---

## T53 — Instance service

**From:** H-T27. **Plan:** §4.3, §10.2. Decision D14.
**Owns:** `src/cyberrange/instances/`, `tests/instances/`, `src/cyberrange/api/routers/instances.py`, `tests/api/instances/`; widened by the orchestrator: `src/cyberrange/integrations/` and `tests/integrations/` (carried T50 fixes), the expiry-sweeper start in the `src/cyberrange/api/app.py` lifespan behind a `Settings` flag in `src/cyberrange/api/settings.py` (off by default; T58 turns it on), `src/cyberrange/api/services.py` wiring, `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`, and (review round 1) `tests/api/test_authorization.py` for a `view_gated` route flag: a caller who cannot view the object gets the missing-object 404, asserted instead of skipped

**Carried from T50 review:** `HealthScheduler.serve` must survive an exception from any step of `tick()` (`prune`, `due`), so the health thread never dies silently, with a test; the maintenance-note screen should refuse `secret://` references and command-like text, and its 422 must not name the internal model (`IntegrationHealth`). Treat `src/cyberrange/integrations/` and `tests/integrations/` as within Owns for these fixes.
**Depends:** T42 T47 T50

Scope: an instance is one provisioned copy of an approved scenario revision for an owner and a time window (reservation + range), built on the existing reservation, range and workflow services. Launch (revision, variables, window, target connection or site) → compile → provision. Per-node status and step timeline. Access details (VPN grant, jump host, addresses, console references; credentials as references only). Extend, suspend, resume, reset, redeploy one failed node, tear down, operator force-clean-up with explicit confirmation, sharing access through T08. Expiry warnings as events. Lists filtered by state, owner, scenario, "expiring within". Executions history with duration and outcome. Status stream. Pre-flight through T50. Implements T47's `InstanceLookup`.

Acceptance:
1. A launch from an approved revision reaches Active on the mock provider; teardown reaches Archived and leaves provider inventory, allocations and access grants empty.
2. A launch from an unapproved revision, without permission, beyond quota, or onto an integration reported down is refused before any allocation, with the reason.
3. Suspend then resume returns to Active with the same addresses; extend moves expiry and is refused with the conflict named when capacity is taken; reset returns to the checkpoint.
4. An instance past window and grace is torn down automatically; a warning event precedes it by the configured time; an extension before teardown cancels the expiry.
5. The status endpoint reports each node's state (pending, running, succeeded, failed) for a running workflow, and the stream delivers each change.
6. Access details never contain a secret; a user without a grant cannot read them; revoking a grant ends that user's VPN session.
7. Lists are tenant-scoped, filterable and paginated; the executions history shows every operation with status and duration.
8. Repeating any operation with the same idempotency key does not start a second workflow.

---

## T54 — Designer: authoring inside the shell on node definitions

**From:** H-T17 adjustment. Decision D8; amendments A2, A3.
**Owns:** `frontend/src/features/designer/`, `frontend/e2e/designer/`, `tests/web/test_designer_*.py`; widened by the orchestrator: `frontend/e2e/designer.spec.ts`, `frontend/e2e/helpers.ts` (legacy T17 designer migration to definitions + Scenario API)
**Depends:** T43 T47 T49

The existing designer (T17) keeps its n8n-style interaction (infinite dotted-grid canvas, rounded node cards with type icon/subtitle/status badge, edge handles with quick-insert `+`, sticky notes, minimap, zoom/fit controls, multi-select, copy/paste, duplicate, undo/redo) and its passing criteria, harmonized with the T49 shared design system per amendment A3. It registers as a feature route inside the unified shell (preserving `/designer` compatibility); the slide-in searchable nodes panel reads the T43 definition palette; the node details drawer uses the shell's schema form driven by the definition's parameter schema; saving, validating, optimistic-concurrency drafts, layout hints and immutable revisions go through the T47 scenario service.

Acceptance:
1. Dragging a starter definition from the panel creates a node pinned to that definition; its details panel renders the definition's parameter schema and rejects invalid values inline.
2. Save, validate, submit and revisions go through the scenario API; layout saves never change the topology hash; a stale save shows the conflict.
3. T44 diagnostics are marked on the node and the field or port they name.
4. Every canvas action has a keyboard path (add from panel, connect, open, duplicate, delete); the designer passes the shell's accessibility checks.
5. A node whose definition is unknown, unapproved or deprecated is shown as such with the diagnostic.
6. All existing designer suites pass or are migrated without loss of coverage.

---

## T55 — Knowledge center service

**From:** H-T32. Decisions D12, D15.
**Owns:** `src/cyberrange/knowledge/`, `tests/knowledge/`, `src/cyberrange/api/routers/knowledge.py`, `tests/api/knowledge/`; widened by the orchestrator: `src/cyberrange/api/services.py` wiring (including the scenario service's library hook), `src/cyberrange/api/settings.py` (asset store path and limits), `src/cyberrange/policy/catalog.py` and `tests/policy/` (knowledge permissions), `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`, and (review round 1) the library hook in `src/cyberrange/scenarios/` (`LibraryLookup.snapshot` and `ScenarioService.create_from_library` carry the principal) with `src/cyberrange/api/routers/scenarios.py` and `tests/scenarios/`
**Depends:** T47 T48

Scope: a library entry is a published, immutable snapshot of an approved scenario revision with reader metadata (title, summary, category, tags, products, difficulty, estimated resources and duration, author, version, change note). Audiences and rights per D15. "Use" copies into the user's own scenario with origin recorded. Entry versions; unpublish. Demo assets: Markdown demo script with version history; demo video as external link or upload (D12, default limit 500 MB); attachments. Asset store by content hash with size limit, content-sniffed type allow-list, checksum on write and read, range requests for video, per-tenant quota. Scripts rendered without active content; links limited to an allow-list of schemes. Search over title, tags, summary and script text.

Acceptance:
1. Publishing requires an approved revision and the publish permission; the entry pins the revision digest; later changes to the source scenario do not change the entry.
2. Visibility is enforced on every read path (list, search, detail, asset download); a user outside the audience gets no result and no hint of existence; tested per audience and right.
3. "Use" creates an independent scenario with origin recorded; launching from an entry needs the use right and passes the normal launch checks.
4. A demo script round-trips as Markdown with version history and is rendered without executing embedded HTML or script (script element and `javascript:` link injected).
5. An upload over the limit, outside the allow-list, or whose content does not match its declared type is rejected; stored assets verify by checksum and a tampered blob is detected on read.
6. Video download supports range requests and is authorised per request; an external link is stored and never fetched by the server.
7. Search by title, tag and script text, filtered by category and product, tenant- and permission-scoped, in a stable order.
8. Unpublishing hides from new use and keeps existing copies and their origin; every state change is audited; the tenant quota is enforced.

---

## T56 — VPN sessions and live WireGuard gateway adapter

**From:** H-T43, H-T08 adjustment (criterion 8). Decision D16.
**Owns:** `src/cyberrange/access/` (session listing and revocation only), `tests/access/`, `src/cyberrange/access_gateway/`, `tests/access_gateway/`, `docs/runbooks/vpn.md`; widened by the orchestrator: `src/cyberrange/api/routers/vpn.py`, `tests/api/vpn/`, `src/cyberrange/api/services.py` wiring, `src/cyberrange/policy/catalog.py` and `tests/policy/` (`vpn.session.view`, `vpn.session.revoke`), `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`
**Depends:** T46

Scope: sessions listed across a tenant's instances (user, instance, connected-since, last-seen) and revocable singly by an authorised administrator. An access adapter behind the T08 interface applying grants on a real WireGuard gateway configured as a connection (T46): add and remove peers with exactly the grant's routes, read live session state (last handshake, bytes, remote endpoint), emergency disconnect. The platform reaches the gateway through a small agent's management API on the gateway (proposed; confirm in the runbook). A simulated gateway with the same protocol serves the default gates.

Acceptance:
1. Session listing and single-session revocation are tenant-scoped and audited.
2. The adapter passes the T06 conformance suite and the T08 behaviour tests against the simulated gateway; no default test touches a real gateway.
3. Issuing a grant adds exactly one peer with exactly the grant's routes; revoking or expiring removes it; emergency disconnect removes every peer of the reservation — each verified by reading simulated gateway state.
4. Gateway session state feeds the session list; a peer with no handshake inside the configured interval is shown not connected.
5. Reconciliation reports peers no grant accounts for and never removes a peer the platform did not create.
6. The gateway is reached only through its connection; no key or credential appears in logs, receipts or errors.
7. Live tests are opt-in behind a marker and the owner's configuration.

---

## T57 — vCenter under IaC: operations adapter, network verification, provisioning path

**From:** H-T19–T22 adjustments under D7(c).
**Owns:** `src/cyberrange/providers/esxi/`, `tests/providers/esxi/`, `docs/providers/esxi.md`, `docs/runbooks/vcenter.md`; widened by the orchestrator: the starter switch and VM definition packages under `src/cyberrange/catalog/` (vSphere implementation only), `tests/e2e/` for the provisioning path, `src/cyberrange/api/services.py` wiring, plus the carried-fix paths below; and (review round 1) `docs/runbooks/iac.md` and `docs/runbooks/README.md`

**Carried from T52 review:** (1) `OpenTofuEngine._prepare` must always write the instance's recorded state, never keep a `terraform.tfstate` already in the workdir (today only T43's suffix allow-list prevents a shipped state file overriding it); (2) an Ansible destroy with no destroy playbook must fail closed instead of reporting `SUCCEEDED` with resources listed as removed; (3) require the binary SHA pins for live runs, or record why not; (4) fsync the state directory after the atomic rename. Treat `src/cyberrange/iac/` and `tests/iac/` as within Owns for these fixes, with a test each.
**Depends:** T52 T53

**Carried from T56 review (A–C):** (A) bridge `AccessService.issue_grant`/`revoke_grant` to the WireGuard gateway adapter so an issued grant adds its peer and the session list shows `peer_present` truthfully; (B) register `WireGuardGatewayAdapter` in the workflow registry and have the compiler emit `access.grant.*` steps carrying the instance's `vpn_gateway` connection reference; (C) a `ConnectionService.test` probe for `vpn_gateway` connections through the adapter's `probe()`, never reaching the network in default tests. Treat `src/cyberrange/access/`, `src/cyberrange/access_gateway/`, `src/cyberrange/connections/` (probe registration only) and the matching `tests/` paths as within Owns for these, with a test each.

Scope: OpenTofu (vSphere provider) definitions create and destroy VMs and port groups; `providers/esxi` becomes the operations adapter: power on/off, suspend, snapshot, revert, console reference, tagging, inventory discovery and template mapping (also resolving definition image references), read-back of machines carrying a reservation tag. It no longer clones in the IaC path; it deletes only a machine recorded in that reservation's receipts, as compensation when the engine's destroy fails. Network verification of the engine's plan before apply and of the inventory after apply: each range network is its own distributed port group with a VLAN from the T05 pool; management, lab-data, access and evidence networks distinct; no uplink or route without an approved egress rule; teardown detaches NICs, removes port groups, releases VLANs. The starter switch and VM definitions carry the vSphere implementation. The provisioning path runs on the in-repo fake vCenter with the simulated engine in the default gate, and on the lab vCenter with the live engine in the opt-in run, with identical assertions.

Acceptance:
1. Operations act only on machines that carry the reservation tag and appear in receipts; each operation is verified on the fake vCenter.
2. Plan-time and read-back verification each reject a shared port group, a VLAN outside the pool, merged planes, and an uplink or route without an approved egress rule.
3. Teardown order (NICs, port groups, VLAN release) is asserted through recorded steps; a failed engine destroy is compensated by delete-by-receipt only.
4. The full path (launch, suspend, resume, reset, teardown) passes on the fake vCenter with the simulated engine and leaves nothing behind.
5. The opt-in run uses identical assertions and touches only the folder, resource pool and network range the owner configured; anything else found is reported, never removed.

---

## T58 — Packaging, deployment and operations

**From:** H-T40. **Plan:** §12.
**Owns:** `deploy/`, `docs/operations/`, `tests/deploy/`; widened by the orchestrator: `README.md` identity and quick-start sections and the `serve` note in `src/cyberrange/cli.py` (stale since T45: `CYBERRANGE_IDENTITY=test_headers` is retired; describe session sign-in and the bootstrap admin). Also document approver recovery (from T48 review): a platform admin cannot reset or disable a user holding approver permissions; recovery is a replacement user plus a D17 `bootstrap_assignments` entry and a restart
**Depends:** T45 T49

Acceptance:
1. Every setting in the code appears in the configuration reference (default, whether it takes a secret reference), checked by a default-gate test; no default contains a real secret.
2. Starting with a required setting missing or invalid fails at once with a clear message and no partial start.
3. Where a container runtime is available, and in CI, the image builds, starts with only documented settings, becomes ready, and a browser test signs in against it; these tests are behind a marker.
4. The container runs as non-root with a read-only root filesystem apart from declared volumes (database files, blob store, engine state).
5. Backup then restore into a fresh installation reproduces scenarios, definitions, users and library entries, and the audit chain verifies.


**Carried from T55 review (b):** knowledge asset downloads re-hash the whole blob on every request, including each range request (O(size) per request on a 500 MB video). Add a verified marker keyed on digest, size, mtime and inode (or per-chunk hashes) so a range read verifies only what it serves, plus a per-user download rate limit, with tests including a tampered blob still detected. Treat `src/cyberrange/knowledge/` and `tests/knowledge/` as within Owns for this fix.
---

## T59 — Dashboard read models and API

**From:** H-T33. **Plan:** §12, §13.
**Owns:** `src/cyberrange/dashboard/`, `tests/dashboard/`, `src/cyberrange/api/routers/dashboard.py`, `tests/api/dashboard/`; widened by the orchestrator: `src/cyberrange/api/routers/instances.py` + `tests/api/instances/` (carried T53 denied-view 404 audit), `src/cyberrange/api/services.py`, `src/cyberrange/policy/catalog.py` (+ `tests/policy/`), `tests/api/routes_table.py`, `docs/openapi.json`
**Depends:** T40 T50 T53 T56

Scope: one summary endpoint and one stream: scenarios (total, by status, recently changed); instances (by state, running, launching, failed, expiring within 24 h, by owner); VPN connections; active users; integration-health roll-up; capacity and quota per tenant; recent activity from the audit trail; orphaned resources from the last reconciliation. Tenant members see their tenant; platform administrators see all and can filter. Figures come from the owning services' query interfaces, never another package's tables. Bounded, briefly cached queries with event invalidation.

Acceptance:
1. On a seeded multi-tenant fixture each figure equals the count obtained from the owning service.
2. A tenant user's dashboard contains only that tenant's data; a platform administrator sees all and can filter; no figure counts a tenant the viewer cannot see.
3. Launching, suspending and tearing down an instance changes the figures on the next read and pushes one stream update.
4. The VPN list shows user, instance, connected-since and last-seen, and drops a session when revoked or expired.
5. Active users follows the configured interval and T40 last-seen data; a disabled user never appears.
6. The summary is answered within a fixed budget of store calls, asserted by counting them, whatever the number of instances.
7. Recent activity never shows an audit event the viewer may not read.


**Carried from T53 review:** cap the per-instance event log (bounded retention with a test), and audit a same-tenant caller who gets the missing-instance 404 because they may not view it, as a denied read, without changing the response. Treat `src/cyberrange/instances/` and `tests/instances/` as within Owns for these fixes.
---

## T60 — Scenario and instance screens

**From:** H-T35; amendment A3.
**Owns:** `frontend/src/features/scenarios/`, `frontend/src/features/instances/`, `frontend/e2e/scenarios/`, `frontend/e2e/instances/`
**Depends:** T49 T51 T53

Scope: cohesive enterprise scenario, template gallery, and instance management workspaces inside the T49 shell (amendment A3). Scenarios: searchable/filterable catalogue (title, tag, status, owner), interactive **Templates Gallery** browsing `T51` starter and evaluation templates with variable inputs, boundary hints, and one-click scenario creation, create/duplicate/archive/restore/delete/import/export workflows, immutable revision history, readable structural & node/link graph diff viewer, and role-gated submit/approve actions. Instances: fleet list (filtered by state, owner, scenario, expiring-within) with live updates, rich instance detail workspace (state badge, expiry countdown with warning threshold, per-node readiness and step timeline, executions history), confirmed lifecycle actions (launch, extend, suspend, resume, reset, redeploy single failed node, tear down, operator force-clean-up), and access/VPN panel (copyable endpoints, console references, `secret://` reference indicators without secret values, WireGuard/OpenVPN configuration download).

Acceptance:
1. Browser tests create a scenario (blank and via the **Templates Gallery** from a `T51` template with variables), find it by search and by tag, duplicate, archive, restore, export and import it.
2. The revision history shows versions and a readable diff; approval actions appear only for a user who may approve.
3. A launch from the scenario page reaches a running instance on the mock provider, and the instance list shows the new state without a reload.
4. The instance page shows each node's state, the timeline and access details (copy buttons, VPN configuration download, never exposing a secret value); extend, suspend, resume, reset, redeploy failed node and tear down work, each after confirmation.
5. A user sees only the scenarios and instances they have rights to and cannot reach others by address.
6. Expiry is shown as a countdown with a warning state before the configured threshold.
7. Every scenario, template gallery and instance screen passes the shell's automated accessibility checks (`@axe-core/playwright`).

---

## T61 — Designer: launch from the canvas and executions

**From:** H-T41; amendments A2, A3.
**Owns:** `frontend/src/features/designer/` (launch and executions parts), `frontend/e2e/designer_launch/`
**Depends:** T53 T54

Scope: n8n-style in-canvas execution and lifecycle experience inside the unified designer (amendments A2, A3): launch modal collecting reservation time window, scenario variables, and target connection/site (surfacing T50 pre-flight integration warnings/blocks), live per-node step state badges streamed onto the canvas without reload, slide-over executions history and per-step timeline with compensation receipts and sanitised failure diagnostics, and confirmed in-canvas lifecycle operations (suspend, resume, extend, reset, redeploy failed node, tear down).

Acceptance:
1. Launch is enabled only for an approved revision the user may launch; the dialog collects window, variables and target; while provisioning each node shows its step state from the status stream without reload; no secret is displayed.
2. An executions list shows past launches, operations and teardowns with status and duration; selecting one shows per-node state, compensation results and operator actions for failed steps.
3. From the canvas the user can tear down, suspend, resume, extend and reset the instance they launched, each after confirmation, with the result shown on the nodes.
4. A failed node shows the sanitised error and offers redeploy when the service allows it.
5. Run state on the canvas is display only: it never changes the topology hash or the saved layout, and launch/executions drawers pass the shell's accessibility checks.

---

## T62 — Knowledge center screens

**From:** H-T36. Decisions D12, D15; amendment A3.
**Owns:** `frontend/src/features/knowledge/`, `frontend/e2e/knowledge/`
**Depends:** T49 T55

Scope: full Knowledge Center UI/UX inside the T49 shell (amendment A3): curated scenario library cards and table with search (title, tags, summary, script text) and filters (category, product, difficulty), publish flow from an approved scenario revision, audience & rights sharing modal (`private`, named users/groups, `tenant`, `platform`; `view`, `use`, `edit`), one-click "Use this scenario" (creates an independent copy with origin recorded and opens in the designer) and direct "Launch", XSS-safe Markdown demo script reader and split-pane versioned editor, HTTP-range-capable video player + client-side size-limit pre-checked uploader and external-link display (never server-fetched, invariant 14), attachments list with checksum/type indicators, and entry versions & origin lineage.

Acceptance:
1. Browser tests publish a scenario, set its audience, find it as another user inside the audience, and fail to find it as a user outside.
2. "Use this scenario" creates a copy that opens in the designer; "Launch" starts an instance.
3. The script reader renders Markdown safely (an injected script and `javascript:` link do not run); the editor previews and saves a new version.
4. A video plays from an uploaded file with seeking and from an external link; an over-limit upload shows the limit before anything is sent; attachments list and download cleanly.
5. The share dialog shows the current audience and rights; a change takes effect at once.
6. The entry page shows the versions and the origin of the entry, destructive actions (unpublish, delete asset) require confirmation, and every screen passes the shell's accessibility checks.

---

## T63 — Administration screens

**From:** H-T37. Decisions D10, D11, D13; amendment A3.
**Owns:** `frontend/src/features/admin/`, `frontend/e2e/admin/`; widened by the orchestrator: `tests/api/routes_table.py`, `docs/openapi.json` (carried T51 platform template deprecation endpoint)
**Depends:** T43 T46 T48 T49 T50 T56

Scope: cohesive enterprise Administration Suite inside the T49 shell (amendment A3) covering all seven administrative domains: Users (invite, edit, enable/disable with last-platform-admin guard, user sessions & revocation), Roles & Permission Catalog Editor (grouped read-only catalog, custom role builder disabling unheld permissions with explanation, scoped assignments, effective-permission breakdown), Connections (schema-driven settings form, write-only `secret://` credential references, test-connection probe status/latency/reason, secret rotation, dependent-usage list on refused delete), Integration Health Board (live status, last check, latency, reason code, probe history, "check now", maintenance mode), Node Definitions (package upload, screening report, two-person approval disabling self-approval with reason, deprecation including platform-template retirement), VPN Sessions (tenant-wide live session list and single-session revocation), and Audit Log Viewer & Export.

Acceptance:
1. Browser tests invite a user, assign a role, sign in as that user and see only the permitted menu.
2. The role editor does not let an actor select a permission they lack and says why; removing the last platform administrator is blocked with the reason.
3. The connection form never displays a stored secret; test connection shows status and reason; secret rotation works; delete lists what still uses the connection.
4. The health board shows status, last check and reason per integration and updates live; "check now" and maintenance mode work.
5. The audit viewer filters and exports, and entries the user may not read are absent.
6. A definition package can be uploaded and its screening result read; a second user approves the version; for the author the approve action is disabled with the reason shown; deprecation (including platform starter template retirement by a platform admin) works.
7. A VPN session can be revoked from the list and disappears from it.
8. Every destructive action is confirmed, and every screen passes the accessibility checks.

**Carried from T51 review:** there is no public way to retire a platform starter template: `registry.deprecate` goes through `_own` (`catalog/registry.py`), which rejects platform-owned records. Add a deprecate path for platform records restricted to a platform administrator, audited, with tests, and expose it on the node-definitions screen. Treat `src/cyberrange/catalog/`, `src/cyberrange/api/routers/templates.py` and the matching `tests/` paths as within Owns for this fix.

---

## T64 — Dashboard screen

**From:** H-T38; amendment A3.
**Owns:** `frontend/src/features/dashboard/`, `frontend/e2e/dashboard/`; widened by the orchestrator: `frontend/e2e/shell/shell.spec.ts` (align 3 pre-T64 fallback assertions with dedicated `/dashboard` and `/welcome` routes)
**Depends:** T49 T59

Scope: live Operations Dashboard inside the T49 shell (amendment A3) backed by `T59` summary and stream endpoints: KPI summary cards with one-click navigation to filtered lists (scenarios by status & recently changed; instances by state — running, launching, failed, expiring within 24 h, by owner; live VPN connections; active users; integration-health roll-up), per-tenant capacity and quota gauges, permission-scoped recent audit activity feed, reconciliation orphan alert banner, and platform-administrator tenant filter.

Acceptance:
1. On a seeded fixture the tiles, integration-health roll-up, capacity/quota gauges, recent activity and orphan summary match the figures the dashboard API returns, and each tile links to the matching filtered list.
2. Launching and tearing down an instance updates the tiles without a reload.
3. VPN connections and active users open lists with the fields T59 specifies.
4. A tenant user sees only their tenant; the tenant filter appears only for a platform administrator.
5. The page stays usable with no data and at 10,000 instances; lists are paginated, and the dashboard passes the shell's accessibility checks.

---

## T65 — Single sign-on provider (gated on D9)

**From:** H-T39. Starts only when the owner supplies the issuer and approves one token-verification dependency.
**Owns:** `src/cyberrange/identity_oidc/`, `tests/identity_oidc/`, `src/cyberrange/api/routers/sso.py`, `tests/api/sso/`
**Depends:** T45

Acceptance:
1. The full authorisation-code + PKCE flow against a simulated issuer signs a user in and creates or updates the user; state, nonce and PKCE are verified and each tampered case is rejected.
2. Wrong issuer, wrong audience, bad signature or past expiry is rejected.
3. Group-to-role mapping assigns roles as configured; a removed group removes the role at the next sign-in.
4. A disabled user cannot sign in through SSO; the local bootstrap administrator can still sign in when the issuer is unreachable.
5. No token or client secret appears in logs, audit events or errors.
6. Tests against a real issuer are opt-in and never run in the default gate.

---

## T66 — Target acceptance: CLI, end-to-end per target, runbooks, acceptance matrix

**From:** H-T18 adjustment; amendment A3. The existing evaluation e2e suites and runbooks stay.
**Owns:** `src/cyberrange/cli.py`, `tests/cli/`, `tests/e2e/targets/`, `frontend/e2e/milestones/`, `docs/acceptance.md`, `docs/runbooks/`
**Depends:** T51 T55 T57 T59 T60 T61 T62 T63 T64 T67

Acceptance:
1. One end-to-end test per row passes on the simulated provider and engine: (a) author, validate, approve, launch, suspend, resume, extend and tear down a scenario, with a fault injected during provisioning; (b) register and approve a node definition, use it in a scenario, launch on the simulated engine and destroy; (c) publish a scenario to the knowledge center, share it, use it as another user and launch; (d) create a user, a role, an assignment and a connection, then see a launch refused while the integration is down; (e) the dashboard figures after (a)–(d) match the services.
2. After every end-to-end test the provider inventory, engine state, allocations and active access grants are empty, and the audit chain verifies.
3. `docs/acceptance.md` has a row for each of TR-1 to TR-11 naming the tests that prove it and what still needs real infrastructure; a test fails if it names a missing test or omits a target.
4. CLI commands for scenarios, node definitions, instances, connections and health, each with success and failure exit-code tests.
5. Runbooks for daily health check, stuck instance, orphan clean-up, credential rotation, and backup and restore; their command snippets run in dry-run mode in a test.
6. A browser test walks the M2 and M4 demonstrations from sign-in to sign-out across the unified application shell.

**Carried from T57 review:** (1) the compiler emits `access.grant.*` steps carrying the instance's `vpn_gateway` connection reference (T56 carry B, second half; M3 needs it); (2) the workflow populates `WorkloadContext.connections` from the instance's scenario, replacing `IacRealiser.default_connection`; (3) add NIC-to-port-group attachment to the plan attribute allow-list so uplink and route rules are checked at plan time, not only on read-back. Treat `src/cyberrange/compiler/`, `src/cyberrange/workflow/`, `src/cyberrange/iac/` and the matching `tests/` paths as within Owns for these, with a test each.

---

## T67 — Evaluation & POC Operations Screens

**From:** Amendment A3. **Plan:** §6, §7, §9, §10.3–§10.5, §11. Decision D6 (pure front-end UI/UX over the already-merged evaluation and POC API routes; frozen backend packages are not modified).
**Owns:** `frontend/src/features/operations/`, `frontend/e2e/operations/`
**Depends:** T49

Scope: dedicated Evaluation & POC Operations workspace registering into the T49 shell via feature auto-discovery so literally every platform capability is operable through a cohesive enterprise UI/UX:
- **Test-Case Catalog & Explainable Stimulus Resolver:** searchable/filterable test-case list (`control_class`, `safety_class`, scenario family, tags), test-case detail & stimulus-requirement inspector, and interactive plan-resolution preview (`POST /testcases/{id}/resolve`) against an active range/instance showing pinned stimulus adapters, profiles and explanations — or `needs_authoring` / policy rejection reasons verbatim with no override path (invariants 2, 9).
- **Evaluation Runs & Emergency Controls:** runs table and run detail console (`RunState`, safety class, pinned `RunManifest` hash, missing approver roles), create run from a resolved `plan_id`, manifest-hash-bound multi-role approval (disabled with reason for ineligible or self-approving actors), run start & live phase timeline (`health_check` → `baseline` → `stimulus` → `recovery` → `cooldown`), synchronous **Emergency Stop** (`run.emergency_stop`) and range quarantine / quarantine-lift actions behind confirmation dialogs.
- **Evidence & Scorecard Inspector:** re-verified evidence package view (`GET /runs/{id}/evidence`), prominent `EvidenceValidity` badge (`valid`, `invalid`, `partial`, `failed` — invariant 5: tampered or incomplete packages never display as pass), scorecard metrics and criteria table, verified evidence ZIP export download, and retryable recovery action when the evidence store returns `503` with `Retry-After`.
- **POC Charters, Sessions & Bake-offs:** POC charter list, detail and creation form, POC session lifecycle and stage-gate progression (`GateStage` attestations for business baseline, observations, enforcement, bypass tests), charter-scoped vendor access grants, multi-candidate **Bake-off** side-by-side scorecard comparison matrix, and structured closeout checklist.

Acceptance:
1. Browser tests browse and filter the test-case catalog, preview stimulus resolution against an active range, display explainable adapter bindings on success, and surface `needs_authoring` or policy rejections clearly with no silent fallback or override.
2. Browser tests create a run from a resolved `plan_id`, inspect its manifest content hash and required approver roles, approve as an authorised second user, start the run, observe phase timeline updates, and trigger **Emergency Stop** after confirmation with immediate transition to `stopped`.
3. The evidence and scorecard view displays hash-verification status, renders `valid` scorecards and verified ZIP exports, and surfaces `invalid`/`partial` or `409 evidence_integrity_failed` states without ever showing a false pass (invariant 5).
4. Browser tests create a POC charter, open a POC session, submit stage-gate attestations, view a multi-candidate bake-off comparison built from verified runs, and complete closeout; attempting a generic `/runs` creation on a charter-bound range displays clear guidance (`poc_session_required`) linking to the POC session flow.
5. Navigation entries, routes and action controls respect RBAC permissions and tenant scope (invariant 16); unauthorized users neither see restricted controls nor open restricted routes by URL, and no secret value is ever displayed (invariants 8, 13).
6. Every destructive or high-impact action (emergency stop, range quarantine, vendor access revocation, charter closeout) passes through the confirmation dialog, and every operations screen passes automated `@axe-core/playwright` accessibility checks and keyboard navigation.

---

# Revision 3 — owner requirements of 7 December 2026

Active integration branch: **`agy/cyber-range-mvp`**.

Source: the owner's requirements of 7 December 2026 ("autoinfra orchestrator handover, backlog revision 3") and **amendment A4**. Revision 2 stays in force: its decisions, glossary, conventions and the shared definition of done apply to every task below. Where the merged code already meets part of a requirement, only the remainder is specified.

## Target requirements

| ID | Requirement | Done when |
|---|---|---|
| TR-12 | One Settings area handles platform setup and configuration | A platform administrator opens Settings from the Administration menu, reaches every setup and configuration function from one hub, and adds a vCenter through a three-step wizard. |
| TR-13 | Configuration variables are managed in Settings | Every variable and launcher-only setting of documentation section 2.5 is visible in Settings with its value, source and apply class. Each one that is safe to change is edited there, validated and audited, and takes effect live or at the next restart. |
| TR-14 | Virtualization monitoring | A Virtualization dashboard shows each vCenter with its clusters, ESXi hosts, datastores and VMs, with capacity, utilization history, issues and events. The Operations Dashboard shows two widgets: capacity per vCenter and host, and the provisioned running VMs with folder location, CPU, RAM, storage, running time and owning instance. |
| TR-15 | Four kinds of knowledge asset | The Knowledge Center stores, versions, shares and searches scenarios, blogs (text, video, uploaded documents), presentations (PPTX) and video demos. |
| TR-16 | Knowledge Center UX with an editor per kind | Each kind is created and edited in its own editor, the library filters by kind, and every form follows one layout standard and passes the accessibility checks. |

## Decisions (revision 3)

Each row gives a proposed answer for the owner to confirm, and what the swarm does until then.

| # | Decision | Proposed answer | Until the owner confirms |
|---|---|---|---|
| D18 | Typing a credential in the UI (reopens D11) | Yes, as `virtualsettingdetail.png` shows: write-only entry into an encrypted store. Two points remain for the owner: approve one encryption dependency (the coordinator records name, version, licence and reason), and supply the master key from the deployment (environment or mounted file), never from the UI | T72 does not start. The wizard and Connections accept a `secret://` reference and show the variable names to set |
| D19 | Which value wins when a setting is stored in Settings and also set in the environment | Default, then environment or launcher, then the value stored in Settings; the last one present wins. Deployment-class items come from the environment only. An environment variable that a stored value overrides is flagged on the status page, in `cyberrange health` and in the start-up log | Proceed on this answer |
| D20 | A real vCenter enabled from the UI | (a) Monitoring, read-only: yes. The wizard the owner asked for needs it. Platform administrator only, an explicit confirmation that names the endpoint, audited. (b) Provisioning opt-in (`CYBERRANGE_ESXI_REAL_SITES`): shown in Settings; editable (restart class, site name typed to confirm) only if the owner says so | (a) Proceed. (b) Read-only in the UI |
| D21 | The meaning of "tenant" in the monitoring requirement | The monitored system, a vCenter and its ESXi hosts, is called a **virtualization platform**. "Tenant" keeps its meaning, the organisation. The VM widget shows both: the platform a VM runs on and the tenant its instance belongs to | Proceed on this answer |
| D22 | Hypervisor types | vCenter with its clusters and ESXi hosts only (amendment A1). The wizard lists the types the API offers, so a later adapter appears with no change to the screen | Proceed on this answer |
| D23 | Does the wizard also make the vCenter a provisioning site | No. The wizard creates a `vcenter` connection and a monitoring registration, and can link the platform to an existing inventory site by name. Provisioning sites stay in the inventory file | Proceed on this answer |
| D24 | Knowledge kinds and file types | Kinds `scenario`, `blog`, `presentation`, `video_demo`. New upload types `.pptx` and `.docx`, macro-free and checked by content. No conversion or rendering on the server; slides are shown as an outline. Blog text is Markdown | Proceed on this answer |

## Glossary additions

| Word | Meaning | Name in code |
|---|---|---|
| Setting | One configuration item of the platform, with a default, a source and an apply class | Catalog entry in `platform_settings` (T70) |
| Apply class | When a changed setting takes effect: live, at restart, or from the deployment only | `SettingApply` (T68) |
| Virtualization platform | A monitored virtual infrastructure: one vCenter with its datacenters, clusters, ESXi hosts, datastores and VMs, or the simulated provider. This is the owner's "tenant" in the monitoring requirement (D21) | `VirtualizationPlatform` (T75) |
| Host | An ESXi host of a virtualization platform | `virtualization` models (T74, T75) |
| Provisioned VM | A VM that carries a reservation tag and so belongs to an instance | A VM with `reservation_id` |
| Unmanaged VM | A VM on a monitored platform that the cyber range did not create | A VM without a matching reservation |
| Poll | One read of a platform's inventory and usage | Collector tick (T75) |
| Entry kind | The type of a Knowledge Center entry: scenario, blog, presentation or video demo | `KnowledgeKind` (T68) |
| Knowledge center | Now: the library of published entries of all four kinds, with their sharing rules | T55, T81 |

"Tenant" is never used for a vCenter in code, API or UI.

## Revision 3 conventions

- The revision 2 conventions stay: router and feature ownership, the kernel rule, store protocols with in-memory and sqlite implementations, injected `Clock` and ID factory, stable error codes, an audit event for every state change.
- **No new dependency.** Charts, the wizard, the tree and the editors are original components. The only exception is the encryption dependency of T72, added by the coordinator if the owner approves it.
- **T70 declares every new setting and permission of this revision** (A4.2 and A4.8). Later tasks read them and do not edit `src/cyberrange/api/settings.py` or `src/cyberrange/policy/catalog.py`.
- **Wiring in `src/cyberrange/api/services.py` is serialised.** The tasks that add wiring are never in flight together. Order: T70, T71, T75, T77. T72 runs alone when it is released.
- **`frontend/src/shell/` changes only through T69**, dispatched when no screen task is in flight.
- **`frontend/e2e/serve.py` is shared.** T75 adds the seeded fake virtualization platform to it, so T78, T79 and T80 need no further change.
- **Test fixtures for Office files are generated in the test.** No binary deck or document is committed, and no fixture contains a real macro.
- **Monitoring is read-only.** No task in this revision adds a call that changes a virtualization platform. The default gates never reach a real vCenter; a run against one is opt-in, as under amendment A1.
- **Every new read path is tenant-scoped** (invariant 16), **every upload is untrusted** (invariant 14) and **every credential is write-only** (invariant 13). Tests plant a marker secret and search every output.
- **Front-end tasks** run the four front-end gates and the accessibility checks in light and dark themes.

## Milestones

| Milestone | Tasks | Demonstration for the owner |
|---|---|---|
| M6 Settings | T68 T69 T70 T71 T73, and T72 if D18 is confirmed | In the browser: open Settings, find every variable of documentation section 2.5, switch a scheduler on (live), change the job workers (restart), and see the restart banner and both audit entries. |
| M7 Virtualization monitoring | T74 T75 T76 T77 T78 T79 T80 | Add a vCenter with the wizard: on the fake reader in the default gate, and on the owner's vCenter in the opt-in run. See capacity per host, and the VMs of a launched instance with folder, CPU, RAM, storage, running time and instance, on both dashboards. |
| M8 Knowledge Center assets | T81 T82 T83 T84 T85 | Create and publish one entry of each kind in its own editor, share it, and read it as another user. |
| M9 Revision 3 acceptance | T86 | `docs/acceptance.md` shows a passing end-to-end test for each of TR-12 to TR-16. |

## Revision 3 status

"Suggested worker" follows the Worker Model Routing Policy; the coordinator decides.

| ID | Task | From | Milestone | Depends | Targets | Suggested worker | Status |
|---|---|---|---|---|---|---|---|
| T68 | Kernel revision for settings, virtualization and knowledge kinds | A4 | M6 | — (runs alone) | TR-13 TR-14 TR-15 | `worker_complex` | merged |
| T69 | Shell kit additions: wizard, settings directory, charts, tree, form field, icons | A4.1, A4.3–A4.7 | M6 | T49 | TR-12 TR-14 TR-16 | `worker_standard` | in_progress |
| T70 | Platform settings service and API | A4.1, A4.2 | M6 | T68 T45 T48 | TR-13 | `worker_complex` | pending |
| T71 | Live application of settings | A4.2 | M6 | T70 T81 | TR-13 | `worker_complex` | pending |
| T72 | Encrypted secret store and write-only credential entry | A4.3; D18 | M6 | T46 T70 | TR-12 | `worker_complex` | pending (gated on D18) |
| T73 | Settings screens | A4.1, A4.2 | M6 | T63 T69 T70 | TR-12 TR-13 | `worker_standard` | pending |
| T74 | vCenter monitoring reader (read-only) | A4.4 | M7 | T57 T68 | TR-14 | `worker_complex` | pending |
| T75 | Virtualization platforms: registry, setup API and collector | A4.3, A4.4 | M7 | T46 T50 T53 T71 T74 | TR-12 TR-14 | `worker_complex` | pending |
| T76 | Virtualization monitoring: history, issues and detail API | A4.4 | M7 | T75 | TR-14 | `worker_complex` | pending |
| T77 | Dashboard read models: virtualization capacity and provisioned VMs | A4.5 | M7 | T59 T75 | TR-14 | `worker_complex` | pending |
| T78 | Add-a-virtualization-platform wizard and platform management screens | A4.3 | M7 | T73 T75 | TR-12 | `worker_standard` | pending |
| T79 | Virtualization dashboard screen | A4.4 | M7 | T69 T76 | TR-14 | `worker_complex` | pending |
| T80 | Operations Dashboard widgets | A4.5 | M7 | T64 T69 T77 | TR-14 | `worker_standard` | pending |
| T81 | Knowledge asset kinds: service and API | A4.6 | M8 | T55 T68 | TR-15 | `worker_complex` | in_progress |
| T82 | Office document uploads and the presentation kind | A4.6; D24 | M8 | T71 T81 | TR-15 | `worker_complex` | pending |
| T83 | Knowledge Center UX refresh: library, entry workspace, scenario publishing | A4.7 | M8 | T62 T69 T81 | TR-16 | `worker_complex` | pending |
| T84 | Blog and video-demo editors and readers | A4.7 | M8 | T83 | TR-15 TR-16 | `worker_standard` | pending |
| T85 | Presentation uploader and viewer | A4.7 | M8 | T82 T83 | TR-15 TR-16 | `worker_standard` | pending |
| T86 | Revision 3 acceptance: end-to-end, documentation, runbooks | A4 | M9 | T58 T66 T71 T73 T76 T78 T79 T80 T84 T85 | TR-12 to TR-16 | `worker_standard` | pending |

## Wave plan

A task starts only when every dependency is merged. Tasks in one wave have disjoint "Owns" paths.

| Wave | Tasks | Notes |
|---|---|---|
| R3-0 | T68 | Kernel. Dispatched when no other task is in flight |
| R3-1 | T69, T70, T74, T81 | T74 only if T57 has merged; otherwise it joins the first wave after T57 merges. T70 edits `src/cyberrange/cli.py`, which T66 owns, so the two are not in flight together |
| R3-2 | T71, T73, T83 | T71 edits the knowledge service, so it follows T81. T73 needs T63 merged |
| R3-3 | T75, T82, T84 | T75 follows T71 (serialised wiring) |
| R3-4 | T76, T77, T78, T85 | T77 carries the wiring of this wave |
| R3-5 | T79, T80 | T80 needs T64 merged |
| R3-6 | T86 | After T58 and T66 |
| Gated | T72 | Any time after T70 once D18 is confirmed; not in flight with T71, T75 or T77. When it merges, the "New credential" mode of T78 switches on by itself |

## Traceability

| Target | Services and API | Screens | Proved by | Still needs real infrastructure |
|---|---|---|---|---|
| TR-12 | T70, T75; T72 (gated) | T69, T73, T78 | T73 c1; T78 c1–c5; T86 c6 | One vCenter added with the wizard in the opt-in run |
| TR-13 | T68, T70, T71 | T73 | T70 c1–c4; T71 c1–c4; T73 c2–c4; T86 row (f) | Nothing |
| TR-14 | T74, T75, T76, T77 | T79, T80 | T75 c3–c5; T76 c1–c5; T77 c1–c3; T79 c1; T80 c1–c3; T86 row (g) | One poll of the owner's vCenter (T74 c6, opt-in) |
| TR-15 | T81, T82 | T84, T85 | T81 c1–c8; T82 c1–c5; T86 row (h) | Nothing |
| TR-16 | T81 | T69, T83, T84, T85 | T83 c1–c6; T84 c1–c6; T85 c1–c4 | Nothing |

---

## T68 — Kernel revision for settings, virtualization and knowledge kinds

**From:** Amendment A4. Kernel task under the revision 2 rule for `src/cyberrange/domain/`.
**Owns:** `src/cyberrange/domain/`, `tests/domain/`, `docs/domain.md`
**Depends:** — (dispatched when no other task is in flight)

Scope: only what T70 to T82 need from the shared kernel, and nothing else. Opaque ID types for a virtualization platform and for a settings change, if the ID factory enumerates kinds. Enum `KnowledgeKind` (`scenario`, `blog`, `presentation`, `video_demo`). Enum `SettingApply` (`live`, `restart`, `deployment`). Any audit subject type that the kernel enumerates. Before dispatch the coordinator drops every item the kernel can already express; if nothing is left, the task is closed as not needed.

Acceptance:
1. Each new ID type round-trips, rejects a malformed value and has a stable prefix. Existing ID types and prefixes are unchanged, proven by a golden test.
2. Each new enum serialises to the lower-case names above and rejects an unknown value.
3. No existing public name of `cyberrange.domain` changes its meaning or signature. The existing test suite passes unchanged.
4. `docs/domain.md` documents every addition.

---

## T69 — Shell kit additions: wizard, settings directory, charts, tree, form field, icons

**From:** Amendments A3 (component kit) and A4.1, A4.3 to A4.7.
**Owns:** `frontend/src/shell/`, `frontend/e2e/shell/`, the shell unit tests
**Depends:** T49

Scope: the reusable, dependency-free components the screens of this revision share, so no feature builds its own.
- `WizardStepper`: numbered step header with done, current and upcoming states; Back, Next and Cancel; a validation gate per step.
- `SettingsDirectory`: section card with icon, upper-case title, description and a responsive three-column link grid.
- `FormField`: label above and left-aligned, inline required marker, help text, error text with code.
- `Tabs`, `TreeView` (expand, collapse, status dot), `TagInput` (chips with suggestions), `SplitButton` (menu), `FileDropzone` (drag and drop with a size check hook).
- Inline SVG charts: `LineChart` (several series on a time axis, legend with latest value), `MeterBar` (use against capacity, with a marker and thresholds), `Sparkline`. No canvas.
- Icons for settings, virtualization, host, datastore, VM, blog, presentation and video in `ShellIcon`.

Acceptance:
1. Each component has unit tests for rendering, keyboard use and edge cases. Charts render with no data, one point and many points, and the legend values equal the data.
2. Every chart offers a table alternative and passes the accessibility checks in light and dark themes.
3. The wizard cannot advance past an invalid step, Back keeps what was entered, Cancel with entered data asks for confirmation, and focus moves to the step heading on every step change.
4. The tree, tabs, tag input and split button work by keyboard alone, with the expected roles and states.
5. `frontend/package.json`, `frontend/package-lock.json` and `frontend/LICENSES.json` are unchanged. The built bundle makes no external request (the existing CSP test passes).
6. The existing shell unit and browser suites pass unchanged: no existing component changes behaviour.

---

## T70 — Platform settings service and API

**From:** Amendment A4.1, A4.2. Decisions D19, D20(b).
**Owns:** `src/cyberrange/platform_settings/`, `tests/platform_settings/`, `src/cyberrange/api/routers/platform_settings.py`, `tests/api/platform_settings/`; widened by the orchestrator: `src/cyberrange/api/settings.py` (the new fields of A4.2 and reading from the store), the start-up resolution in `src/cyberrange/api/app.py`, `src/cyberrange/api/services.py` wiring, `src/cyberrange/policy/catalog.py`, the built-in role grants and `tests/policy/` (the five permissions of A4.8), `src/cyberrange/cli.py` and `tests/cli/` (the `settings` subcommands only), `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`
**Depends:** T68 T45 T48

Scope: the settings catalog of A4.2, with one entry per item: key, page, label, description, type, bounds, default, source variable, apply class, `editable`, `sensitive`. A settings store (`Protocol`, in-memory and sqlite, compare-and-set on a revision). Effective settings resolved at start-up by the precedence of D19. API: `GET /settings` (catalog, effective value, source, pending-restart flag, grouped by page), `GET /settings/{key}`, `PUT /settings/{key}`, `DELETE /settings/{key}` (reset), `GET /settings/status` (changes waiting for a restart, overridden environment variables, bootstrap status, and the resolution status of each secret reference by name). A candidate value is validated by building the complete `Settings` with it. CLI: `cyberrange settings list`, `get` and `unset`, usable without a running server. In this task every accepted change takes effect at the next start; T71 adds live application. `esxi_sites` is `editable=false` until D20(b) is confirmed; the answer is one catalog flag.

Acceptance:
1. A test fails if a `Settings` field, or a variable read by `Settings.from_env`, has no catalog entry, or if a catalog entry names a field that does not exist. Every item of the two tables in A4.2 is present with the page, apply class and editability given there.
2. For every editable item a valid value is stored and is effective after a restart with source `settings`. An invalid value (out of bounds, an unknown choice, an inconsistent combination) is refused with its stable code and nothing is stored.
3. The precedence of D19 is proven for default, environment and stored value. An environment variable that a stored value overrides is reported by `GET /settings/status`, by `cyberrange health` and once in the start-up log.
4. A deployment-class item, and any item with `editable=false`, refuses a write with `setting_not_editable`, and still reports its effective value and source.
5. No secret value is returned, logged or audited. A marker secret planted as the bootstrap password and as a connection credential appears in no response, audit event, log line or CLI output of this task. Only references and the names of the variables that supply them are shown.
6. `settings.view` is needed to read and `settings.manage` to write. `settings.manage` is approver-grade and cannot be put in a custom role. A caller without the permission is refused and the refusal is audited.
7. A stored value that no longer validates stops start-up with a stable code that names the key and no value. `cyberrange settings unset <key>` removes it and the next start succeeds.
8. A write with a stale revision is refused with a conflict, and a repeated write with the same idempotency key returns the first result.
9. Every change and every reset emits an audit event with the key, the actor, and the old and new value.

**Note for T58.** The catalog is the source for the configuration reference that T58 criterion 1 asks for. If T58 has not started, generate that reference from the catalog instead of maintaining a second list.

---

## T71 — Live application of settings

**From:** Amendment A4.2 (apply class `live`).
**Owns:** the change notifier in `src/cyberrange/platform_settings/`, `tests/platform_settings/`; widened by the orchestrator: `src/cyberrange/api/services.py` and `src/cyberrange/api/app.py` (scheduler lifecycle and provider wiring). Treat `src/cyberrange/integrations/`, `src/cyberrange/instances/`, `src/cyberrange/knowledge/`, `src/cyberrange/inventory/` and the matching `tests/` paths as within Owns for reading a limit or period through an injected provider, and nothing else.
**Depends:** T70 T81

Scope: the items marked Live in A4.2 take effect without a restart. Services read those values through an injected provider instead of a value captured at start-up. The health scheduler and the instance sweeper start and stop with their switches and follow their periods. A restart-class item is never applied live.

Acceptance:
1. Switching the health scheduler on through the API starts checks within one period, and switching it off stops them, with no restart. The same holds for the instance sweeper. After 100 switches the thread count is what it was at the start.
2. A changed knowledge limit applies to the next upload that is declared. An upload in progress finishes under the limit it started with.
3. A changed tenant quota applies to the next reservation decision. A lowered quota never revokes an existing reservation, and a tenant without a limit is still denied.
4. A restart-class item changed through the API keeps its old effective value and is listed as waiting for a restart.
5. The tests drive time with the injected clock and contain no sleep.

---

## T72 — Encrypted secret store and write-only credential entry (gated on D18)

**From:** Amendment A4.3; decision D18, which reopens D11. Starts only when the owner confirms D18, approves one encryption dependency and says how the master key is supplied.
**Owns:** the secret stores in `src/cyberrange/connections/`, `tests/connections/`, `src/cyberrange/api/routers/secrets.py`, `tests/api/secrets/`; widened by the orchestrator: `src/cyberrange/api/services.py` wiring, `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`, and `pyproject.toml` (the coordinator adds the approved dependency in its own commit)
**Depends:** T46 T70

Scope: an `EncryptedSecretStore` in the `SecretStore` chain after the environment and file stores. Values are kept under the data directory with authenticated encryption. The master key comes from `secret_store_key_ref`, resolved from the environment or a mounted file only. Versions per reference fit the rotation of T46. Tenant namespaces are enforced. API: `PUT /secrets` writes the next version of a reference (user name and password); `GET /secrets/status` reports, for a reference, whether it resolves, its versions and the store that holds it. There is no route that reads a value.

Acceptance:
1. A written value resolves through `SecretStore.resolve` and a connection probe can use it. A marker value appears in no API response, log line, audit event or error, and not in the raw bytes of the store file.
2. A tampered record or a wrong key fails with `secret_unresolved` and a stable reason, and no part of a value is returned.
3. Without a master key the store is off: a write is refused with a stable code, the status reports reference-only mode, and the environment and file stores work as before.
4. A tenant administrator writes only under their own tenant's namespace. A write or a status request for another tenant's reference gives no hint that it exists.
5. Writing a new version does not change the version a connection uses until the connection is rotated. An operation in flight finishes with the version it started with.
6. The request body is size-limited, and an empty value or one with control characters is refused.
7. Every write is audited with the reference, the version and the actor, never the value.
8. The dependency is recorded with name, version, licence and reason.

---

## T73 — Settings screens

**From:** Amendment A4.1, A4.2.
**Owns:** `frontend/src/features/settings/`, `frontend/e2e/settings/`
**Depends:** T63 T69 T70

Scope: the Settings entry in the Administration group, Settings home with the six section cards, the configuration pages generated from the catalog, the Setup checklist and the Environment & restart status page, as A4.1 describes. The virtualization pages are T78.

Acceptance:
1. Settings home shows the six sections of A4.1 with their links. The filter narrows them. A link to an existing Administration screen opens it. A link the user may not open is absent. Without `settings.view` the menu entry is absent and the routes cannot be opened by URL.
2. Every item of A4.2 appears on exactly one page with its label, description, variable name, effective value, source badge and apply badge. The test walks the catalog returned by the API and checks each one.
3. Editing a value checks the catalog bounds in the browser, shows the server's stable code when the server refuses, shows a before and after confirmation, and on success either reports it applied (live) or adds it to the restart banner.
4. A deployment-class item is read-only and says why and how it is changed. An item that involves a secret shows the reference and whether it resolves. A planted marker secret is nowhere in the page.
5. Reset asks for confirmation and restores the environment or default value.
6. The Setup checklist shows each status of A4.1 and links to the page that fixes it. The status page lists pending restarts and overridden environment variables.
7. With `settings.view` only, every control is read-only. Leaving a page with unsaved changes asks first.
8. Every Settings screen passes the accessibility checks and works by keyboard alone.

---

## T74 — vCenter monitoring reader (read-only)

**From:** Amendment A4.4; amendment A1. Decision D20(a).
**Owns:** `src/cyberrange/providers/esxi/` (the monitoring reader only), `tests/providers/esxi/`, `docs/providers/esxi.md` (monitoring privileges)
**Depends:** T57 T68

Scope: a `VSphereMonitorReader` protocol with `connect()` and `snapshot()`. The snapshot is a set of frozen models for the objects and fields of A4.4: clusters, hosts, datastores, VMs with folder path and reservation tag, triggered alarms and recent events. Two implementations: an in-memory fake that tests plant and that the default composition uses, and a pyVmomi reader that uses the property collector, imports pyVmomi lazily and reads in bounded pages within a timeout. Where a site already has a connected client, the reader shares its session. The reader has no method that changes vCenter.

Acceptance:
1. The fake returns planted clusters, hosts, datastores and VMs with every field of A4.4. A snapshot is deterministic and sorted.
2. Against a stubbed service instance, with no network, the pyVmomi reader maps every field: the folder path from the parent chain, storage from committed and uncommitted space, running time from power-on, the reservation from the custom field. A disconnected host, or a VM without guest tools, does not fail the snapshot.
3. Read-only is proven: a test records every vSphere call made against the stub and each one is on an allow-list of read calls. The documented privileges are read-only.
4. An endpoint that is not a vCenter is refused. A TLS failure, an authentication failure and a timeout each map to a stable code. A marker credential appears in no error or log line.
5. A snapshot larger than the page size is read in pages. A snapshot cut short by the timeout is flagged partial and is never presented as complete.
6. A test against a real vCenter is opt-in and never runs in the default gate.

---

## T75 — Virtualization platforms: registry, setup API and collector

**From:** Amendment A4.3, A4.4. Decisions D20(a), D21, D22, D23.
**Owns:** `src/cyberrange/virtualization/`, `tests/virtualization/`, `src/cyberrange/api/routers/virtualization.py`, `tests/api/virtualization/`; widened by the orchestrator: `src/cyberrange/api/services.py` wiring and the collector start in the `src/cyberrange/api/app.py` lifespan, `frontend/e2e/serve.py` (a seeded fake platform with clusters, hosts and the VMs of seeded instances), `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`
**Depends:** T46 T50 T53 T71 T74

Scope: the `VirtualizationPlatform` record (name, kind, connection, linked site, visibility, polling interval and metric groups, status, last poll). Platforms come from two sources: each inventory site (mock as `simulated`, esxi as `vcenter` on the site's existing client), and monitor-only vCenters created from a `vcenter` connection. Setup API: `GET /virtualization/platform-types`, `POST /virtualization/platforms`, `PATCH`, `POST .../test`, `POST .../enable`, `POST .../disable`, `POST .../poll`, `DELETE`. A collector on the scheduler pattern of T50, driven by the injected clock, that stores the latest snapshot per platform (`Protocol`, in-memory and sqlite). The mapping from a VM's reservation to its instance, tenant, owner and scenario. A query interface for T76 and T77. The visibility rules of A4.4.

Acceptance:
1. A default deployment (the shipped mock site, no configuration) has one `simulated` platform with hosts and capacity derived from the site and the VMs of the mock provider, and every view of it is labelled simulated. An esxi site on the in-repo fake client is labelled simulated too.
2. Creating a platform from a connection checks that the connection is of type `vcenter` and runs the probe. A failed probe leaves the platform disabled with the stable reason. Enabling needs a passing probe.
3. A poll stores a snapshot with its time, duration and status. A failed poll keeps the previous snapshot, records the stable reason, and the platform turns `stale` after two missed polls. A platform configured for a real vCenter never falls back to fake or simulated data (invariant 2).
4. On a seeded fixture with several tenants, every VM with a reservation tag is mapped to its instance, tenant, owner and scenario, and a VM whose reservation is unknown is unmanaged.
5. A tenant user sees only the VMs of their own tenant's instances, and no host, datastore or platform figure. A platform administrator sees everything and can filter by platform and tenant. Unmanaged VMs are visible to platform administrators only. No count reveals anything outside the caller's scope.
6. A wizard-created platform reads a real vCenter only when its record carries the explicit opt-in set by a platform administrator. Without it the platform is `not_opted_in` and is never polled.
7. Monitoring changes nothing on the platform: the collector holds only a reader. Deleting a platform removes its own record, snapshots and history. Create, change, enable, disable and delete are audited.
8. The collector follows the switch and interval in Settings without a restart. A failing platform does not delay the others, and a platform is never polled twice at once.
9. A marker credential appears in no model, snapshot, log line or audit event.

---

## T76 — Virtualization monitoring: history, issues and detail API

**From:** Amendment A4.4.
**Owns:** `src/cyberrange/virtualization/` (history, issue rules and read models), `tests/virtualization/`, `src/cyberrange/api/routers/virtualization.py`, `tests/api/virtualization/`; widened by the orchestrator: `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`
**Depends:** T75

Scope: the utilization history with the retention of A4.4, the issue rules of A4.4 with thresholds from Settings, and alarms and events. Read endpoints: `GET /virtualization/summary`, `/tree`, `/platforms/{id}`, `/hosts`, `/datastores`, `/vms`, `/utilization`, `/issues`, `/events`, and a server-sent-event stream `GET /virtualization/stream` with one event per completed poll. Lists follow the API list conventions.

Acceptance:
1. On a seeded snapshot the summary figures (hosts, running and total VMs, physical cores, RAM, clusters, datastores, last poll), overall and per platform, equal the values computed from the snapshot.
2. After a known number of polls on a fixed clock, each chart range returns the expected points, hourly averages are correct, and samples beyond the retention are removed. The number of stored rows is bounded and asserted.
3. Each issue rule fires on its seeded condition and clears when the condition clears. Thresholds come from Settings.
4. The VM list filters by platform, cluster, host, power state, tenant, instance and managed or unmanaged; sorts by name, vCPU, memory, storage and running time; pages; and answers within a fixed budget of store calls at 10,000 VMs, asserted by counting them.
5. Tenant scope holds on every endpoint and on the stream, tested per endpoint: a tenant user gets their own tenant's provisioned VMs and nothing else.
6. The stream sends one update per completed poll and nothing about another tenant.
7. Alarms and events are bounded, time-ordered and paged, and their text is screened.

---

## T77 — Dashboard read models: virtualization capacity and provisioned VMs

**From:** Amendment A4.5.
**Owns:** `src/cyberrange/dashboard/`, `tests/dashboard/`, `src/cyberrange/api/routers/dashboard.py`, `tests/api/dashboard/`; widened by the orchestrator: `src/cyberrange/api/services.py` wiring, `docs/openapi.json`
**Depends:** T59 T75

Scope: two new figures on the dashboard summary, with stream invalidation. `virtualization_capacity`: per platform the status, last poll, hosts connected and total, physical cores, CPU, memory and storage as observed use against capacity with the amount held by reservations, and the host rows of A4.5. `provisioned_vms`: counts by power state, the totals of vCPU, memory and storage for running VMs, and the first rows by running time with the columns of A4.5. The figures come from the virtualization service's query interface, never from its tables.

Acceptance:
1. On a seeded fixture each figure equals the value the virtualization service returns.
2. For a tenant user `virtualization_capacity` is absent and `provisioned_vms` holds only their tenant. A platform administrator sees everything, and the tenant filter scopes both figures.
3. A completed poll, an instance launch and a teardown each change the figures on the next read and push one stream update.
4. The summary is still answered within its fixed budget of store calls; the existing T59 test is extended, not relaxed.
5. Every existing field of the summary is unchanged, proven by a contract test.
6. With no platform, or before the first poll, each figure carries an explicit no-data status. Zeros are never presented as measurements.

---

## T78 — Add-a-virtualization-platform wizard and platform management screens

**From:** Amendment A4.3. Decisions D18, D20(a), D22, D23.
**Owns:** the virtualization pages in `frontend/src/features/settings/`, `frontend/e2e/settings/`
**Depends:** T73 T75

Scope: the Virtualization platforms page and the three-step wizard of A4.3, on the `WizardStepper` of T69.

Acceptance:
1. A browser test adds a vCenter from start to finish on the fake reader: choose the type, enter the endpoint and a credential reference, pass Test connection, choose metrics and interval, finish. The platform then appears in the list with what the first poll found.
2. The type step lists only the types the API returns, and with one type it is preselected.
3. The endpoint field refuses a scheme, a path and user information. Next is disabled until Test connection has passed for the values on screen. Changing a value clears the test result. A failed test shows the status and the stable reason code.
4. In reference mode the step shows the variable names that supply the reference and whether it resolves. The New credential mode appears only when the API reports that the encrypted store is available. It has credential name, user name, password and confirm password; passwords are masked, never pre-filled and never shown again; a mismatch is stopped in the browser.
5. Finish asks for the confirmation of A4.3 that names the endpoint. Cancel at any step leaves nothing behind: the test checks through the API that no connection and no platform was created.
6. Poll now, edit, disable, enable and delete work from the list. Delete asks for confirmation and says the vCenter is not touched.
7. The pages respect `virtualization.manage`, pass the accessibility checks and work by keyboard alone.

---

## T79 — Virtualization dashboard screen

**From:** Amendment A4.4, A4.5.
**Owns:** `frontend/src/features/virtualization/`, `frontend/e2e/virtualization/`
**Depends:** T69 T76

Scope: the Virtualization dashboard of A4.4, registered in the Overview group: the two widgets of A4.5 at the top, then the assets tree, asset summary, utilization charts, events and alarms, potential issues, and the full provisioned-VMs table.

Acceptance:
1. On a seeded fixture every panel matches the API: tree, asset summary overall and per platform type, utilization for each range, issue counts, events, and the VM table.
2. Selecting a tree node scopes the other panels. The selection, the platform filter and the range are kept in the URL, and Back restores them.
3. A completed poll updates the panels without a reload. A stale or unreachable platform is flagged with the time of its last good poll. A simulated platform is labelled on every panel.
4. The VM table has the columns of A4.5 plus host and cluster; sorts, filters and pages; exports the filtered rows as CSV; links each row to its instance; and marks unmanaged rows, which only a platform administrator sees.
5. A tenant user sees only the Provisioned VMs panel for their own tenant.
6. The page stays usable with no platform, with monitoring switched off, before the first poll, and at 500 hosts and 10,000 VMs.
7. Every chart has its table alternative. The page passes the accessibility checks in both themes and works by keyboard alone.

---

## T80 — Operations Dashboard widgets

**From:** Amendment A4.5.
**Owns:** `frontend/src/features/dashboard/`, `frontend/e2e/dashboard/`
**Depends:** T64 T69 T77

Scope: the Virtualization capacity and Provisioned VMs widgets of A4.5 on the Operations Dashboard, below the KPI tiles, fed by the dashboard summary and stream.

Acceptance:
1. On a seeded fixture both widgets match the figures the dashboard API returns.
2. The capacity widget shows, per platform, the status, last poll, the CPU, memory and storage meters with the reservation marker, the host and VM counts, and an expandable host list with state, cores, CPU %, memory %, running VMs and uptime. Its link opens the Virtualization dashboard scoped to that platform.
3. The VM widget shows VM, instance (linked), tenant, platform, folder, vCPU, RAM, storage and running time; shows running VMs by default with the switch for the others; sorts by running time; and "View all" opens the full table with the same filter.
4. A poll, a launch and a teardown update the widgets without a reload.
5. A tenant user gets no capacity widget, and a VM widget limited to their tenant. The administrator's tenant filter scopes both widgets.
6. No-data, monitoring-off and stale states are shown as such. Every existing tile and section is unchanged, and the existing T64 browser tests pass. The widgets pass the accessibility checks.

---

## T81 — Knowledge asset kinds: service and API

**From:** Amendment A4.6. Decisions D12, D15, D24.
**Owns:** `src/cyberrange/knowledge/`, `tests/knowledge/`, `src/cyberrange/api/routers/knowledge.py`, `tests/api/knowledge/`; widened by the orchestrator: `tests/api/routes_table.py`, `OWN_SUITE`, `docs/openapi.json`
**Depends:** T55 T68

Scope: an entry gains a kind. Content per kind as in A4.6 for `blog` and `video_demo`; `presentation` is declared here and completed by T82. Draft status and the lifecycle of A4.6. Related entries. Search and counts by kind. The existing routes keep working: a create without a kind is a scenario entry. New routes for the other kinds: create a draft, replace its content, publish. A store migration turns every existing entry into kind `scenario`.

Acceptance:
1. Entries created before this task, in the in-memory store and in a sqlite fixture database, read back as kind `scenario` with all their data. Every existing T55 API test passes unchanged.
2. A blog holds an ordered list of blocks: text, video (an uploaded asset or an external link), document and image. Block count and text size are limited. A block refers only to an asset of the same entry. Adding, removing and reordering blocks round-trips. Rendered text is safe: an injected script element and a `javascript:` link do nothing.
3. A video demo holds exactly one video, an optional poster image, a Markdown description and chapters whose timestamps strictly increase. Invalid chapters are refused with a stable code.
4. The lifecycle draft, publish, unpublish, republish works for the new kinds. A draft is visible only to its owner and the tenant's curators, with no hint to anyone else. Publishing creates an immutable version. Publishing an edited entry creates the next version.
5. Audience and right are enforced on every read path for every kind, including the download of a block's asset and search. The `use` right, `/use` and `/launch` are refused for a kind other than `scenario` with a stable code. A platform audience never grants `edit`.
6. Search covers title, tags, summary and body text, with filters for kind, category and product, in a stable order. The counts per kind include only what the caller may see.
7. A related entry that the reader may not see is left out, with no hint.
8. An external video link is stored and never fetched. The tenant quota and the upload limits apply to every kind. Every state change is audited.
9. Deleting a draft removes its assets and frees their quota.

---

## T82 — Office document uploads and the presentation kind

**From:** Amendment A4.6. Decision D24. Invariant 14.
**Owns:** `src/cyberrange/knowledge/` (content checks, outline extraction, presentation content), `tests/knowledge/`, `src/cyberrange/api/routers/knowledge.py`, `tests/api/knowledge/`; widened by the orchestrator: `docs/openapi.json`
**Depends:** T71 T81

Scope: the upload allow-list gains `.pptx` and `.docx`, decided by content and validated as containers as A4.6 describes, with the standard library only and without extracting to disk. Outline extraction for a deck: slide count, slide titles, speaker notes and the embedded thumbnail. The `presentation` kind: one deck, its outline, an optional PDF rendition, versions. Size limits come from `knowledge_max_presentation_bytes` and `knowledge_max_document_bytes`, read live through the provider of T71.

Acceptance:
1. A valid `.pptx` and a valid `.docx` are accepted and stored by checksum, and the declared type must agree with the content. Each of these is refused with a stable code before anything is stored, in one table-driven test with fixtures built in the test: a renamed ZIP, a macro-enabled deck, an embedded OLE object, an external relationship that is not a hyperlink, a DOCTYPE or entity declaration, an encrypted file, an archive over the entry-count, size or ratio limit, and an entry name that escapes the package.
2. The size limit is checked before parsing. Memory and time for a file at the limit are bounded and asserted.
3. Slide count, titles and notes match a generated deck. Outline text is screened for control characters and credential-looking text, and is searchable through T81.
4. The server starts no process and makes no network call while handling a document, both asserted.
5. A presentation entry goes from upload to draft to published. Replacing the deck creates the next version, and the earlier deck stays downloadable to those who can see that version. Quota is accounted.
6. A download is served as an attachment with the stored type and `X-Content-Type-Options: nosniff`, is authorised on every request and supports range requests.
7. The existing allow-list behaves as before; the existing content-check tests pass.

---

## T83 — Knowledge Center UX refresh: library, entry workspace, scenario publishing

**From:** Amendment A4.7; amendment A3 area 6.
**Owns:** `frontend/src/features/knowledge/` except `kinds/blog/`, `kinds/video-demo/` and `kinds/presentation/`; `frontend/e2e/knowledge/` (the library and scenario specs)
**Depends:** T62 T69 T81

Scope: the library, the entry workspace frame and the scenario publish flow of A4.7, and a kind registry inside the feature: each kind is a folder under `kinds/` that exports its card, reader and editor and is discovered without editing a shared file. The scenario kind moves into `kinds/scenario/`.

Acceptance:
1. The library has the "New" menu with the kinds the user may create, kind tabs with counts, search and the filters of A4.7 across kinds, and Cards and Table views that show the kind. Tab, filters and view are kept in the URL.
2. A unit test registers a dummy kind by adding a folder, with no other file changed.
3. Scenario publishing is the three-step flow: the approved scenario is chosen from a searchable list, the revision defaults to the latest approved, duration and resources are prefilled and editable, and each error is shown beside its field with the server's stable code. The published entry opens in the workspace. The existing T62 browser tests pass with selector changes only.
4. The workspace shows, for every kind, the kind, status and version, the Details, Sharing and Versions panels, and Save draft, Publish and Unpublish with confirmation where an action is destructive. Leaving with unsaved changes asks first. A reader without the edit right gets no edit control.
5. The form standard of A4.7 holds: a test asserts that every input has a programmatic label, tags and products are chip inputs, and the category is chosen from existing values with an option to add one.
6. Every screen respects RBAC and tenant scope, passes the accessibility checks in both themes, and the publish flow works by keyboard alone.

---

## T84 — Blog and video-demo editors and readers

**From:** Amendment A4.7.
**Owns:** `frontend/src/features/knowledge/kinds/blog/`, `frontend/src/features/knowledge/kinds/video-demo/`, and their specs in `frontend/e2e/knowledge/`
**Depends:** T83

Scope: the block editor and article reader for `blog`, and the video editor with chapters and its reader for `video_demo`, as A4.7 describes.

Acceptance:
1. A browser test creates a blog with a text block, an uploaded video, an external-link video and an uploaded document; reorders blocks by keyboard and by pointer; saves the draft; previews; publishes. A user inside the audience reads it and a user outside cannot find it.
2. The text block has a Markdown toolbar (heading, bold, italic, list, link, code, quote) and a live preview in which hostile Markdown does nothing.
3. An upload over the limit shows the limit before any byte is sent. An upload shows progress and can be cancelled and retried. A refused type shows the server's reason.
4. A document block shows name, type, size and checksum status and offers Download. Nothing is rendered inline.
5. A video demo is created from an upload and from a link, with a poster and chapters. The chapter editor keeps time order and refuses a timestamp out of order. In the reader a chapter seeks the player.
6. Editing a published blog and publishing again shows a new version in Versions.
7. Both editors and readers pass the accessibility checks and work by keyboard alone.

---

## T85 — Presentation uploader and viewer

**From:** Amendment A4.7.
**Owns:** `frontend/src/features/knowledge/kinds/presentation/`, and its spec in `frontend/e2e/knowledge/`
**Depends:** T82 T83

Scope: the deck uploader, outline view and reader for `presentation`, as A4.7 describes.

Acceptance:
1. A browser test uploads a deck generated in the test, sees the slide count, titles and notes, fills in the details and publishes. A reader inside the audience sees the outline and downloads the deck.
2. A macro-enabled deck is refused with the server's reason and nothing is created.
3. A PDF rendition can be added and downloaded. Replacing the deck creates a new version and the earlier one stays listed.
4. The outline lists each slide with its number, title and notes that expand, has a search within the outline, and shows the thumbnail when there is one.
5. The uploader and viewer pass the accessibility checks and work by keyboard alone.

---

## T86 — Revision 3 acceptance: end-to-end, documentation, runbooks

**From:** Amendment A4. Extends T66 for TR-12 to TR-16.
**Owns:** the revision 3 rows in `tests/e2e/targets/`, the revision 3 walk in `frontend/e2e/milestones/`, `docs/acceptance.md`, `docs/runbooks/`, the configuration reference under `docs/operations/`
**Depends:** T58 T66 T71 T73 T76 T78 T79 T80 T84 T85

Acceptance:
1. One end-to-end test per row passes on the simulated provider and the fake reader: (f) change a live setting and a restart-class setting, and verify the effect, the restart list and the audit entries; (g) register a virtualization platform, poll it, launch an instance, and find its VMs with folder, CPU, RAM, storage, running time and instance in the dashboard figures, then tear down and find them gone; (h) create and publish one entry of each of the four kinds, share it, read it as another user, and fail to find it from outside the audience.
2. After every end-to-end test the provider inventory, allocations and active access grants are empty and the audit chain verifies.
3. `docs/acceptance.md` has a row for each of TR-12 to TR-16 that names the tests proving it and what still needs real infrastructure. The existing test that checks the matrix covers the new rows.
4. The configuration reference describes the Settings area, the precedence of D19 and the deployment-only items, and is generated from the T70 catalog.
5. Runbooks exist for recovering from a bad stored setting, adding a vCenter for monitoring with a read-only account, and rotating a credential. Their command snippets run in dry-run mode in a test.
6. A browser test walks sign-in, Settings, the wizard, the Virtualization dashboard, the Operations Dashboard widgets, creating a blog, and sign-out.

