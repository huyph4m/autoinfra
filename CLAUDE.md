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

**Current target: the MVP** (plan §4.5 steps 1–3). Infrastructure is provisioned on
**VMware ESXi** through the vSphere API (amendment A1); a mock provider with the same
adapter contract is the default for tests and development. Generators, emulation tools,
VPN gateways, and devices sit behind adapters with *simulated* backends. The only code
allowed to talk to real infrastructure is `providers/esxi`'s `PyVmomiClient`, and only
when a site is explicitly configured for it; tests never do unless opted in by
environment variable. Nothing shells out to real tools or generates real attack traffic.
Emulation content is metadata only (technique IDs, profile names, counters) — never
payloads or exploit code.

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
```

All three gates must pass before a task is done. Use `python -m pytest`, not bare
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

## Safety invariants (plan §2, §9, §11) — reviewers reject violations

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

## Delivery process

Work is delivered as tasks from `docs/tasks/BACKLOG.md`, each by a worker agent on its own
branch/worktree, reviewed by an independent reviewer agent, then reviewed and merged by
the orchestrator. Read `docs/process.md` before starting or reviewing a task. Workers
touch only the paths their task owns; shared files (`pyproject.toml`, `CLAUDE.md`,
`docs/tasks/BACKLOG.md`, `domain/` after T01) are changed only by the orchestrator.

Integration branch: `claude/cyber-range-mvp`. Task branches: `task/T<NN>-<slug>`.
