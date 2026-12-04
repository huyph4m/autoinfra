# autoinfra — Cyber Range Platform

Project memory for every agent session in this repository. Keep it short and true;
update it in the same change that makes it stale.

## What this is

A vendor-neutral cyber range orchestration platform, built from
`docs/plan/implementation-plan.md` as amended by `docs/plan/amendments.md` (together the
source of truth for scope — cite "plan §4.3" or "amendment A1"; amendments win). Users compose or pick an approved topology, reserve resources,
provision an isolated range, pick a test case, get an explainable stimulus plan
(TRex / Ostinato / Atomic Red Team / MITRE Caldera), run it, and receive a
hash-verified evidence package and scorecard; then everything is torn down cleanly.

**Current target: backlog revision 2** (target requirements TR-1 to TR-11 of 3 December
2026, specified in `docs/tasks/BACKLOG.md` under "Revision 2"): provision and deprovision
from scenarios, an n8n-style designer, scenario and instance management, nodes defined as
IaC, a knowledge center, users / connections / roles / integration-health administration,
and a dashboard. The MVP (T01–T36) is merged; its evaluation track (runs, evidence,
stimulus, POC) is frozen — maintenance only.

Infrastructure is provisioned on **VMware vCenter with distributed switches** (amendment A1);
a mock provider with the same adapter contract is the default for tests and development.
Real infrastructure and real tools are touched only through these opt-in exceptions, each
behind explicit site/connection configuration the owner supplies and a test marker or
environment variable; default gates never touch them:
1. `providers/esxi`'s `PyVmomiClient` (vCenter).
2. The IaC runner's live engines (`iac/`: OpenTofu, ansible-core, Docker Compose binaries,
   decision D7), only for an approved, digest-matching node definition against a configured
   connection, in an isolated worker process.
3. The live WireGuard gateway adapter (`access_gateway/`, decision D16).
Nothing else shells out to real tools or generates real attack traffic. Emulation content is
metadata only (technique IDs, profile names, counters) — never payloads or exploit code.

## Vocabulary

Use these words the same way in code, API and screens (full glossary in the backlog):
**scenario** = named, versioned canvas design (`Topology` revisions + `Scenario` wrapper);
**instance** = one provisioned copy of an approved scenario revision (reservation + range);
**node definition** = versioned, approved package defining a node kind and the IaC that
creates it; **connection** = saved connection to an external system (credential as a
`secret://` reference); **integration** = connection + adapter, with health; **knowledge
center** = library of published scenarios with demo scripts, videos and attachments.
The plan's §10 "scenarios" are called "plan use cases".

## Layout

```
src/cyberrange/
  domain/      shared models, enums, state machines, errors, hashing, clock, audit protocol
  audit/       append-only hash-chained audit trail
  policy/      roles, RBAC+ABAC, safety classes, approval gates, egress rules
  topology/    validation, immutable revision store, graph diff
  catalog/     component catalog + topology templates
  inventory/   sites, capacity, IPAM, VLAN/VRF pools, reservations, quotas
  adapters/    adapter contract, capability manifest, registry, mock provider, conformance
  providers/   real infrastructure providers: esxi/ (vCenter + distributed switches via pyVmomi; in-repo fake)
  compiler/    topology revision -> site placement -> allocation -> execution plan
  workflow/    durable workflow engine, range lifecycle (provision/reset/teardown/reconcile)
  stimulus/    TRex, Ostinato, Atomic Red Team, Caldera adapters (simulated drivers)
  testcases/   test-case catalog, stimulus requirements, binding rules, resolver
  runs/        run controller, signed run manifest, phase timeline, emergency stop
  evidence/    artifact store, evidence package, scorecard and validity qualification
  access/      user VPN (WireGuard/OpenVPN) + site-to-site access adapters
  poc/         POC charter, control-class blueprints, bake-off comparison
  api/         FastAPI application
  web/         serves the built designer (static/ is build output, git-ignored)
  cli.py       operator CLI
frontend/      n8n-style topology designer: Vue 3 + Vue Flow + TypeScript + Vite (amendment A2)
tests/<package>/   mirrors src layout;  tests/e2e/ for cross-package scenarios
docs/plan/     plan + amendments.md         docs/tasks/BACKLOG.md   task specs + status
docs/process.md  delivery workflow          docs/reviews/           reviewer verdicts
```

Packages appear as their tasks merge; check `docs/tasks/BACKLOG.md` for status.

## Commands

```bash
python -m pytest                         # all tests (no install needed; pythonpath=src)
python -m pytest tests/topology -k overlap   # a subset
ruff check . && ruff format --check .    # lint + format gate
ruff check --fix . && ruff format .      # autofix
cd frontend && npm ci && npm run lint && npm run typecheck && npm test && npx vite build
```

All Python gates — and the front-end gates whenever `frontend/` changes — must pass before a
task is done. Use `python -m pytest`, not bare
`pytest`: some environments put an isolated pytest without the project dependencies first
on PATH.

## Engineering conventions

- Python ≥ 3.12, full type hints, pydantic v2 models. Models that represent approved or
  recorded facts (revisions, manifests, receipts, audit events, evidence) are
  `frozen=True`. `extra="forbid"` on anything parsed from user input.
- Runtime dependencies are limited to those in `pyproject.toml` (pydantic, PyYAML,
  FastAPI, uvicorn) plus the stdlib; `pyVmomi` is an optional extra (`esxi`) imported
  lazily and only inside `providers/esxi`. Durable state uses stdlib `sqlite3`. Do not add
  dependencies in a task; raise it with the orchestrator.
- **Import shared things from `cyberrange.domain`** — IDs, `Clock`, error base classes,
  `canonical_hash`, enums, lifecycle state machines, `AuditSink`. Never redefine them
  locally. `docs/domain.md` is the reference for that package: read it before writing
  code. Free-form maps (config, hints, audit details, parameters) are screened for
  secrets and commands, so name fields accordingly — `operation` not `command`, `phases`
  not `steps`, and never a credential-like key without a `secret://` reference.
  Packages may depend on `domain` and on packages listed in their task's
  "Depends" line, nothing else. No import cycles.
- **Determinism**: no `datetime.now()` / `time.time()` / unseeded `random` / `uuid4()`
  in library code. Take a `Clock` and an ID factory by injection; tests use the fixed
  ones from `domain`. Iteration order that affects output must be sorted.
- **Persistence**: define a `Protocol` for each store, with an in-memory implementation
  and, where the plan demands durability (workflow, audit, reservations, revisions), a
  sqlite implementation behind the same protocol. Tests run both via parametrization.
- **Errors**: raise subclasses of `CyberRangeError` carrying a stable machine-readable
  `code`. Never swallow exceptions; never return `None` to signal failure.
- **Audit**: any state-changing service method emits an `AuditEvent` through the injected
  `AuditSink`, with the reservation or run correlation ID.

## Safety invariants (plan §2, §9, §11; 10–16 from revision 2) — reviewers reject violations

1. **Fail closed.** Unknown, missing, or ambiguous input is a rejection, never a default
   allow.
2. **No silent fallback.** A missing test-case binding becomes `NEEDS_AUTHORING`; an
   unapproved adapter is never substituted.
3. **Never destroy outside the run manifest.** Teardown and compensation act only on
   resources recorded in receipts for that reservation.
4. **Idempotency.** A repeated reservation/run/provision request with the same
   idempotency key returns the existing operation; it never allocates twice.
5. **Evidence is never erased** by a failure, stop, or teardown path, and an incomplete
   evidence chain is `INVALID`/`PARTIAL`, never pass or fail.
6. **Plane separation.** Management, control, lab-data, access, and evidence zones stay
   distinct in models and validation; default-deny egress; no default routes or broad
   prefixes on access or site-to-site grants.
7. **Revoke access before releasing** addresses; withdraw routes before credentials.
8. **No secrets in models, logs, YAML, or tests** — only opaque secret *references*.
9. **Approved content only.** Prohibited safety class is rejected by policy with no
   override path.
10. **IaC lives in node definitions, never in a scenario.** A scenario references a
    definition by ID, version and digest and supplies parameter values its schema accepts.
    The secret and command screens on scenario content stay.
11. **Only approved, digest-matching definitions run.** Approval is by an identity other
    than the author. A changed file, an unapproved or a deprecated version is refused before
    any side effect.
12. **Engine state is secret material.** Stored per instance and tenant, never returned by
    the API, never logged. Destroy acts only on that instance's state.
13. **Credentials are write-only.** A stored secret is never returned, displayed, logged or
    placed in an event or error. Tests plant a marker secret and search every output.
14. **Uploaded and imported content is untrusted.** Size limits before parsing, type checks
    on content not file name, no active content when rendering, and the server never
    fetches a user-supplied URL.
15. **Administration cannot escalate.** Nobody grants a permission they do not hold. The
    last platform administrator cannot be removed or disabled. A custom role never stands in
    for a built-in approver role in a safety approval.
16. **Tenant scope applies to every read path** — lists, search, dashboard counts and
    existence checks. A caller without rights gets no result and no hint the object exists.

## Delivery process

Work is delivered as tasks from `docs/tasks/BACKLOG.md`, each by a worker agent on its own
branch/worktree, reviewed by an independent reviewer agent, then reviewed and merged by
the orchestrator. Read `docs/process.md` before starting or reviewing a task. Workers
touch only the paths their task owns; shared files (`pyproject.toml`, `CLAUDE.md`,
`docs/tasks/BACKLOG.md`, `.github/`, `frontend/package*.json`) are changed only by the
orchestrator; `domain/` changes only through a dedicated kernel task run alone. CI
(`.github/workflows/ci.yml`) runs the Python and front-end gates on every push; a merge
needs a green run as well as the orchestrator's own gate run.

Integration branch: `claude/cyber-range-mvp`. Task branches: `task/T<NN>-<slug>`.
