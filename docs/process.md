# Delivery process

Three roles. Agent definitions live in `.claude/agents/`.

| Role | Model | Does | Does not |
|---|---|---|---|
| Worker | Sonnet 5.5 (`claude-sonnet-5-5`) | Implements one task on its task branch, with tests, and commits | Touch paths outside the task's "Owns" list; merge; edit the backlog |
| Reviewer | Sonnet 5.5 (`claude-sonnet-5-5`) | Independently verifies the task branch against its spec and `CLAUDE.md`; writes a verdict | Edit code; approve with failing gates |
| Orchestrator | Fable 5.2 | Creates worktrees, dispatches workers and reviewers, does the final review, merges, updates the backlog | Skip the reviewer; merge a `CHANGES_REQUESTED` branch |

## Flow for one task

1. **Dispatch.** Orchestrator checks every dependency is `merged`, then creates
   `git worktree add .worktrees/T<NN> -b task/T<NN>-<slug> claude/cyber-range-mvp`
   and marks the task `in_progress`.
2. **Work.** Worker reads `CLAUDE.md`, this file, its task section in
   `docs/tasks/BACKLOG.md`, the cited plan sections, and the merged code it depends on.
   It implements the task inside its worktree, runs the three gates, and commits on the
   task branch. It reports: what was built, public API summary, how each acceptance
   criterion is tested, and anything it deliberately left out.
3. **Review.** Reviewer works in the same worktree, read-only apart from writing
   `docs/reviews/T<NN>.md` (which it commits). It must:
   - run `pytest`, `ruff check .`, `ruff format --check .` itself;
   - check each acceptance criterion against a real test, and try to break the code
     (edge cases, the safety invariants in `CLAUDE.md`) with throwaway scripts;
   - check `git diff --stat claude/cyber-range-mvp...HEAD` stays inside "Owns";
   - end the verdict file with exactly `VERDICT: APPROVED` or
     `VERDICT: CHANGES_REQUESTED`, with numbered, actionable findings marked
     `[blocking]` or `[nit]`.
4. **Rework.** On `CHANGES_REQUESTED` the same worker fixes the blocking findings and the
   same reviewer re-reviews. After three rounds without approval the orchestrator
   decides: narrow the task, fix it directly, or mark it `blocked`.
5. **Merge.** On `APPROVED` the orchestrator reads the diff and the verdict, re-runs the
   gates on the branch rebased onto the integration branch, and merges with
   `git merge --no-ff`. It then re-runs the gates on the integration branch, marks the
   task `merged` in the backlog, removes the worktree, and pushes.

## Statuses

`pending` → `in_progress` → `in_review` → `merged`, or `blocked` with a reason.

## Parallelism

Tasks in the same wave have disjoint "Owns" paths and may run concurrently, but at most
**two tasks are in flight at a time** (project owner's limit, to pace model usage); a
task counts as in flight from dispatch until it is merged or blocked. A task never
starts before all of its dependencies are merged, so workers always build on real code
rather than guessed interfaces.

## Commits

Small, descriptive, imperative subject prefixed with the task ID, e.g.
`T04: reject overlapping subnets in topology validation`.

## Continuous integration (revision 2)

`.github/workflows/ci.yml` runs `ruff check`, `ruff format --check`, `python -m pytest`, and
the front-end lint, type check, unit tests and build on every push and pull request. From
revision 2 on, a merge needs a green CI run on the task branch as well as the
orchestrator's own gate run. If the gates cannot run, no task starts.

## Shared surfaces (revision 2)

- **API routes.** After T45, every feature task owns `src/cyberrange/api/routers/<package>.py`
  and `tests/api/<package>/`; routers are discovered, never registered by editing a shared
  file. The orchestrator regenerates `docs/openapi.json` at each merge that adds routes.
- **Screens.** After T49, every screen task owns `frontend/src/features/<area>/` and
  `frontend/e2e/<area>/` and adds routes and menu entries through the shell's feature
  registration without editing a shared file.
- **Kernel.** `src/cyberrange/domain/` changes only through a task written for that purpose
  (T38, T39, later kernel tasks), dispatched when no other task is in flight — never as a
  side effect of a feature task.
- **Dependencies.** Tasks never add dependencies (Python or npm). The orchestrator adds an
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

