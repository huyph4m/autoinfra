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
