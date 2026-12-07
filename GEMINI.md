---
description: Always-on project memory, engineering conventions, 16 safety invariants, and Antigravity swarm delivery rules for the autoinfra Cyber Range Platform.
---

# autoinfra — Cyber Range Platform (Antigravity Project Memory)

Always-on workspace rule for every Antigravity session in this repository (mirrored with
`CLAUDE.md`). Keep both short, accurate, and synchronized in the same commit whenever
scope, layout, or workflow changes.

## What this is

A vendor-neutral cyber range orchestration platform built from
`docs/plan/implementation-plan.md` as amended by `docs/plan/amendments.md` (amendments A1,
A2, A3, A4 win over `implementation-plan.md`; cite "plan §4.3" or "amendment A4").

**Current target: backlog revision 3** (`docs/tasks/BACKLOG.md`, "Revision 3", building on
Revision 2 TR-1–TR-11 and Amendment A3): target requirements **TR-12 to TR-16** and
**Amendment A4** (Settings area, virtualization monitoring and Knowledge Center asset kinds):

- Unified **Vue 3 + Vue Flow + Vue Router + TypeScript + Vite** SPA served by FastAPI at `/`
  (preserving `/designer` compatibility), covering every platform capability:
  application shell & RBAC navigation (`T49`, `T69`), live operations dashboard +
  virtualization widgets (`T64`, `T80`), dedicated read-only virtualization monitoring
  dashboard (`T79`), settings & configuration hub + vCenter monitoring wizard (`T73`, `T78`),
  scenarios & templates gallery (`T60`), n8n-style visual designer + in-canvas launch &
  executions (`T54`, `T61`), scenario instances & VPN config (`T60`), knowledge center with
  four asset kinds and per-kind editors (`T62`, `T83`–`T85`), administration suite (`T63`),
  and evaluation & POC operations screens (`T67`).
- MVP (`T01`–`T36`) and Amendment A3 UI (`T49`, `T54`, `T59`–`T64`, `T67`) are merged;
  remaining Revision 2 tasks (`T57`, `T58`, `T66`, gated `T65`) finish alongside Revision 3
  (`T68`–`T86`); evaluation backend packages (`runs`, `evidence`, `stimulus`, `testcases`,
  `poc`) remain frozen (maintenance only).

**Real-infrastructure exceptions (opt-in only, never touched in default gates):**

1. `providers/esxi`'s `PyVmomiClient` (VMware vCenter + distributed switches, amendment A1).
2. `iac/` live engines (OpenTofu 1.8, ansible-core 2.17, Docker Compose v2, decision D7),
   only for an approved, digest-matching node definition against an enabled connection in an
   isolated worker process.
3. `access_gateway/` live WireGuard gateway adapter (decision D16).
   Nothing else shells out to real tools or generates real attack traffic; emulation content is
   metadata only — never payloads or exploit code.

## Vocabulary

Use identical terms across code, API, and UI (`docs/tasks/BACKLOG.md` glossary):

- **scenario** — named, versioned canvas design (`Topology` revisions + `Scenario` wrapper)
- **instance** — one provisioned copy of an approved scenario revision (reservation + range)
- **node definition** — versioned, approved package defining a node kind, schema, and IaC
- **connection** — saved external-system connection holding only `secret://` credential refs
- **integration** — connection + adapter, with scheduled health status
- **knowledge center** — library of published entries of all four kinds (`scenario`, `blog`,
  `presentation`, `video_demo`) with sharing audiences, scripts, videos and attachments
- **entry kind** — Knowledge Center entry type (`KnowledgeKind`: `scenario`, `blog`,
  `presentation`, `video_demo`)
- **setting** — one platform configuration item with default, source, and apply class (`platform_settings/`)
- **apply class** — when a setting change takes effect (`SettingApply`: `live`, `restart`, `deployment`)
- **virtualization platform** — monitored virtual infrastructure (one vCenter with datacenters,
  clusters, ESXi hosts, datastores and VMs, or simulated provider). **"Tenant" is never used
  for a vCenter in code, API, or UI** (decision D21).
- **host** — an ESXi host of a virtualization platform
- **provisioned VM** — a VM carrying a reservation tag belonging to an instance (`reservation_id`)
- **unmanaged VM** — a VM on a monitored platform not created by the cyber range
- **poll** — one read-only collector tick of a virtualization platform's inventory and usage
- **plan use cases** — the five §10 flows in `docs/plan/implementation-plan.md`

## Layout

```
src/cyberrange/
  domain/          shared models, enums, state machines, errors, hashing, clock, audit protocol
  audit/           append-only hash-chained audit trail
  identity/        users, scrypt auth, sessions, invitations, activity tracking
  policy/          roles, permission catalog, RBAC+ABAC, safety classes, approval gates, egress
  rbac/            custom roles, scoped assignments, effective-permission explanations
  topology/        validation, definition-pinned checks, immutable revision store, graph diff
  catalog/         node-definition registry, starter definitions, component catalog + templates
  scenarios/       scenario service (drafts, revisions, layout, import/export, approval)
  inventory/       sites, capacity, IPAM, VLAN/VRF pools, reservations, quotas
  connections/     saved connections, SecretStore chain, probes, secret rotation
  integrations/    scheduled integration health probes, damping, maintenance mode, pre-flight
  adapters/        adapter contract, capability manifest, registry, mock provider, conformance
  iac/             IaC runner (simulated engine + opt-in OpenTofu, Ansible, Compose workers)
  providers/       esxi/ (vCenter + distributed switches via pyVmomi; in-repo fake)
  compiler/        topology revision -> site placement -> allocation -> execution plan
  workflow/        durable workflow engine, range lifecycle (provision/suspend/resume/reset/redeploy/teardown)
  instances/       instance service, per-node timeline, executions, access details
  knowledge/       knowledge center library (scenario, blog, presentation, video_demo), sharing, uploads
  dashboard/       live operational summary read models, virtualization widgets, event-invalidated streams
  platform_settings/ platform settings catalog, store, live notifier, restart/override status
  virtualization/  read-only virtualization platform registry, collector, history, issues, query models
  stimulus/        TRex, Ostinato, Atomic Red Team, Caldera simulated drivers
  testcases/       test-case catalog, stimulus requirements, binding rules, resolver
  runs/            run controller, signed run manifest, phase timeline, emergency stop
  evidence/        artifact store, evidence package, scorecard, validity qualification
  access/          user VPN + site-to-site grants and session management
  access_gateway/  live WireGuard gateway adapter + simulated gateway
  poc/             POC charter, control-class blueprints, bake-off comparison
  api/             FastAPI application (routes/ + auto-discovered routers/)
  web/             serves built SPA at / and /designer (static/ is git-ignored build output)
  cli.py           operator CLI
frontend/          unified Vue 3 + Vue Flow + Vue Router + TypeScript + Vite SPA (amendments A2, A3, A4)
                   src/shell/, src/features/{dashboard,virtualization,scenarios,designer,instances,knowledge,admin,settings,operations}/, e2e/
tests/<package>/   mirrors src layout; tests/e2e/ for cross-package scenarios
.claude/agents/    canonical worker.md & reviewer.md (mirrored in .agents/agents/)
docs/plan/         implementation-plan.md + amendments.md
docs/tasks/        BACKLOG.md (task specs, dependencies, Owns paths, status)
docs/process.md    Antigravity swarm delivery workflow     docs/reviews/   reviewer verdicts
```

## Commands & local toolchain

```bash
python -m pytest                         # all tests (pythonpath=src)
ruff check . && ruff format --check .    # lint + format gate
cd frontend && npm ci && npm run lint && npm run typecheck && npm test && npx vite build
```

Local macOS host toolchain (untracked outside VCS):

- **Python / pytest:** `PYTHONPATH=src /Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/python -m pytest`
  (In shared worktrees, verify `PYTHONPATH=src .../python -c "import cyberrange; print(cyberrange.__file__)"` points inside your worktree's `src/`.)
- **Ruff:** `/Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/ruff`
- **Node / npm:** `/opt/homebrew/bin` (`export PATH="/opt/homebrew/bin:$PATH"`)

Never claim a gate passed without running it. Never push to remote unless explicitly asked by the user.

## Engineering conventions

- Python ≥ 3.12, full type hints, pydantic v2 (`DomainModel`: `frozen=True`, `extra="forbid"`).
- Runtime dependencies are restricted to `pyproject.toml` (pydantic, PyYAML, FastAPI, uvicorn + stdlib `sqlite3`; `pyVmomi` lazy optional extra inside `providers/esxi` only). Never add Python or npm dependencies inside a task; only the coordinator adds approved dependencies with recorded name, version, licence, and reason.
- **Import shared primitives from `cyberrange.domain`** (`docs/domain.md`) — IDs, `Clock`, error classes, `canonical_hash`, enums, state machines, `AuditSink`. Free-form maps are screened for secrets and commands (`operation` not `command`, `phases` not `steps`, credentials only via `secret://` references). Respect strict package dependency edges from each task's `Depends` line; no import cycles.
- **Determinism:** never call `datetime.now()`, `time.time()`, unseeded `random`, or `uuid4()` in library code; inject `Clock` and `IdFactory`. Sort any iteration order that affects output.
- **Persistence:** define a `Protocol` per store with in-memory and (where durable) `sqlite3` implementations verified by one parametrized test suite.
- **Errors:** raise `CyberRangeError` subclasses with stable `code`; never swallow exceptions or return `None` to signal failure.
- **Audit:** every state-changing service method emits an `AuditEvent` via `AuditSink` with correlation ID.

## Safety invariants (1–16) — reviewers reject any violation

1. **Fail closed.** Unknown, missing, or ambiguous input is a rejection, never a default allow.
2. **No silent fallback.** A missing test-case binding becomes `NEEDS_AUTHORING`; an unapproved adapter is never substituted.
3. **Never destroy outside the run manifest.** Teardown and compensation act only on resources recorded in receipts for that reservation.
4. **Idempotency.** A repeated reservation/run/provision request with the same idempotency key returns the existing operation; it never allocates twice.
5. **Evidence is never erased** by a failure, stop, or teardown path, and an incomplete evidence chain is `INVALID`/`PARTIAL`, never pass or fail.
6. **Plane separation.** Management, control, lab-data, access, and evidence zones stay distinct in models and validation; default-deny egress; no default routes or broad prefixes on access or site-to-site grants.
7. **Revoke access before releasing** addresses; withdraw routes before credentials.
8. **No secrets in models, logs, YAML, or tests** — only opaque secret _references_.
9. **Approved content only.** Prohibited safety class is rejected by policy with no override path.
10. **IaC lives in node definitions, never in a scenario.** A scenario references a definition by ID, version and digest and supplies parameter values its schema accepts. The secret and command screens on scenario content stay.
11. **Only approved, digest-matching definitions run.** Approval is by an identity other than the author. A changed file, an unapproved or a deprecated version is refused before any side effect.
12. **Engine state is secret material.** Stored per instance and tenant, never returned by the API, never logged. Destroy acts only on that instance's state.
13. **Credentials are write-only.** A stored secret is never returned, displayed, logged or placed in an event or error. Tests plant a marker secret and search every output.
14. **Uploaded and imported content is untrusted.** Size limits before parsing, type checks on content not file name, no active content when rendering, and the server never fetches a user-supplied URL.
15. **Administration cannot escalate.** Nobody grants a permission they do not hold. The last platform administrator cannot be removed or disabled. A custom role never stands in for a built-in approver role in a safety approval.
16. **Tenant scope applies to every read path** — lists, search, dashboard counts and existence checks. A caller without rights gets no result and no hint the object exists.

## Antigravity swarm delivery process

Read `docs/process.md` before starting or reviewing a task:

- **Coordinator (Orchestrator):** Gemini 4 Neon High (`gemini-4-neon-high`) — manages `BACKLOG.md`, shared files (`pyproject.toml`, `CLAUDE.md`, `GEMINI.md`, `.github/`, `frontend/package*.json`), dispatches swarm workers, performs final verification, and merges `--no-ff` into `agy/cyber-range-mvp`.
- **Worker (`worker_complex` / `worker_standard`):** Routed per the Worker Model Routing Policy below between **Gemini 4 Carbon Medium** (`gemini-4-carbon-medium`), **Claude Sonnet 5.5 Medium** (`claude-sonnet-5-5-medium`), and **Gemini 4 Hydrogen Medium** (`gemini-4-hydrogen-medium` for boilerplate/docs overflow), inheriting `.claude/agents/worker.md` / `.agents/agents/worker.md` — runs in its own `workspace:"share"` worktree on branch `task/T<NN>-<slug>`, edits only its task's `Owns` paths, passes all gates, commits cleanly (`T<NN>: <imperative subject>`), and notifies `@reviewer`.
- **Reviewer:** Claude Sonnet 5.5 Medium (`claude-sonnet-5-5-medium`, falling back to `gemini-4-hydrogen-medium` when the Claude/GPT 5h limit drops below 20% or hits 0%, inheriting `.claude/agents/reviewer.md` / `.agents/agents/reviewer.md`) — inspects `git diff agy/cyber-range-mvp...HEAD` inside the author's worktree without modifying source/tests, runs gates independently, probes edge cases and invariants 1–16, commits `docs/reviews/T<NN>.md` ending with `VERDICT: APPROVED` or `VERDICT: CHANGES_REQUESTED`, and notifies `@<worker>` on changes requested or `@coordinator` on approval.

## Worker Model Routing Policy

Route high-context, complex engineering tasks to `Gemini 4 Carbon Medium` and well-scoped, isolated tasks to `Claude Sonnet 5.5 Medium` (~65% Gemini Carbon / ~35% Claude Sonnet split).

1. **Assign to `worker_complex` (`Gemini 4 Carbon Medium` — `gemini-4-carbon-medium`) when:**
   - The subtask spans 3+ tightly coupled files, architectural refactoring, or cross-module state/async logic.
   - Diagnosing root-cause bugs, race conditions, or subtle integration failures.
   - Fixing a diff that failed verification from the `reviewer`.

2. **Assign to `worker_standard` (`Claude Sonnet 5.5 Medium` — `claude-sonnet-5-5-medium`) when:**
   - The subtask is isolated to 1–2 files with clear specs (standalone UI components, CRUD handlers, type definitions, config updates, or unit tests).
   - Executing straightforward, single-scope edits where context size is small and predictable.
   - Offload pure boilerplate or bulk documentation passes to `Gemini 4 Hydrogen Medium` (`gemini-4-hydrogen-medium`) if either primary pool nears its 5h cap.

3. **Shared Pool & Concurrency Guardrails:**
   - Cap total simultaneously running workers at **4** (owner limit); within that, cap `worker_standard` at **2** concurrent agents so `reviewer` (which shares the Claude/GPT pool) always retains 5h quota headroom.
   - If the Claude/GPT 5h limit drops below 20% or hits 0%, route all `worker_standard` tasks to `Gemini 4 Carbon Medium` (`gemini-4-carbon-medium`) until the 5h window resets and `reviewer` to `gemini-4-hydrogen-medium`.

Integration branch: `agy/cyber-range-mvp` (branched from `claude/cyber-range-mvp` at `d06cac5`). Task branches: `task/T<NN>-<slug>`.
