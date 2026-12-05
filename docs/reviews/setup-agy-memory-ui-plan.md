# Review setup-agy-memory-ui-plan — Antigravity memory, full-platform UI/UX plan, test portability, and T49 dependencies (round 1)

Branch `task/setup-agy-memory-ui-plan`, head `761f587`, against `claude/cyber-range-mvp` (`d06cac5`).

## Gates (run by the reviewer)

| Gate | Result |
|---|---|
| `ruff check .` | pass (`All checks passed!`) |
| `ruff format --check .` | pass (`741 files already formatted`) |
| `PYTHONPATH=src python -m pytest -v tests/domain/test_input_limits.py tests/iac/test_live_fake.py tests/web/` | 57 passed, 0 failed |
| `cd frontend && npm run lint` | pass |
| `cd frontend && npm run typecheck` | pass |
| `cd frontend && npm test` | pass (3 files, 27/27 tests) |
| `cd frontend && npx vite build` | pass (`built in 457ms`; verified `axe-core` absent from production bundle) |

Files touched (`13 files changed, 579 insertions(+), 117 deletions(-)`) stay strictly within the foundation setup assignment (`CLAUDE.md`, `GEMINI.md`, `docs/process.md`, `.claude/agents/{worker,reviewer}.md`, `.agents/agents/{worker,reviewer}.md`, `docs/plan/amendments.md`, `docs/tasks/BACKLOG.md`, `frontend/package.json`, `frontend/package-lock.json`, `tests/domain/test_input_limits.py`, `tests/iac/test_live_fake.py`). `src/` is completely untouched.

## Deliverables & Acceptance Criteria

| # | Deliverable / Criterion | Evidence | Verdict |
|---|---|---|---|
| 1 | Project memory & Gemini 4 agent descriptions (`CLAUDE.md`, `GEMINI.md` < 20 KB, `docs/process.md`, `.claude/agents/*`, `.agents/agents/*`) | `GEMINI.md` is `12,244` bytes (< 20 KB) with valid workspace rule frontmatter, vocabulary, layout, local toolchain commands, conventions, all 16 safety invariants, and Antigravity swarm workflow on `agy/cyber-range-mvp`. `docs/process.md` sets Coordinator = `gemini-4-neon-high`, Worker = `gemini-4-carbon-high`, Reviewer = `gemini-4-carbon-high`, `workspace:"share"` worktrees, and `--no-ff` merges into `agy/cyber-range-mvp`. Verified `.claude/agents/{worker,reviewer}.md` and `.agents/agents/{worker,reviewer}.md` bodies are byte-for-byte identical (`1106` and `1229` bytes) with valid Antigravity frontmatter (`name`, `description`, `subagent: true`, `mainAgent: false`, `tools`). | met |
| 2 | Full-platform UI/UX plan (`docs/plan/amendments.md` A3 + `docs/tasks/BACKLOG.md` Revision 2 & `T67`) | Amendment A3 covers all 8 platform areas (`T49` shell & kit, `T64` live dashboard, `T60` scenarios + templates gallery + instances/VPN, `T54`/`T61` visual designer + in-canvas launch/executions, `T62` knowledge center, `T63` administration suite, `T67` evaluation & POC operations UI). `BACKLOG.md` records `agy/cyber-range-mvp`, updates `D6`/`D8`/`M4`/`TR-3`, updates `T49`, `T54`, `T60`–`T64`, `T66`, and specifies `T67` (`Depends: T49`, `Owns: frontend/src/features/operations/, frontend/e2e/operations/`) while keeping evaluation backend packages frozen. | met |
| 3 | macOS + Python 3.15 test portability (`tests/domain/test_input_limits.py`, `tests/iac/test_live_fake.py`) without weakening safety checks | `test_deep_nesting_is_structured` accepts `{"document_too_deep", "json_syntax"}` for C-scanner `JSONDecodeError`, tests 2000-deep balanced JSON via `Topology.from_json`, and proves `RecursionError -> document_too_deep` via `json.scanner.py_make_scanner`. `test_live_fake.py` `alive(pid)` uses `/proc/{pid}/stat` when `/proc` exists and `os.kill(pid, 0)` on macOS/POSIX (making timeout process-group kill assertions active on macOS instead of trivially `False`), and allows macOS CoreFoundation `__CF_USER_TEXT_ENCODING` on `darwin` only in the test while `src/cyberrange/iac/worker.py` stays untouched and strict. | met |
| 4 | Approved front-end dependencies for `T49` (`vue-router` v4 MIT, `@axe-core/playwright` v4 MPL-2.0) | Verified in `frontend/package.json` and `frontend/package-lock.json`: `vue-router` `4.6.5` (`MIT`, `dev=false`) and `@axe-core/playwright` `4.14.1` (`MPL-2.0`, `dev=true`), recorded with name, version, licence, and reason under `T49` in `docs/tasks/BACKLOG.md`. Verified `src/cyberrange/web/static/` contains zero `axe-core` code. | met |

## Safety invariants

- Invariants 1–16 are preserved verbatim in both `CLAUDE.md` and `GEMINI.md`, and reinforced across Amendment A3 and `T49`/`T54`/`T60`–`T64`/`T67` (single-origin self-only CSP, write-only `secret://` references, XSS-safe Markdown, untrusted upload size pre-checks and no server URL fetching, non-escalation in RBAC/admin, strict tenant scoping, no silent fallback in stimulus resolution, and hash-verified `EvidenceValidity` display).
- Kernel input limits (`src/cyberrange/domain/`) and IaC worker process isolation/env scrubbing (`src/cyberrange/iac/worker.py`) were not weakened or modified.

## Findings

None (`0` blocking, `0` nits).

VERDICT: APPROVED
