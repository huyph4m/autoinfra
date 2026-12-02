# Task backlog

Derived from `docs/plan/implementation-plan.md` as amended by `docs/plan/amendments.md`
(A1: VMware ESXi provider; A2: n8n-style designer). Process: `docs/process.md`.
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
| T37 | API status-code polish from the T36 review | 12 | T36 | pending |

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
