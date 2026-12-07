# Delivery process

Three roles operating on the Antigravity swarm message board and isolated Git worktrees.
Canonical role descriptions and 5-step rules live in `.claude/agents/worker.md` and
`.claude/agents/reviewer.md`, mirrored with Antigravity subagent frontmatter in
`.agents/agents/worker.md` and `.agents/agents/reviewer.md`. Project memory lives in
`CLAUDE.md` and `GEMINI.md` (auto-discovered by Antigravity).

| Role | Model | Does | Does not |
|---|---|---|---|
| Coordinator (Orchestrator) | Gemini 4 Neon High (`gemini-4-neon-high`) | Spawns swarm worktrees, dispatches workers per the Worker Model Routing Policy and reviewers, performs final review, merges `--no-ff` into `agy/cyber-range-mvp`, updates the backlog | Skip the reviewer; merge a `CHANGES_REQUESTED` branch |
| Worker (`worker_complex` / `worker_standard`) | `worker_complex`: Gemini 4 Carbon Medium (`gemini-4-carbon-medium`) · `worker_standard`: Claude Sonnet 5.5 Medium (`claude-sonnet-5-5-medium`, max 2 parallel; overflow boilerplate/docs to `gemini-4-hydrogen-medium`) | Inherits `.claude/agents/worker.md` (`.agents/agents/worker.md`); implements one task on its task branch inside its `workspace:"share"` worktree, with tests, and commits | Touch paths outside the task's "Owns" list; merge; edit the backlog; push to remote |
| Reviewer | Claude Sonnet 5.5 Medium (`claude-sonnet-5-5-medium`; fallback `gemini-4-hydrogen-medium` if Claude/GPT 5h limit < 20% or 0%) | Inherits `.claude/agents/reviewer.md` (`.agents/agents/reviewer.md`); independently verifies the author's worktree and task branch against its spec and `CLAUDE.md` / `GEMINI.md`; writes a verdict | Edit source or test code; approve with failing gates |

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

Active integration branch: **`agy/cyber-range-mvp`** (branched from `claude/cyber-range-mvp` at `d06cac5`).

## Flow for one task

1. **Dispatch.** Coordinator checks every dependency is `merged`, spawns an author worker via
   Antigravity `swarm{action:"add", workspace:"share"}` (giving the worker an isolated Git
   worktree), has it branch `task/T<NN>-<slug>` from `agy/cyber-range-mvp`, and marks the
   task `in_progress`.
2. **Work.** Worker reads `CLAUDE.md` (`GEMINI.md`), this file, its task section in
   `docs/tasks/BACKLOG.md`, the cited plan and amendment sections, and the merged code it
   depends on. It implements the task inside its own worktree, runs the Python gates (and the
   four front-end gates whenever `frontend/` changes), and commits on `task/T<NN>-<slug>`.
   When complete, it posts `@reviewer [ready] ...` on the swarm board with its worktree path,
   branch name, what was built, public API summary, criterion-to-test map, and anything
   deliberately left out.
3. **Review.** Independent reviewer inspects the author's reported worktree read-only apart
   from writing `docs/reviews/T<NN>.md` (which it commits on the task branch). It must:
   - run `pytest`, `ruff check .`, `ruff format --check .` (and front-end `lint`,
     `typecheck`, `test`, `vite build` when `frontend/` changed) itself;
   - check each acceptance criterion against a real test, and try to break the code
     (edge cases, the 16 safety invariants in `CLAUDE.md` / `GEMINI.md`) with throwaway
     scripts kept out of the repo;
   - check `git diff --stat agy/cyber-range-mvp...HEAD` stays inside "Owns";
   - end the verdict file with exactly `VERDICT: APPROVED` or
     `VERDICT: CHANGES_REQUESTED`, with numbered, actionable findings marked
     `[blocking]` or `[nit]`.
4. **Rework.** On `CHANGES_REQUESTED` the reviewer tags `@<worker>` on the swarm board; the
   same worker fixes the blocking findings in its worktree and tags `@reviewer` for
   re-review (without waking `@coordinator`). After three rounds without approval the
   coordinator decides: narrow the task, fix it directly, or mark it `blocked`.
5. **Merge.** On `APPROVED` the reviewer tags `@coordinator`; the coordinator reads the diff
   and verdict, re-runs the gates on the branch rebased onto `agy/cyber-range-mvp`, and
   merges into `agy/cyber-range-mvp` with `git merge --no-ff`. It then re-runs the gates on
   `agy/cyber-range-mvp`, marks the task `merged` in `docs/tasks/BACKLOG.md`, kills the
   finished worker (`swarm{action:"kill"}`, removing its shared worktree), and pushes only
   when requested by the project owner.

## Statuses

`pending` → `in_progress` → `in_review` → `merged`, or `blocked` with a reason.

## Parallelism

Tasks in the same wave have disjoint "Owns" paths and may run concurrently in isolated
`workspace:"share"` worktrees, paced to stay within model quota limits; a task counts as in
flight from dispatch until it is merged or blocked. A task never starts before all of its
dependencies are merged, so workers always build on real code rather than guessed interfaces.

## Commits

Small, descriptive, imperative subject prefixed with the task ID, e.g.
`T04: reject overlapping subnets in topology validation`.

## Continuous integration (revision 2)

`.github/workflows/ci.yml` runs `ruff check`, `ruff format --check`, `python -m pytest`, and
the front-end lint, type check, unit tests and build on every push and pull request. Every
merge requires passing Python and front-end gates on both the task branch and the
`agy/cyber-range-mvp` integration branch. If the gates cannot run, no task starts.

## Shared surfaces (revision 2)

- **API routes.** After T45, every feature task owns `src/cyberrange/api/routers/<package>.py`
  and `tests/api/<package>/`; routers are discovered, never registered by editing a shared
  file. The coordinator regenerates `docs/openapi.json` at each merge that adds routes.
- **Screens.** After T49, every screen task owns `frontend/src/features/<area>/` and
  `frontend/e2e/<area>/` and adds routes and menu entries through the shell's feature
  registration without editing a shared file.
- **Kernel.** `src/cyberrange/domain/` changes only through a task written for that purpose
  (T38, T39, later kernel tasks), dispatched when no other task is in flight — never as a
  side effect of a feature task.
- **Dependencies.** Tasks never add dependencies (Python or npm). The coordinator adds an
  approved dependency in its own commit before the task that needs it, recording name,
  version, licence and reason.

## Stop conditions (revision 2)

Besides a failing gate, a change outside "Owns", three rejected review rounds and an
unlisted dependency, stop the affected task and report to the owner when: a task would touch
real infrastructure or run a real tool outside the exceptions in `CLAUDE.md`; a worker or
reviewer proposes weakening a safety invariant to pass a criterion; a secret value is found
in the repository, its history, a log or a report; a task depends on an unanswered owner
decision; or an opt-in run would create anything outside the folder, resource pool, network
range or gateway the owner configured, or reconciliation reports an object the platform did
not create.

## Report line after each merge

`T<NN> | worker started <date> | sent to review <date> | review rounds <n> | verdict | merged <date> | merge commit <sha> | criteria met <n>/<total>`
