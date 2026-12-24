# AutoInfra — Phase 1 Discovery & UX Audit

## 0. Front matter

**Contents:** 0 Front matter · 1 Current frontend inventory · 2 Current application architecture · 3 Existing user journeys · 4 UX findings · 5 Proposed information architecture · 6 Proposed navigation structure · 7 Complete screen inventory · 8 Reusable component inventory · 9 Recommended design system · 10 Prioritized redesign roadmap · Appendices A–D

| Field | Value |
|---|---|
| Document | `design/UX-AUDIT.md` |
| Date | 2026-12-24 |
| Status | **Phase 1 approved; Direction C approved for implementation 2026-12-24** |
| Repository state | branch `feat/ui-redesign` @ `f55090a` ("update custom node") |
| Scope | The Vue 3 SPA in `frontend/` (shell, 10 feature modules, 45 routes), how it uses the backend `/api/v1` surface (`src/cyberrange`), the product docs (`docs/`), the deployed build, and `design/autoinfra.pen` |
| Out of scope (this phase) | Any change to application source, backend, API contracts, routes or dependencies |
| Audience | Product owner, engineering leads, Phase 2 designer |

### 0.1 Sources and method

| Source | Method | Coverage |
|---|---|---|
| Frontend code review | Static reading of `frontend/` (136 `.vue` SFCs / 53,319 lines, 108 `.ts` files, 4 global stylesheets), registry/router/auth/API client, every feature view, designer store and canvas | All 45 route records, 36 routed view components, 24 shell/kit components |
| Documentation review | `README.md`, `CLAUDE.md`, `docs/plan/implementation-plan.md`, `docs/plan/amendments.md` (A1–A4), `docs/tasks/BACKLOG.md` (T01–T86), `docs/domain.md`, `docs/evidence-format.md`, `docs/acceptance.md`, 14 runbooks, UI task reviews | Personas, glossary, lifecycles, binding UX rules, backlog status |
| Backend route mapping | Routes enumerated via `cyberrange.api.routers.discover_routers()` (import only), permission marks read from dependency trees, cross-checked against `docs/openapi.json`, then matched to every frontend call site | 273 HTTP routes + 3 SSE streams, RBAC catalog (60 permissions), all domain enums |
| Live walkthrough | Read-only Playwright (Chromium) session against the deployed build, signed in as the bootstrap platform administrator with one real vCenter connected for monitoring; 1280×800, 1440×900, 1920×1080; light and dark themes; nothing saved, approved, polled or deleted | 25 screens, 4 journeys, keyboard and contrast spot checks, 89 screenshots |
| Pencil inspection | `design/autoinfra.pen` opened via Pencil MCP | Format version 2.28; one empty page ("Page 1"); no nodes, components, variables/tokens or comments. **Phase 2 starts from a blank canvas.** |
| Verification | The most severe claims and every disagreement between inputs were re-checked against the source (file:line cited); see §0.3 | 25+ spot checks |

Screenshot file names (e.g. `48-dashboard-double-scroll-shell-shift-light.png`) refer to the Phase 1 audit screenshot set (89 PNGs), indexed in Appendix A. File paths are relative to `frontend/src/` unless they start with `src/cyberrange/`, `docs/` or `frontend/`.

### 0.2 Executive summary

1. **The core value chain is broken into islands.** Design → approve → launch → test → evidence → teardown spans 8 screens in 3 rail sections. Ranges have no links to test cases, runs or evidence (0 references either way), so users copy `res_…`/`run_…` IDs into free-text fields (UX-002, Critical).
2. **The shell itself is unstable on data-heavy pages.** Screen-reader-only chart tables escape the scroll container; the rail and header scroll off-screen and a permanent horizontal scrollbar appears (UX-001, Critical).
3. **Governance has no front door.** Approvals live on 7 different surfaces with no inbox or notification; POC charters cannot be rejected in the UI; reservation approval has no UI at all, so `controlled_validation` and `live_fire_poc` launches dead-end (UX-003, UX-004, UX-018).
4. **Status is not trustworthy.** The same vCenter is "OK", "Pending first poll" and "Down · not_configured · 10000 failures" on three screens, and real vCenter data is labelled "Simulated" — a breach of the simulated-vs-real disclosure rule (UX-005, UX-006).
5. **Action hierarchy is inverted.** The brand primary `#c73724` and danger `#c42830` are 1.08:1 apart; filled red Delete/Deprecate/Disable buttons appear on every row (UX-007).
6. **Accessibility debt clusters in overlays and the designer:** no focus trap, Esc closes stacked layers, Tab is hijacked on the canvas, designer dialogs skip focus management, 24 of 33 IPAM labels are unassociated, and dark-theme native selects render at ≈1.1:1 (UX-008…UX-012).
7. **The designer mixes authoring and operating** under a double header with ≈19 controls that collapse to unlabeled icons at 1440 px; properties open only on double-click (UX-013, UX-023, UX-024).
8. **Everything important exists twice:** 3 launch dialogs, 2 template galleries, 2 revision/diff views, 2 lifecycle bars, 2 modal/toast/icon systems, forked dashboard/virtualization widgets; 4 token layers and 1,328 inline styles (UX-016, UX-027, UX-028, UX-044).
9. **38 backend routes are unused (+9 helper-only).** The valuable gaps are reservations, range administration/reconcile, platform drill-down, charter rejection and reservation-level access grants (Appendix B).
10. **Redesign thesis:** one object model — *Scenario → Range → Run → Evidence* — presented as object pages with tabs (vCenter), inside a quiet keyboard-first shell with ⌘K and an approvals inbox (Linear), a canvas with outline, docked inspector and an explicit Live mode (n8n + Figma), and time-ranged operational panels (Grafana), on a new semantic token system with a non-red accent, dark/light parity and two densities.
11. **No contract breaks are needed.** All 45 existing routes stay valid, all 1,888 `data-testid` hooks are preserved, new screens compose existing endpoints, and nothing requires a new dependency.
12. **Decisions needed before Phase 2** (§10.8): an amendment to the A3/A4 rail rules, accent colour, font, the user-facing name for instance/range, and scope of the undocumented features (custom nodes incl. AI agent, Core IPAM, stage monitoring).

### 0.3 Reconciled figures (inputs that disagreed, re-verified in the repo)

| Topic | Input figures | Verified figure | Evidence |
|---|---|---|---|
| Routes vs navigation | 45 routes; 18 vs 19 rail items | **45 route records** (36 routed view components incl. 1 placeholder); **18 rail items** for a user holding every permission | Unique `path:` in `features/*/register.ts` + `shell/router.ts`; `shell/registry.ts:195-218` expands `navItems` (feature labels "Administration"/"Evaluation & POC" are not rail items) |
| Inline styles | 1,303 vs 1,328 | **1,303 static `style="…"` + 25 bound `:style` = 1,328**, in 97 of 136 SFCs | grep over `*.vue` |
| Raw tables | 33 tables in 23 files | **31 `<table>` in 21 feature files** (+3 accessible-fallback tables in chart kit, +1 inside `DataTable`) | grep `<table[ >]` |
| `data-testid` | 1,888 | **1,888 in `.vue`** (1,935 incl. `.ts`); e2e references ≈2,522 | grep |
| Settings directory | ≈32 vs 33 links | **33 links in 6 sections, 9 into `/admin/*`** | `features/settings/directory.ts` |
| Designer unsaved-work guard | "guard exists" vs "no guard" (live F-07) | `beforeunload` guard **exists** when dirty (`designer/DesignerView.vue:139-144, 182`); template load sets dirty (`designer/state/designer.ts:1304`). **No route-leave guard, no autosave.** The live loss-on-reload is unconfirmed (likely a tooling dialog auto-dismiss) | code |
| Runs "New run" | modal exists vs no button | Button exists but is **hidden unless `canCreateRun`** (`operations/views/RunsListView.vue:259-268`); `run.create` is conditional and `platform_admin` does not hold it, so the admin saw no action and no explanation | code + `26-evaluation-runs-light.png` |
| Resolve-plan dialog | picker or typed ID vs free text only | Picker renders **only when held reservations exist** (`operations/views/TestCasesView.vue:740-755`); a free-text "Reservation ID *" is always present and required (`:757-768`) | code + `31-resolve-plan-dialog-light.png` |
| Landing after sign-in | `/` → `/dashboard` vs observed `/welcome` | The `/` redirect evaluates permissions inside the route record (`shell/router.ts:58-70`), which vue-router resolves before the guard's `auth.initialize()`; an unauthenticated hit resolves to `/welcome` and sign-in returns there. Mechanism inferred; behaviour observed live | code + `01-welcome-light.png` |
| API usage | 237 call rows (FE) vs 226 used + 9 helper-only of 273 (BE) | Consistent: the FE count includes 3 SSE paths and duplicate parameter spellings (≈230 distinct). Not re-counted | method note |
| `PUT /api/v1/secrets` | "broken path" | **No backend route** (absent from routers and `docs/openapi.json`). Currently **latent**: `src/cyberrange/platform_settings/service.py:1354` hard-codes `encrypted_secret_store_available=False`, so the wizard never renders the "New credential" mode | code |
| Unassociated form labels | 24 in IPAM + 2 in Roles + 1 in POC | **24 in `IpamWorkspacePanel.vue`** (33 labels: 7 use `for`, 2 wrap a checkbox); the Roles (`RolesView.vue:812`) and POC (`PocView.vue:649`) labels **are** associated in both `v-if`/`v-else` branches | code |
| Font sizes / z-index | 17 / 14 | **17** distinct px sizes; z-index values **{4, 5, 12, 15, 18, 19, 20, 25, 30, 50, 80, 90, 120, 200}** | grep |

### 0.4 Legend

**Severity**

| Severity | Definition |
|---|---|
| **Critical** | Breaks the shell or the product's core journey for most users; no reasonable workaround in the UI |
| **High** | Blocks or seriously misleads a primary task, breaches a binding project rule (A3/A4, invariants), or fails WCAG 2.2 AA on a common path |
| **Medium** | Material friction, inconsistency or a11y issue with a workaround; or a valuable capability missing from the UI |
| **Low** | Polish, copy, minor inconsistency |

**Capability tags** (used in the IA, screen inventory and roadmap)

| Tag | Meaning |
|---|---|
| **[EXISTING]** | Implemented in the current frontend; the redesign re-presents it without losing behaviour |
| **[BACKEND-ONLY]** | The backend route/capability exists (in `docs/openapi.json`) but no frontend uses it; adding UI needs **no** backend change |
| **[PLANNED]** | Documented as planned/gated (e.g. T65 SSO, T72 credential store) or needs a backend addition; designed as a placeholder only |
| **[NEW]** | A new design recommendation composed from existing APIs (client-side), e.g. approvals inbox, command palette, jobs tray |

---

## 1. Current frontend inventory

### 1.1 Stack and dependencies

| Kind | Package | Version | Role / note |
|---|---|---|---|
| Runtime | `vue` | 3.5.46 | Composition API, `<script setup lang="ts">` everywhere |
| Runtime | `vue-router` | 4.6.5 | HTML5 history; feature routes auto-registered |
| Runtime | `@vue-flow/core` (+ `background`, `controls`, `minimap`) | 1.48.2 | Topology canvas; Vue Flow CSS imported globally (`main.ts:2-5`) |
| Runtime | `yaml` | 2.9.1 | Designer import/export only |
| Dev | `vite` 8.4, `@vitejs/plugin-vue` 6, `typescript` 6, `vue-tsc` 3 | — | `build = vue-tsc --noEmit && vite build` → `src/cyberrange/web/static/` |
| Dev | `vitest` 5 (node env), `@playwright/test` 1.63, `@axe-core/playwright` 4.14 | — | Unit, E2E, WCAG checks |
| Dev | `eslint` 10 + `eslint-plugin-vue` + `typescript-eslint` | — | No Prettier/stylelint |
| **Absent** | Pinia, UI kit, CSS framework, axios, charting, icon package, i18n library, date library, Storybook, `@vue/test-utils` | — | Everything is hand-built |

**Hard constraints for the redesign.** (a) `scripts/licensePlugin.ts` fails the build unless every bundled package is listed in `LICENSES.json` with MIT/ISC/BSD/Apache-2.0/0BSD; (b) CSP from `src/cyberrange/web/designer.py` is `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data: blob:; connect-src 'self'` — no CDN fonts, icons or scripts; (c) Revision 3 conventions forbid new npm dependencies. Everything in this document is buildable in-house with Vue 3 + CSS.

### 1.2 Feature modules

| Module | Non-test files | Screens | Largest file (lines) | Notes |
|---|---|---|---|---|
| `shell/` | ≈40 | Sign-in, Welcome, Forbidden, Not found | `styles/shell.css` (1,126) | Registry, router, auth store, API client, live stream, 13 components + 11 kit components |
| `dashboard/` | 11 | Operations Dashboard | `DashboardView.vue` (1,576; 698 lines of **unscoped** CSS) | Forked capacity/VM widgets and SSE client |
| `virtualization/` | 18 | Virtualization (3 tabs, IPAM sub-tabs) | `IpamWorkspacePanel.vue` (1,569), `VirtualizationView.vue` (1,472; 810 lines unscoped CSS) | Core IPAM is post-T86, undocumented |
| `scenarios/` | 11 | Scenarios list, Templates gallery, Scenario detail | `ScenarioDetailView.vue` (1,173) | Hosts custom-node creator/inspector drawers |
| `designer/` | 33 | Designer (3 route shapes) | `state/designer.ts` (2,352, module singleton) | Own toasts, icons, modals, top bar, `designer.css` (968) |
| `instances/` | 9 | Instances list, Instance detail | `InstanceDetailView.vue` (1,920) | Only cross-feature import (`→ scenarios/utils`) |
| `knowledge/` | 44 | Library, Entry (reader/editor) | `KnowledgeEntryView.vue` (1,697) | Pluggable "kinds" (scenario, blog, presentation, video demo) |
| `operations/` | 10 | Test cases, Runs, Run console, Evidence, POC list, POC charter | `PocCharterDetailView.vue` (2,478 — largest file) | No `components/` folder |
| `admin/` | 13 | Users, Roles, Connections, Integration health, Node definitions, VPN sessions, Audit, Accept invitation | `RolesView.vue` (1,325) | `AdminSubnav` duplicates rail |
| `settings/` | 21 | Settings home/page, checklist, environment, file types, Virtualization platforms, Add-platform wizard | `AddVirtualizationPlatformWizardView.vue` (1,828) | Backend-driven settings catalog |

### 1.3 Screens, components, tests, tokens

- **Screens:** 45 route records render 36 view components (32 feature + 4 shell); grouped as 32 user-facing screens (§7 maps every one).
- **Components:** 136 SFCs; shell `components/` (13) and `kit/` (11). Adoption is uneven: `StatusBadge` in 70 files, `DataTable` in only 17 while 21 files hand-roll 31 tables; kit `Tabs` used by 2 files while 6 files hand-roll `role="tablist"`; `Sparkline` is unused.
- **Tests:** 24 Vitest files (≈184 cases, node environment, logic only); 22 Playwright specs (≈77 tests, 1 worker, 1440×900), axe WCAG 2.0/2.1 A+AA in 20 specs, dark theme in ≈10; selectors are overwhelmingly `data-testid`, plus ≈49 class locators (designer `.node-card`, `.edge-chip`, `.sticky`). No visual-regression baselines.
- **Tokens:** `--cr-*` colour/radius/shadow tokens with light and dark values (`shell/styles/shell.css:7-120`); legacy designer tokens (`styles.css:3-27`, coral `--accent:#ff6d5a`); re-mapping in `designer.css`; `knowledge.css`. **No** spacing, type, z-index, motion or breakpoint tokens. `--cr-accent`/`--cr-accent-soft` are referenced but undefined (`scenarios/components/CustomNodeCreatorDrawer.vue:851-852`, `scenarios/views/TemplatesGalleryView.vue:862-863`). Declared font `Inter` (`styles.css:25`) is not shipped.

### 1.4 Key metrics

| Metric | Value | Comment |
|---|---|---|
| `.vue` files / lines | 136 / 53,319 | 33 files > 500 lines, 15 > 1,000 |
| `.ts` files (non-test) / lines | 108 / ≈25,191 | ≈4,000 lines of hand-written API types, duplicated across features |
| Largest components | `PocCharterDetailView` 2,478 · `designer.ts` 2,352 · `InstanceDetailView` 1,920 · `AddVirtualizationPlatformWizardView` 1,828 · `KnowledgeEntryView` 1,697 · `DashboardView` 1,576 · `IpamWorkspacePanel` 1,569 · `VirtualizationView` 1,472 | Logic, data, layout and inline styles co-located |
| Inline styles | 1,328 (1,303 static + 25 bound) in 97 SFCs | Top: `PocCharterDetailView` 107, `InstanceDetailView` 75, `TestCasesView` 62, `RunDetailView` 56 |
| Global CSS | `styles.css` 243 · `shell.css` 1,126 · `designer.css` 968 · `knowledge.css` 589 | `styles.css` styles bare `label`, `input`, `select`, `textarea` app-wide (`:161-163`) |
| Distinct font sizes | 17 (10.5 → 28 px) | 12.5 px (173×), 12 px (159×), 13 px (124×) dominate |
| Distinct z-index values | 14 | Two modal/toast stacks: legacy 50/80, shell 90/120 |
| Radii | tokens 53× vs literals (8 px 59×, 999 px 51×, …) | 3 radius tokens, ≥12 literal values |
| `@media` rules / `prefers-reduced-motion` | 16 / 0 | Effectively no responsive or motion adaptation |
| `data-testid` attributes | 1,888 | The redesign's safety net — must be preserved |
| Rail items / route records | 18 / 45 | Plus a 7-tab admin sub-nav and a 33-link settings directory |
| API calls | 226 of 273 routes used; 9 helper-only; 38 unused; 1 call to a missing route | Appendix B |
| Live mechanisms | 4 (shared `useLiveStream`, 2 forked fetch-SSE clients, designer `setInterval` 5 s, Instance detail SSE + poll) | Inconsistent "live" indicators |

---

## 2. Current application architecture

### 2.1 Overview

```mermaid
flowchart LR
  main["main.ts bootstrap"] --> reg["Feature registry"]
  main --> router["Router + guard"]
  reg --> feats["10 feature modules"]
  router --> shell["ShellLayout: rail + top bar"]
  shell --> views["Feature views"]
  views --> kit["Shell components + kit"]
  views --> api["apiClient fetch"]
  views --> live["useLiveStream / usePolling"]
  dstore["Designer store singleton"] --> api
  auth["authStore: session, tenant, RBAC"] --> router
  auth --> api
  api --> be["FastAPI /api/v1 (273 routes)"]
  live --> be
  css["Global CSS: styles, shell, designer"] --> shell
```

| Concern | Current design | Evidence |
|---|---|---|
| Feature registration | `features/*/register.ts` discovered by `import.meta.glob`; `defineFeature()` declares routes, nav items, permissions; nested plug-in registries for knowledge kinds and settings virtualization slot | `shell/registry.ts:178-185`; `knowledge/kinds/registry.ts:282` |
| Navigation model | Closed `NavGroup` union (overview, workspace, knowledge, operations, admin); order hard-coded in 3 places; `badge` and `children` supported but unused | `shell/registry.ts:3`, `:265` |
| Routing & guards | Built-ins + feature routes + 404; `beforeEach` awaits `auth.initialize()`, honours `meta.public`, then checks `requiredPermissions` (`all`/`any`) → `/forbidden`; 401 anywhere → `/sign-in?redirect=…&expired=1` | `shell/router.ts:107-167` |
| Gating granularity | Routes gate on permissions only; 90 in-view call sites use `hasRole`/`isPlatformAdmin`; conditional permissions (`range.connect`, `run.create`, …) are kept separately and need conditional-aware helpers | `shell/auth/store.ts`; `instances/utils.ts:150` |
| State | No store library. Module singletons (auth, theme, toasts, confirm, i18n, designer ≈50 refs), per-feature composables (dashboard, virtualization), local refs in large views, web storage (tenant, theme, POC charter IDs) | `designer/state/designer.ts:132-205` |
| Tenant switching | `setActiveTenant()` refreshes the session but broadcasts nothing; dashboard, virtualization, knowledge and admin views refetch; scenarios, instances, operations, designer and settings do not (runtime effect unverified) | `shell/auth/store.ts` |
| API layer | One `fetch` wrapper: `/api/v1`, cookie session, `X-CSRF-Token`, `X-Cyberrange-Tenant`, `Idempotency-Key`, RFC 7807 → `ApiError(status, code, …)`; no caching, de-duplication or cancellation; per-feature typed modules re-declare the same resources 2–4 times | `shell/api/client.ts` |
| Live streams | 3 SSE streams (dashboard, virtualization, instance) + `GET /jobs/{id}` polling; dashboard/virtualization use forked fetch-based EventSource clients to send the tenant header; observed ≈1 request/s reconnect cadence | `shell/api/liveStream.ts`; `dashboard/sseClient.ts`; live-ui §5 |
| Theming | `html[data-theme]` light/dark (default light, `localStorage['cyberrange.theme']`); no `prefers-color-scheme`, no `color-scheme` | `shell/composables/theme.ts` |
| Styling | Global `cr-*` system + legacy unprefixed designer classes + two unscoped feature stylesheets + 1,328 inline styles | §1.4 |
| Build & delivery | Vite → `src/cyberrange/web/static`; served by FastAPI at `/` and `/designer` with SPA fallback and strict CSP; licence-allowlist build plugin | `src/cyberrange/web/designer.py:25-55` |

### 2.2 Architectural risks for the redesign

| # | Risk | Impact on redesign | Mitigation |
|---|---|---|---|
| R1 | God components (15 SFCs > 1,000 lines; operations has no components folder) | Restyling touches logic; regressions likely | Extract presentational sub-components and composables per screen *before* restyling; keep the view as the data owner |
| R2 | Layout and typography live in 1,328 inline styles | Token changes do not reach most layout | Introduce layout/text utility classes; replace inline styles screen-by-screen as each is redesigned |
| R3 | Two design systems + global element selectors (`label`, `input`, `select`, `textarea` in `styles.css:161-163`) | Any new form styling fights legacy rules; dark theme breaks native controls | Scope legacy rules under `.designer-root`; single control styling in the new kit |
| R4 | Two overlay/toast/icon stacks (designer vs shell) | Inconsistent focus, z-order, behaviour | One overlay manager, one toast host, one icon set |
| R5 | Unscoped feature CSS (dashboard 698 lines, virtualization 810 lines) | Order-dependent leakage across routes | Convert to scoped styles or `cr-dash-*`-namespaced modules during P2 |
| R6 | IA encoded in several files (`NavGroup` union, 3 ordering lists, `navSpecs.ts`, `AdminSubnav`, settings directory) | A rail change edits many files; risk of drift | Centralise nav config in the shell (one ordered spec with groups, permissions, aliases) |
| R7 | Designer store is a global singleton mixing editing, catalog, review, launch and live telemetry | Splitting Edit/Live modes needs care; persists across routes | Keep the store; introduce a mode flag and selectors; do not fork state |
| R8 | Strong DOM test contract (1,888 testids; ≈49 class locators) and axe in 20 specs | Markup and contrast changes can turn the suite red | Preserve every testid and the designer classes; run axe in both themes per phase |
| R9 | CSP + licence gate + no-new-deps | No web fonts/icon packs/UI libraries | System font stack, original inline SVG icons, in-house components |
| R10 | Duplicated API types/formatters/SSE clients | UI unification needs shared view-models | Shared formatters and status maps in `shell/` (no API change) |
| R11 | No breadcrumbs, `document.title` static, partial i18n | New shell features need route metadata | Extend `RouteMeta` (title, breadcrumb resolver, area) — additive |

---

## 3. Existing user journeys

Click counts are minimums on the happy path, counted from the code paths and the live walkthrough. ⛔ marks a broken link or dead end; ⚠ marks significant friction. Screen names are current names.

### J1 — Core journey: design → approve → reserve/launch → run → evidence → teardown

Actors: author (trainer/scenario author), scenario approver (`topology.approve`), run approvers (`run.approve`, ≥1 role per manifest), operator.

1. **Sign in** → lands on `/welcome` (module-card page that repeats the rail), not the Dashboard ⚠ (UX-030). *1 screen.*
2. **Start a topology** — Rail › Designer → Templates (icon-only button at ≤1440 px) → pick template → fill variables → *Load template* (4 clicks). Alternative path: Rail › Scenarios › *Create from Template* → Templates Gallery → *Inspect & Instantiate* → *Preview Topology* → *Create Draft Scenario* → *Open in Designer* (6 clicks) ⚠ two galleries with different buttons (UX-026).
3. **Edit** — add nodes (N/Tab palette), connect by drag or `C`, double-click to inspect, set parameters (n clicks). Properties open only on double-click or Enter ⚠ (UX-024).
4. **Validate** (1) → Problems drawer → click a problem → fix.
5. **Save draft** (1, Ctrl/Cmd+S).
6. **Submit for review** (1). No hint where or by whom it will be reviewed ⚠.
7. **Approve (second person)** — approver has no inbox or notification ⛔ (UX-004); must open Scenarios › scenario › *Approve Revision* (decision modal) or Designer › Revisions › *Approve* (3–4 clicks).
8. **Launch / reserve** — author returns to the designer; *Launch* was disabled with a hover-only reason ⚠ (UX-022) → LaunchDialog (title, window presets or start/end, target connection/site, variables) → *Launch* (3 clicks). The reservation is created implicitly. Only `standard_training` auto-approves; `controlled_validation`/`live_fire_poc` launches are refused with `required_approver_roles` and **no UI can approve the reservation** ⛔ (UX-003).
9. **Watch provisioning** — in the designer execution bar, or Rail › Instances › row › Instance detail (2–3 clicks) → stage pipeline, component monitor, timeline.
10. **Get access** — Instance detail › Access › *Request VPN Access* → *Download VPN Config* (2).
11. **Choose a test case** — Rail › Test Cases (new section) → *Inspect* → *Resolve Plan Against Range…* → pick a held reservation if one is listed, otherwise **type `res_…`** ⛔ (no link from the instance; UX-002) → *Preview Stimulus Plan* (4–5).
12. **Create the run** — *Create Run from Plan* → Runs page with `?planId=` → New-run modal: range ID typed or selected, seed → *Request Draft Run* (3). Users without conditional `run.create` see no button and no reason ⚠ (UX-045).
13. **Approve the run (second person, possibly several roles)** — Run console › choose approver role › *Approve* (2 per approver); no inbox ⛔.
14. **Start and watch** — *Start Run* (1) → phase timeline and monitors (polling).
15. **Evidence** — *Inspect Evidence & Scorecard* (1) → validity, manifest, expected-vs-observed → *Download verifiable ZIP* (1). From the Evidence list, a **typed run ID** is required ⛔ (`operations/views/EvidenceView.vue:296-311`).
16. **Tear down** — navigate back manually: Rail › Instances › instance › *Tear Down* › confirm (4) ⛔ no teardown or "back to range" from the run end-state.

**Totals:** 16 stages · 8 distinct screens · ≈40–45 clicks · 2 typed IDs · ≥3 identities · 3 rail sections. The terms *scenario, instance, range, reservation* are all shown; none is explained, and the Dashboard's "Reservations →" link opens `/instances` (`dashboard/components/DashboardKpiGrid.vue:381-386`).

### J2 — Virtualization monitoring and IPAM

1. Rail › Virtualization (1). Every panel header says **"Simulated"** although the data is real vCenter data ⚠ (UX-006).
2. Choose platform and time range (2). *Poll now* (a write action, red primary) sits among read-only filters ⚠ (UX-049).
3. Scroll ≈4 screen heights (page ≈5,650 px) to reach the VM table, which scrolls horizontally and clips the storage column ⚠ (UX-031, UX-015).
4. Tab › *Virtual Networks* (1) — clear, dense tables (good).
5. Tab › *IPAM & User IP Ranges* (1) → sub-tab (1) → *+ Subnet / User Range* (1) → form whose labels are not associated with inputs ⚠ (UX-012) → Save (1). Tab state is not in the URL.
6. Platform configuration lives elsewhere: Rail › Settings › *Virtualization platforms* (2–3).
7. Platform health lives in a third place: Rail › Integration Health (1) → the same vCenter is "Down · not_configured" ⛔ (UX-005); Setup checklist says "Pending first poll".
8. Platform drill-down (clusters, hosts, datastores) does not exist; a datastores list does not exist ⛔ [BACKEND-ONLY] (UX-041). The per-user IP range list exists in the API but not in the UI.

**Totals:** 3 places for one platform; 6–9 clicks; 2 contradictory statuses.

### J3 — Custom nodes and node definitions

1. Rail › Scenarios › *Templates Gallery* tab › *Node Templates & Custom Nodes* tab (3). Users look under Designer or Node Definitions first ⚠ (UX-026).
2. *+ Create Custom Node* → modal/drawer ≈1,535 px tall (UX-036): node and VM baseline (12 fields) → in-OS customization (*Pre-Script* / *AI Agent* / *None*) → interpreter + script → *Validate & Screen* → 10 configuration sections → health checks → "Submit immediately for security review" → *Create* (≥6 clicks).
3. *Inspect* → *Simulate run* → *Submit for Review* (3).
4. Approver (`definition.approve`, never the author): Admin › Node Definitions › *Inspect* › *Approve*, or via the custom-node inspector (3); no inbox ⛔.
5. Use it: Designer › *Add node* palette › search (2) — nothing links the created definition to the designer ⚠.
6. Package path (platform/template owners): Admin › Node Definitions › *Upload / Register Package* (zip) → screening report → submit → non-author approves → *Deprecate*/*Export* later. Deprecate is a red primary button on every row ⚠ (UX-007).

**Totals:** 3 unconnected surfaces for one object type; ≈15 clicks; two approvers' paths.

### J4 — Knowledge Center

1. Rail › Knowledge Center (1) → kind tabs, card/table toggle, search + 6–7 filters + sort.
2. Open entry (1). Card shows the author as `usr_117a40b770f5ad5c91c0` and "No summary provided." ⚠ (UX-034).
3. Consume: *Use this scenario* (copy) → *Open copy in Designer* (2), **or** *Launch* → a third, different launch dialog (start + **duration**) ⚠ (UX-016) (2–3).
4. Author: *+ New ▾* (Scenario / Blog / Presentation / Video demo) (2) → scenario: 3-step publish wizard; other kinds: full-page workspace → *Save draft* → *Preview* → *Publish* (3–5) → *Share* (audience + right) (2).
5. Related entries cannot be edited; per-kind counts and server-side upload abort are not wired [BACKEND-ONLY] (UX-059).

**Totals:** 4–10 clicks; good kind plug-in model; weakest points are identity display and the separate launch dialog.

### J5 — POC, vendor access and VPN

POC charter (evaluator / POC lead, security + network approvers, vendor operator):

1. Rail › POC & Bake-offs › *New POC Charter* (2) → modal ≈2,500 px tall with CSV ID fields ("DUT Node IDs (CSV)", "Sponsor ID") ⚠ (UX-036) → *Create* (1).
2. Charter workspace, tab 1 *Charter & Dual Approval*: *Submit* → security approver *Approve* → network approver *Approve* (each must find the page ⛔ no inbox). **No Reject action** — only Approve or Revoke ⛔ [BACKEND-ONLY] (UX-018).
3. Tab 2 *Session & Stage Gates*: provision session → baseline attestation → observations (bypass test) → enforcement request → enforcement approve (`run.approve`) → enable → POC run (≥8 actions, order-sensitive).
4. Tab 3 *Bake-off*: candidates → prepare → compare (3+).
5. Tab 4 *Vendor JIT & Closeout*: record vendor member → request → approve → activate → revoke; then 6 ordered closeout steps → release (≥10).

**Totals:** 25+ actions and 44 buttons on one route (`operations/views/PocCharterDetailView.vue`), 4 tabs acting as a hidden wizard, reservation/bake-off IDs held in `sessionStorage` ⚠ (UX-014).

VPN access:
- Trainee: Rail › Instances › instance › Access › *Request VPN Access* → *Download config* or copy (3–4). There is no "My access" entry point ⚠.
- Admin: Rail › VPN Sessions › *Revoke* › confirm (3). Reservation-level grant list/revoke and session detail exist only in the API [BACKEND-ONLY].

### J6 — Administration: users, roles, tenants, quotas, settings

| Task | Current path | Clicks | Friction |
|---|---|---|---|
| Invite user | Admin › Users › *Invite User* → *Send* → copy one-time token from modal → "Done — I have copied the token" → share out-of-band → invitee opens `/accept-invitation`, pastes token | 6 + out-of-band | Token handoff is manual (UX-046); form labels centred with asterisk on its own line (UX-033) |
| Reset password | Users › *Reset* → confirm → copy token | 4 | Same handoff |
| Disable user | Users › *Disable* → confirm | 2 | The sole platform admin still shows an **enabled red Disable** button (UX-039) |
| Roles & assignments | Admin › Roles › tab › *Assign Role* or *New Custom Role* → editor | 3–5 | Effective-permissions inspector is good; tabs are hand-rolled (UX-019) |
| Tenant quotas | Settings › *Tenant quotas* → editor inside a setting row → *Save…* → *Confirm & save* | 4 | No tenant list or tenant screen at all ⛔; quotas buried in a settings row |
| Change a setting | Settings home (33 links) › page › edit › *Save…* › confirm (› restart banner) | 4–5 | Good before/after confirm; 9 of 33 links jump to `/admin/*` (UX-029) |
| Connections | Admin › Connections › *New* (schema form) → *Test* → *Rotate Secret* | 3–5 | 6 inline row actions incl. red Delete |
| Audit | Admin › Audit Log › 8-field filter form › *Apply* + separate instant search › *Export JSONL* | 3–4 | Two filter systems; unclear which one export respects (UX-033) |

The Users page is reachable four ways (rail, admin tab strip, Settings "Invite a user ↗", Welcome card).

### J7 — Approvals (all kinds)

| Decision | Where today | Permission | Separation of duties | Discoverability |
|---|---|---|---|---|
| Scenario revision | Scenario detail (decision modal) · Designer › Revisions | `topology.approve` | None enforced today (`topology.approve` alone suffices; planned) | ⛔ none |
| Node definition / custom node | Admin › Node definitions · Custom-node inspector | `definition.approve` | Never the author | ⛔ none |
| Run manifest | Run console (choose role) | `run.approve` (several roles) | Bound to manifest hash; different identity | ⛔ none |
| POC charter | Charter workspace tab 1 | `poc.charter_approve` (security + network) | Not the author; **no reject UI** | ⛔ none |
| Enforcement enable | Charter workspace tab 2 | `run.approve` | Bound to named hash | ⛔ none |
| Vendor grant | Charter workspace tab 4 | `poc.charter_approve` | Not the requester | ⛔ none |
| Reservation | **No UI** | `reservation.approve` | — | ⛔ [BACKEND-ONLY] |
| Quarantine lift (decision with reason) | Run console | `access.quarantine.lift` | Not the owning trainer or the stopper | ⛔ none |

An approver's path is always: learn out-of-band that something is waiting → navigate to the right area → find the object → decide (3–5 clicks each). The dashboard shows counts only. Approvals inbox = highest-leverage new screen (S-07).

---

## 4. UX findings

Findings from the four Phase 1 inputs were merged and de-duplicated (e.g. live F-04 + code #1 → UX-002; live F-15 + F-17 + global label CSS → UX-033). Every row cites code (file:line, relative to `frontend/src/` unless prefixed) and/or a screenshot. Ordered by severity, then by area.

### 4.1 Master findings table

| ID | Title | Category | Severity | Evidence | Affected screens | Recommendation |
|---|---|---|---|---|---|---|
| UX-001 | Shell escapes the viewport: rail and header scroll away, permanent horizontal scrollbar | Correctness/bugs | **Critical** | `.cr-shell` uses `width:100vw; height:100vh` with no positioned ancestor (`shell/styles/shell.css:149-155`); `.cr-workspace-main` scrolls but is not `position:relative` (`:379-386`); `.cr-sr-only` is `position:absolute` (`:1030-1038`), so chart fallback tables stretch the document to ≈3,750 px · `48-dashboard-double-scroll-shell-shift-light.png`, `02-dashboard-light.png` | Dashboard, Virtualization, any page with charts | Grid shell with `inset:0`/`100%` (not `100vw`), `position:relative` + `contain:layout` on the scroll container, `overflow:clip` on the document; regression test for "no window scroll" at 1280/1440/1920 |
| UX-002 | Core journey broken between Ranges and Test/Run/Evidence; IDs typed by hand | Navigation complexity | **Critical** | 0 links to `/operations` in `instances/views/InstanceDetailView.vue`; 0 links to `/instances` in `RunDetailView`, `RunsListView`, `EvidenceView`; free-text required "Reservation ID" (`operations/views/TestCasesView.vue:757-768`); typed run ID (`EvidenceView.vue:296-311`) · `31-resolve-plan-dialog-light.png`, `27-evidence-scorecards-light.png` | Instance detail, Test cases, Runs, Run console, Evidence | Range workspace with *Runs & evidence* tab; "Resolve against this range" and "New run" launched from the range; entity pickers (search by name/state) instead of ID fields; typed object links (scenario ↔ range ↔ run ↔ evidence) everywhere |
| UX-003 | Restricted-class launches dead-end: no UI to approve reservations | Correctness/bugs | High | Only `standard_training` auto-approves (`src/cyberrange/policy/default_bundle.yaml:220`); refusal carries `required_approver_roles` (`src/cyberrange/instances/service.py:780`); `POST /reservations/{id}/approve`, `/reject`, `/extend`, `/cancel`, `GET /reservations/{id}`, `/plan` unused (Appendix B) | Launch dialogs, Instances | Reservations list + approval queue + detail with compiled plan [BACKEND-ONLY]; launch refusal shows required roles and a link to the pending reservation |
| UX-004 | No approvals inbox or notifications; decisions spread over 7 surfaces | Navigation complexity | High | Top bar has no inbox (`shell/components/ShellLayout.vue:228-298`); approvals in `designer/components/RevisionsDialog.vue:162`, `ScenarioDetailView`, `DefinitionsView`, `CustomNodeInspectorDrawer`, `RunDetailView`, `PocCharterDetailView` (charter, enforcement, vendor) | All approval surfaces | Approvals inbox (S-07) with "Needs my decision" / "My requests", counts in the top bar, deep links to the decision context; composed from existing list endpoints |
| UX-005 | The same vCenter shows three contradictory statuses | Feedback & status | High | Integration health "Down · not_configured · 10000 failures" because monitor-only connection types have no registered adapter (`src/cyberrange/connections/service.py:711-714`); checklist "Pending first poll" (`features/settings/directory.ts:465-472`); Virtualization "OK, polled 04:47" · `36-integration-health-light.png`, `43-settings-setup-checklist-light.png`, `03-virtualization-light.png` | Integration health, Dashboard roll-up, Setup checklist, Virtualization | One platform status object in the UI: show each status with its *source* (adapter probe vs collector poll) and timestamp; label adapter-less monitor connections "Not probed (monitor-only)" instead of Down; owner decision on backend alignment (§10.8) |
| UX-006 | Real vCenter data labelled "Simulated" | Feedback & status | High | `isSimulatedScope` is true if *any* platform in scope is simulated (`virtualization/useVirtualizationState.ts:308-313`), so a disabled mock platform taints every panel; "Disabled · Simulated · Simulated" · `03-virtualization-light.png`, `44-settings-virtualization-platforms-light.png` | Virtualization, Dashboard widgets, Platforms | Per-object simulated flag (platform/VM/series), badge only on simulated objects, legend when a view mixes both; never a page-wide label |
| UX-007 | Primary and danger share one red; destructive actions filled red on every row | Visual hierarchy | High | `--cr-primary #c73724` vs `--cr-danger #c42830` → 1.08:1 (`shell/styles/shell.css:422-437`); red Delete/Deprecate/Disable per row · `35-connections-light.png`, `37-node-definitions-light.png`, `05-virtualization-ipam-light.png`, `33-users-light.png` | Connections, Node definitions, IPAM, Users, Platforms | Non-red accent for primary; danger only in confirm dialogs and overflow menus (text-danger item); one primary action per view |
| UX-008 | Dark theme breaks native controls | Accessibility | High | No `color-scheme` anywhere (grep = 0); global `input, select, textarea {background:#fff}` (`styles.css:162`) · rows-per-page select ≈1.1:1 in `26-evaluation-runs-dark.png`; light scrollbars `25-test-cases-dark.png`; light minimap `19-designer-dark-rail-collapsed.png` | All lists/forms in dark theme, designer minimap | `color-scheme: light dark` per theme; scope legacy element rules; theme-aware scrollbar and minimap tokens; axe in dark on every route |
| UX-009 | Overlays don't trap focus; Esc closes every stacked layer | Accessibility | High | Window-level `keydown` for Esc, no Tab containment (`shell/components/ModalDialog.vue:30-52`, `SlideDrawer.vue:40-57`); not teleported | Every modal, drawer, confirm-over-modal | Overlay manager: focus trap, inert background, Esc closes top-most only, teleport to body, restore focus |
| UX-010 | Designer dialogs bypass the shell modal | Accessibility | High | Custom `.modal` overlays without initial focus/restore; `IdentityDialog` lacks `aria-modal`; `OpenDialog` shows "No scenarios yet" while loading (`designer/components/OpenDialog.vue:20,38`, `IdentityDialog.vue:24`, `TemplatesGallery.vue:47`, `RevisionsDialog.vue:57`, `ImportExportDialog.vue:79`, `ShortcutsDialog.vue:26`) | Designer | Re-host all designer dialogs on the shared Dialog; loading/empty states distinct |
| UX-011 | Tab key hijacked in the designer | Accessibility | High | `isCanvasPaneFocus` returns true for `document.body` (`designer/DesignerView.vue:36-38`), and Tab then toggles the palette instead of moving focus (`:76-80`) | Designer | Trigger the A2 "Tab opens creator" only when the canvas pane itself has focus; never when focus is on body; announce palette open/close |
| UX-012 | Form labels not associated with inputs | Accessibility | High | 24 of 33 `<label>` in `virtualization/components/IpamWorkspacePanel.vue` neither use `for` nor wrap their control (subnet, split, auto-assign, address and conflict dialogs, `:1129-1345`). (Labels reported elsewhere in `admin/views/RolesView.vue:812` and `operations/views/PocView.vue:649` were re-checked and are associated.) | IPAM (5 dialogs) | `FormField` component generates ids; lint rule/test that every control has an accessible name |
| UX-013 | Designer chrome overload; design and operate modes mixed | Information overload | High | Shell top bar always renders, `fullBleed` only removes padding (`shell/components/ShellLayout.vue:228, 304`); designer top bar ≈19 controls (`designer/components/TopBar.vue:62-312`); `InstanceExecutionBar` + conflict banner stack above canvas · `11-designer-light.png` | Designer | Single canvas toolbar; explicit *Edit* / *Live* mode switch; runtime controls only in Live mode; shell top bar collapses to breadcrumbs on canvas routes |
| UX-014 | Hub pages overloaded | Information overload | High | Instance detail: 34 actions, 8 sections, 1,920 lines; POC charter: 44 actions, 4 tabs acting as a hidden wizard, 107 inline styles; Dashboard: 15 sections · `02-dashboard-light-part2…5.png`, `28-poc-bakeoffs-light.png` | Instance detail, POC charter, Dashboard | Object pages with tabs and an actions menu; POC as a stage flow with gates; dashboard as a panel grid with collapsible rows |
| UX-015 | Table overflow hides action columns | Screen space | High | Table 1,179 px inside a 1,131 px card at 1440; Actions column clipped at 1440, gone at 1280 · `25-test-cases-dark.png`, `56-test-cases-1280-light.png`, `03-virtualization-light-part7.png` | Test cases, Virtualization VMs | Sticky first column + sticky row-actions column, column chooser, truncation with tooltip, row overflow menu |
| UX-016 | Three different launch dialogs for one API | Component consistency | High | `designer/components/LaunchDialog.vue` (start/end + presets + target + typed vars), `scenarios/components/LaunchInstanceModal.vue` (start/end + target + confirm + open-after), `knowledge/components/LaunchEntryModal.vue` (start + **duration**) | Designer, Scenario detail, Knowledge entry | One Launch wizard (window with presets *and* duration, target, variables, pre-flight result, safety class and approval requirement) |
| UX-017 | Two domain models surface as four unexplained nouns | Navigation complexity | High | Instance = reservation + range (`instances/types.ts:42-43`); test cases ask for a *reservation* (`TestCasesView.vue:759`), runs for a *range* (`RunsListView.vue:478-527`); KPI "Reservations →" goes to `/instances` (`dashboard/components/DashboardKpiGrid.vue:381-386`); docs gap G5 | Instances, Test cases, Runs, Dashboard | One user-facing object ("Range") with its reservation shown as a facet; IDs mapped client-side; glossary tooltips |
| UX-018 | POC charters cannot be rejected | Correctness/bugs | High | `rejectCharter` helper never called (`operations/api.ts:269`); approvers can only Approve or Revoke | POC charter | *Reject with reason* beside Approve [BACKEND-ONLY, route exists] |
| UX-019 | Six hand-rolled tab sets without the ARIA tabs pattern or URL state | Accessibility | Medium | `role="tablist"` in `VirtualizationView.vue:497-528`, `IpamWorkspacePanel.vue:561-594`, `DefinitionsView.vue:506-517`, `RolesView.vue:536-569`, `PocCharterDetailView.vue:1099-1132`, `TemplatesGalleryView.vue:320-332`, while `shell/components/kit/Tabs.vue:35-63` is correct | Virtualization, IPAM, Definitions, Roles, POC, Templates | Use kit Tabs everywhere; sync `?tab=` (A4/T79 URL-state rule) |
| UX-020 | Clickable table rows are mouse-only | Accessibility | Medium | `<tr @click>` without tabindex/key handler (`shell/components/DataTable.vue:241-246`); used with `clickable-rows` in 6 views | Runs, Instances, Scenarios, … | Row link in first cell (real `<a>`), Enter/Space on focused row, visible focus |
| UX-021 | Error toasts disappear; designer toasts not operable | Feedback & status | Medium | Errors auto-dismiss after 7 s (`shell/composables/toasts.ts:50`), designer after 9 s (`designer/state/designer.ts:298`); designer toasts are clickable `<div>`s (`designer/components/Toasts.vue:8`) that overlap the inspector | All | Errors persist until dismissed and show `code`; one toast host; toasts never cover the inspector (offset by panel width) |
| UX-022 | Disabled reasons hidden in tooltips; hide-vs-disable inconsistent | Feedback & status | Medium | Launch hidden on Scenario detail (`scenarios/views/ScenarioDetailView.vue:476`), disabled with `title` reason in designer (`designer/components/TopBar.vue:273-289`), `InstanceExecutionBar.vue:130-202` · `11-designer-light.png` | Designer, Scenario detail, Instance detail | Rule: hide when the permission is absent (A4.1); show disabled + inline reason when permitted but ineligible (self-approval, state); "Why?" popover using effective-permissions |
| UX-023 | Designer toolbar icon-only at ≤1440; wrong primary | Visual hierarchy | Medium | Connect/Note/Templates/Open/Revisions/Import collapse to 40×30 icons with `title` only; *Submit for review* is primary on an empty canvas · `11-designer-light.png`, `55-designer-1280-light.png`, `52-designer-1920-light.png` | Designer | Grouped toolbar with labelled primary actions; overflow menu; primary follows state (Save → Submit → Launch) |
| UX-024 | Node properties only via double-click; inspector covers canvas; tiny node text | Unnecessary interactions | Medium | Single click only selects; details on double-click/Enter (A2); panel overlays canvas and minimap; ≈8 px text at fit zoom · `15-designer-node-selected-light.png`, `16-designer-node-inspector-light.png` | Designer | Docked inspector that follows selection (double-click still focuses it, per A2); minimum rendered label size with level-of-detail cards |
| UX-025 | No autosave/draft recovery; duplicate "unsaved" chips | Feedback & status | Medium | Only a `beforeunload` guard when dirty (`designer/DesignerView.vue:139-144`); no storage use in the store; "Not saved" + "● unsaved" (`designer/components/TopBar.vue:50, 92-93`); live reload lost an unsaved template (`14-designer-loaded-template-light.png`; cause unverified) | Designer | Single save-state indicator; local draft snapshot in `sessionStorage` with "Restore unsaved changes?"; route-leave guard |
| UX-026 | Template and node catalogue split across three places | Navigation complexity | Medium | `scenarios/views/TemplatesGalleryView.vue` vs `designer/components/TemplatesGallery.vue` (different buttons); custom nodes under Scenarios; packages under Admin › Node Definitions · `07-templates-gallery-light.png`, `13-designer-templates-panel-light.png`, `37-node-definitions-light.png` | Templates, Designer, Node definitions | One *Catalog* area (Templates, Node definitions, Custom nodes) and one template-instantiate component reused in the designer |
| UX-027 | Duplicated revision/diff, import/export and lifecycle controls | Component consistency | Medium | `designer/components/RevisionsDialog.vue` vs `ScenarioDetailView.vue:689+`; `ImportExportDialog.vue` vs Scenarios modals; `InstanceExecutionBar.vue` + `ExecutionsDrawer.vue` vs `InstanceDetailView.vue:786, 1424` | Designer, Scenario detail, Instance detail | Shared RevisionHistory, DiffView, PackageImport/Export, RangeActions components |
| UX-028 | Forked dashboard/virtualization widgets and live clients | Component consistency | Medium | Two `VirtualizationCapacityWidget` (≈810-line diff), two `ProvisionedVmsWidget` (≈772-line diff), near-identical `sseClient.ts`, separate formatters (288 vs 708 lines) | Dashboard, Virtualization | One widget set and one SSE client in shell; Dashboard embeds the same panels |
| UX-029 | Navigation repeated three to four times | Navigation complexity | Medium | Rail admin group + `admin/components/AdminSubnav.vue` (identical 7 tabs) + `settings/directory.ts` (33 links, 9 into `/admin`) + Welcome cards · `33-users-light.png`, `32-settings-light.png`, `01-welcome-light.png` | Admin, Settings, Welcome | One entry per destination; object-local tabs only; Settings shows only settings |
| UX-030 | Sign-in lands on a link-farm page | Unnecessary interactions | Medium | `/` redirect resolves before auth initialisation (`shell/router.ts:58-70`), so `/welcome` (18 cards repeating the rail) becomes the post-sign-in page · `01-welcome-light.png` | Welcome | Resolve landing after `auth.initialize()`; Home is role-adaptive (§5.4) |
| UX-031 | Monitoring pages are very long with dead space | Screen space | Medium | Dashboard ≈4,250 px; Virtualization ≈5,650 px; blank gutter beside events column; 275 px empty-state hero despite live data · `02-dashboard-light-part2…5.png`, `03-virtualization-light-part4.png` | Dashboard, Virtualization | Panel grid with fixed rows, collapsible sections, sub-pages for inventory tables; empty-state hero only when nothing exists at all |
| UX-032 | Low-density table rows | Screen space | Medium | VM rows ≈95 px (two stacked badges), IP tracker ≈120 px (vertical tag stacks), test-case rows 110–150 px · `03-virtualization-light-part7.png`, `05b-ipam-tracker-light.png`, `25-test-cases-light.png` | Virtualization, IPAM, Test cases | Single-line rows with status pill + overflow chips (+N), detail in inspector; compact density 28 px rows |
| UX-033 | Inconsistent forms and filter bars | Component consistency | Medium | Global `label {display:flex; flex-direction:column}` (`styles.css:161`) yields centred labels/asterisks; filter labels stacked/inline/hidden; Audit has an 8-field form *and* a table search; VLAN filter needs a button · `41-invite-user-dialog-light.png`, `33-users-light.png`, `26-evaluation-runs-light.png`, `39-audit-log-light.png` | Dialogs, all list pages | A4.7 form standard (label above, left-aligned, inline required marker, help below); one FilterBar component with live filtering and URL state |
| UX-034 | Internal jargon and raw IDs in copy | Feedback & status | Medium | "zero silent fallback", "(Invariant 13)", "Safety Invariant 5", "plan section 6.2 step 3", `route_not_found` heading; actors `usr_…`; initials "PL" from "Platform administrator" · `25-test-cases-light.png`, `27-evidence-scorecards-light.png`, `35-connections-light.png`, `39-audit-log-light.png`, `22-knowledge-light.png`, `58-not-found-light.png` | Many | Content rules (§9.11): plain language, display names with ID on demand, codes shown as secondary metadata |
| UX-035 | No global search, command palette or breadcrumbs; static tab title | Navigation complexity | Medium | No search/palette in shell; breadcrumbs only in Settings and Knowledge entry; `document.title` set only in `settings/views/SettingsPageView.vue:149` | All | ⌘K palette (destinations, objects via list `q`, actions); breadcrumbs from route meta; `document.title` = "Object · Area · AutoInfra" |
| UX-036 | Long create flows inside modals/drawers | Unnecessary interactions | Medium | Custom node ≈1,535 px in an overlay (`scenarios/components/CustomNodeCreatorDrawer.vue:49-58`), POC charter ≈2,500 px with CSV ID fields · `10-create-custom-node-dialog-light.png`, `29-new-poc-charter-dialog-light.png` | Templates (custom nodes), POC | Full-page stepped forms with pickers and a summary rail; drafts survive navigation |
| UX-037 | Status vocabulary incomplete and partly mis-toned | Component consistency | Medium | Shared `shell/components/statusMeta.ts` lacks e.g. `expired`, `queued`, `held`, `released`, `compensating`, `timed_out`, all IPAM and poll statuses (backend §7); `stopped`→danger and `teardown`→neutral (`statusMeta.ts:47, 58`) | All status displays | Complete status map (§9.9) with icon + label per value; one StatusPill |
| UX-038 | Latent broken `PUT /api/v1/secrets` | Correctness/bugs | Medium | Called by `settings/virtualization/api.ts:99-110` from the Add-platform wizard (`AddVirtualizationPlatformWizardView.vue:484, 586, 1038`); no backend route; unreachable today only because `src/cyberrange/platform_settings/service.py:1354` hard-codes `encrypted_secret_store_available=False` | Add-platform wizard | Keep "New credential" mode hidden until T72 ships a route; design it as [PLANNED]; contract test that every called path exists in `docs/openapi.json` |
| UX-039 | Sole platform admin shows an enabled red "Disable" | Correctness/bugs | Medium | Note "Protected: sole active platform administrator" (`admin/views/UsersView.vue:503-505`) beside a button with no `:disabled` (`:564-572`) · `33-users-light.png` | Users | Disable control with inline reason; server guard remains the authority |
| UX-040 | Range administration, reconcile and platform health are CLI-only | Navigation complexity | Medium | `POST /ranges`, `GET /ranges/{id}`, `POST /ranges/{id}/teardown`, `/reconcile` unused; CLI `health`, `reconcile`, `instances sweep`, `verify` have no UI (backend §4–5) | Instances, Admin | Legacy-range detail with provision/teardown/reconcile [BACKEND-ONLY]; Platform health console [NEW, partial backend need] |
| UX-041 | No platform drill-down, datastores or registered-platform test | Navigation complexity | Medium | `GET /virtualization/platforms/{id}`, `GET /virtualization/datastores`, `POST /virtualization/platforms/{id}/test` unused | Virtualization, Platforms | Platform object page, Datastores table, *Test connection* action [BACKEND-ONLY] |
| UX-042 | Tenant switch may leave stale data | Correctness/bugs | Medium | `setActiveTenant()` broadcasts nothing; scenarios, instances, operations, designer and settings views do not watch `activeTenant` (`shell/auth/store.ts`); runtime effect unverified | Those 5 areas | Shell-level "tenant changed" event; views refetch or route to their list root |
| UX-043 | Legacy contrast failures and colour-only encodings | Accessibility | Medium | Legacy `--accent #ff6d5a` with white text 2.8:1, `--warning #e8a317` on white 2.2:1 (`styles.css:9, 14`); port types and count badges distinguished mainly by colour (`designer/components/NodeCard.vue:139-156`) | Designer | Retire legacy tokens; port type glyph + label; badges with icon |
| UX-044 | Fragmented styling system | Component consistency | Medium | 1,328 inline styles; 4 token layers; `.cr-btn*` (448 uses) vs designer `.btn` (40); undefined `--cr-accent`; `Inter` declared but not bundled (`styles.css:25`) | All | Token v2 + utilities; one button; remove undeclared font; migrate per screen (§9.13) |
| UX-045 | Dead-end and indirect calls to action | Unnecessary interactions | Medium | Instances "Launch from Scenario" only links to `/scenarios` (`instances/views/InstancesListView.vue:186`); Runs hides creation without a reason (`RunsListView.vue:259-268`); empty state says "resolve a test case first" · `40-instances-launch-from-scenario-light.png`, `26-evaluation-runs-light.png` | Instances, Runs | CTAs open the real flow (Launch wizard with scenario picker; Resolve-against-range); explain missing permission inline |
| UX-046 | Out-of-band invitation/reset token handoff | Unnecessary interactions | Medium | Token shown once in a modal and copied manually (`admin/views/UsersView.vue:61, 682-710`); no email by design (A4.9) | Users, Accept invitation | Keep (product rule) but design a clear "share link" panel: copyable invitation URL with token, expiry, one-time warning; decision §10.8 |
| UX-047 | Inconsistent live updates and polling load | Feedback & status | Medium | 4 mechanisms; Pause Live (admin), Poll now (virtualization), nothing in designer; dashboard/virtualization streams reconnect ≈1 req/s; health and VPN poll every 4 s (live-ui §5) | Dashboard, Virtualization, Admin, Designer | One LiveIndicator (connected/reconnecting/paused/stale + last update) and one SSE client; back-off on hidden tabs |
| UX-048 | Dashboard attention list may hide errors as "nothing needs attention" | Feedback & status | Medium | Reported in `docs/reviews/T64.md` finding 1; current behaviour unverified | Dashboard | Panel-level error state with retry and `code` |
| UX-049 | Write actions inside read-only monitoring headers | Visual hierarchy | Low | Red *Poll now* beside time-range filters on a page titled "Read-only monitoring"; IPAM *Scan* / *Auto-assign* / *+ Subnet* beside search · `03-virtualization-light.png`, `05-virtualization-ipam-light.png` | Virtualization, IPAM | Move to an object Actions menu or secondary toolbar; primary reserved for creation |
| UX-050 | Empty states blame filters when nothing exists | Feedback & status | Low | "No scenarios match the current filters" (`scenarios/views/ScenariosListView.vue:410`), same in `InstancesListView.vue:207`, with zero objects · `06-scenarios-light.png`, `21-instances-dark.png` | Scenarios, Instances | Distinguish first-run (lead with the create action) from filtered-empty (offer "Clear filters") |
| UX-051 | Raw enum/key labels and duplicated chips | Component consistency | Low | Link types rendered with underscores replaced (`designer/components/LinkDetails.vue:47-54`); template parameter keys as labels (`designer/components/TemplatesGallery.vue:71-72`); "EDR · EDR" chips · `07-templates-gallery-light.png`, `13b-designer-template-variables-light.png` | Designer, Templates | Label maps for every enum; schema `title` preferred over key; de-duplicate chips |
| UX-052 | Duplicate titles and naming drift | Navigation complexity | Low | Top bar repeats H1 (`shell/components/ShellLayout.vue:229`); "Test Cases" → "Test Cases & Stimulus Resolver" (`operations/register.ts:98`) → "Test-Case Catalog & Stimulus Resolver"; run H1 is the raw ID (`operations/views/RunDetailView.vue:508, 572`) | All | One title per page (H1); top bar shows breadcrumbs; object H1 = name + mono ID |
| UX-053 | Header crowding and misplaced account actions | Visual hierarchy | Low | "Password" as a top-level button; tenant chip looks interactive but is static; no user menu (`ShellLayout.vue:228-298`) · `01-welcome-light.png`, `53-dashboard-1280-light.png` | Global | User menu (profile, password, theme, density, shortcuts, sign out); tenant switcher only when >1 tenant |
| UX-054 | Rail overflow and lost grouping | Navigation complexity | Low | 18 items: "Audit Log" below the fold at 900 px; collapse not persisted (`ShellLayout.vue:33`); collapsed rail drops group labels; tagline truncated · `19-designer-dark-rail-collapsed.png` | Global | Collapsible groups, persisted rail state, group dividers when collapsed, no tagline |
| UX-055 | Small text and many sizes | Accessibility | Low | 17 font sizes; 10.5 px uppercase group labels; Virtualization mostly 11–12.5 px; 24–27 px controls (meets 2.5.8 minimum) · `03-virtualization-light.png`, `11-designer-light.png` | Global | 6-step type scale (min 11 px, sentence-case labels), 28 px default controls |
| UX-056 | No reduced motion; minimal responsive rules | Accessibility | Low | 0 `prefers-reduced-motion`, 16 `@media`; animated `fitView` (`designer/components/Canvas.vue:21-23`) | Global, Designer | Motion tokens with reduced-motion override; layout rules for 1280/1440/1920 |
| UX-057 | EmptyState always renders `<h2>` | Accessibility | Low | `shell/components/EmptyState.vue:22` | Nested sections | `headingLevel` prop |
| UX-058 | Single-key shortcuts not configurable; Backspace deletes with toolbar focus | Accessibility | Low | `designer/DesignerView.vue:71, 82-136` | Designer | Shortcut on/off preference (WCAG 2.1.4); delete only when canvas/selection has focus |
| UX-059 | Smaller backend capabilities missing a UI | Navigation complexity | Low | Unused: scenario transfer, reservation grants list, `DELETE /access-grants/{id}`, VPN session detail, KC related entries/counts/abort upload, IPAM user ranges, `GET /policy`, definition icons (Appendix B) | Various | Add in P4 where they fit object pages (Appendix B column "Proposed screen") |
| UX-060 | Two icon sets with uncertain provenance | Component consistency | Low | `shell/components/ShellIcon.vue` (≈51 paths) and `designer/components/Icon.vue` (≈41); some paths appear to match Feather/Lucide geometry (e.g. `admin`, `users`) — provenance unverified; A2/A3 require original icons | Global | One original inline-SVG set on a 16/20 px grid (§9.7) |

### 4.2 Severity summary

| Category | Critical | High | Medium | Low | Total |
|---|---:|---:|---:|---:|---:|
| Navigation complexity | 1 | 2 | 5 | 3 | 11 |
| Visual hierarchy | 0 | 1 | 1 | 2 | 4 |
| Unnecessary interactions | 0 | 0 | 5 | 0 | 5 |
| Information overload | 0 | 2 | 0 | 0 | 2 |
| Screen space | 0 | 1 | 2 | 0 | 3 |
| Feedback & status | 0 | 2 | 6 | 1 | 9 |
| Accessibility | 0 | 5 | 3 | 4 | 12 |
| Component consistency | 0 | 1 | 5 | 2 | 8 |
| Correctness/bugs surfaced in UI | 1 | 2 | 3 | 0 | 6 |
| **Total** | **2** | **16** | **30** | **12** | **60** |

**What is working and must be kept:** skip link and focusable `<main>`; visible 2 px focus ring in both themes (`47-keyboard-focus-ring-dark.png`); `aria-current` in the rail; `role=alert`/`role=status` on errors/loading; ConfirmDialog with type-to-confirm and reason; URL-persisted filters (Virtualization, Knowledge, Instances, Runs); accessible kit Tabs and TreeView; ConnectDialog as the keyboard alternative to drag-to-connect; typed-port compatibility checks while dragging with refusal reasons; diagnostics mapped to nodes/edges/fields; content/layout saved separately with optimistic concurrency; definition pinning (id/version/digest); SchemaForm inspectors; the Add-platform wizard (Next gated on Test connection); Settings before/after confirmation and restart banner; Virtual Networks tables (good density).

---

## 5. Proposed information architecture

### 5.1 Principles

1. **Organise by object, not by team.** Every first-class object (scenario, range, run, evidence package, platform, approval) has one canonical page; lists are ways *into* objects.
2. **One home per capability.** Each destination appears once in the rail; Settings holds only configuration; object-local navigation uses tabs.
3. **The journey is a chain of links, not of IDs.** Objects show their parents and children (scenario → ranges → runs → evidence) as typed links.
4. **Hide what you cannot do, explain what you cannot do yet** (A4.1): absent permission → not rendered; permitted but ineligible → disabled with inline reason.
5. **Tenant opacity everywhere** (invariant 16): no counts or hints about other tenants; platform-wide aggregates only for platform administrators.

### 5.2 Top-level domains

```mermaid
flowchart TB
  shell["Shell: top bar, rail, search, inbox"]
  shell --> home["Home"]
  shell --> design["Design"]
  shell --> operate["Operate"]
  shell --> evaluate["Evaluate"]
  shell --> infra["Infrastructure"]
  shell --> library["Library"]
  shell --> govern["Governance"]
  shell --> admin["Administration"]
  design --> scenario["Scenario"]
  scenario --> range["Range"]
  operate --> range
  range --> run["Run"]
  evaluate --> run
  run --> evidence["Evidence"]
  govern --> approval["Approval"]
```

| Domain | Purpose | Objects | Rail items | Tag mix |
|---|---|---|---|---|
| **Home** | What needs me now; health at a glance | Overview panels, my work, my approvals, my ranges | Home | [EXISTING] dashboard + [NEW] my-work composition |
| **Design** | Author and approve topologies | Scenario, revision, template, node definition, custom node | Scenarios · Designer · Catalog | [EXISTING]; transfer ownership [BACKEND-ONLY] |
| **Operate** | Run environments in time windows | Range (instance), reservation, access grant, VPN session, job | Ranges · Reservations · Access | Ranges [EXISTING]; Reservations [BACKEND-ONLY]; Access [EXISTING] + grants [BACKEND-ONLY] |
| **Evaluate** | Test, prove, compare | Test case, stimulus plan, run, evidence package, scorecard, POC charter, bake-off | Test cases · Runs · Evidence · POC programs | [EXISTING]; charter reject [BACKEND-ONLY] |
| **Infrastructure** | Observe capacity and integrations | Virtualization platform, cluster, host, datastore, VM, network, subnet/IP, connection, integration | Virtualization · Integrations | [EXISTING]; platform detail/datastores [BACKEND-ONLY]; health console [NEW] |
| **Library** | Share reusable knowledge | Knowledge entry (4 kinds), version, asset | Knowledge | [EXISTING]; related entries [BACKEND-ONLY] |
| **Governance** | Decide and account | Approval (all kinds), audit event, policy bundle | Approvals · Audit & policy | Approvals [NEW]; policy [BACKEND-ONLY]; quota usage [PLANNED] |
| **Administration** | Configure the platform and people | User, session, role, assignment, tenant & quota, setting | Users & roles · Settings | [EXISTING]; Tenants & quotas [NEW]; SSO [PLANNED T65] |

### 5.3 Unifying the two parallel models (no API change)

The backend exposes a legacy chain (topology → revision → **reservation** → **range**, used by runs, POC and access grants) and a newer chain (scenario → **instance**, where an instance *is* a reservation + range: `instances/types.ts:42-43`). Users currently see four nouns. The UX presents **one object, "Range"**, with the reservation as a facet:

```mermaid
flowchart LR
  tpl["Template"] --> scn["Scenario"]
  scn --> rev["Approved revision"]
  rev --> rng["Range"]
  res["Reservation facet"] --- rng
  rng --> grant["Access grants"]
  tc["Test case"] --> plan["Stimulus plan"]
  rng --> plan
  plan --> run["Run"]
  run --> ev["Evidence package"]
  chr["POC charter"] --> rng
  ev --> sc["Scorecard"]
```

| UX concept | Backend identity | Client-side bridge |
|---|---|---|
| **Range** (list + workspace) | `ins_…` instance (`/instances`), or a legacy `rng_…` range with no instance (`/ranges`) | List merges `GET /instances` with `GET /ranges` entries whose `id` is not any instance's `range_id`; legacy ones tagged "API/CLI-provisioned" and open `/ranges/:id` [BACKEND-ONLY] |
| **Reservation** (tab of a range; own list for booking/approval) | `res_…` (`/reservations`) | Range → `reservation_id`; reservation → owning range via instance or `/ranges` |
| **Resolve against range** | `POST /testcases/{id}/resolve` takes `reservation_id` | Picker lists ranges by name/state; the UI passes the range's `reservation_id` |
| **New run on this range** | `POST /runs` takes plan + `range_id` | Range page pre-fills `range_id` and offers plans resolved for it |
| **Range → runs/evidence** | `GET /runs` (filter) | Filter by `range_id`/`reservation_id`; evidence via `GET /runs/{id}/evidence` |
| **Launch** | `POST /instances` (or `/knowledge/entries/{id}/launch`) | One wizard; result navigates to the Range |

Wording rules: "Range" in navigation and headings; "Instance ID" only as metadata; "Reservation" only for the time-window/approval facet. Owner decision on the noun (§10.8 Q4).

### 5.4 Global objects that need cross-linking

| Object | Must link to | Shown as |
|---|---|---|
| Scenario | revisions, ranges launched from it, knowledge entries derived from it, template origin | Object page tabs + "Related" side panel |
| Range | scenario + revision, reservation, nodes, access grants, runs, evidence, jobs, audit events | Range workspace tabs |
| Run | range, test case + plan, manifest hash + approvals, evidence, POC charter (if any) | Run console header + tabs |
| Evidence package | run, range, digest, export | Evidence inspector header |
| Approval | its subject (scenario/definition/run/charter/vendor grant/reservation), the hash approved, required/missing roles | Approval card + subject deep link |
| Platform | hosts, datastores, VMs (and owning range), networks, subnets, connection, integration health | Platform object page |
| Node definition | versions, custom-node customization, scenarios pinning it | Definition object page |
| User | sessions, role assignments, effective permissions, owned scenarios/ranges | User drawer/page |
| Job (`/jobs/{id}`) | the object it acts on | Jobs tray row with link |

All references render as an **EntityLink** chip: type icon + display name + status pill + mono ID on hover with copy.

### 5.5 Role-based views

| Persona (role) | Landing | Rail they typically see | Emphasis |
|---|---|---|---|
| Platform admin / SRE (`platform_admin`) | Home: platform health, setup checklist, integrations, capacity (all tenants) | All except approver-only decisions | Infrastructure, Administration; tenant filter |
| Tenant admin (`tenant_admin`) | Home: tenant capacity/quota, pending reservation approvals, ranges expiring | Ranges, Reservations, Access, Evaluate, Integrations, Approvals, Audit, Users & roles | Quotas, quarantine lift, user lifecycle |
| Range operator (`range_operator`) | Home: ranges by state, failed/stuck, reservations to approve | Design (approve), Operate, Evaluate, Virtualization | Lifecycle actions, reconcile, emergency controls |
| Trainer / scenario author (`trainer`, `scenario_author`) | Home: my drafts, my ranges, reviews of my submissions | Scenarios, Designer, Catalog, Ranges, Test cases, Runs, Knowledge | Designer, launch, runs on own reservations |
| Evaluator / POC lead (`evaluator`) | Home: my POC programs and runs | Ranges, Evaluate (POC first), Knowledge | Stage gates, bake-off, evidence export |
| Trainee (`trainee`) | Home: "My ranges & access" | Ranges, Runs (view) | VPN config, expiry |
| Security / network approver | Approvals inbox | Approvals, Runs, POC programs, Audit & policy | Hash being approved, missing roles |
| Auditor (`auditor`) | Audit & policy | Evidence, Runs, Audit & policy | Read-only, export |
| Template / test owner | Catalog / Test cases | Design, Evaluate | Catalog stewardship, run approval |
| Vendor operator | Their POC vendor-access grant | (minimal) | Activate/expiry of JIT access |
| Knowledge curator | Knowledge | Library | Publishing, sharing |
| Viewer | Home (read-only) | Scenarios, Knowledge, Test cases | Browsing |

Rail visibility is purely permission-driven (no role names in code paths); the table is the expected result of §6.6 rules.

---

## 6. Proposed navigation structure

### 6.1 Global shell

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ ◇ AutoInfra │ Tenant: acme ▾ │ Ranges › lab-ips-01 › Runs      [ Search or jump… ⌘K ] │ ⏳2  ✉ 3  ?  (AB) │  48 px
├────────────┬─────────────────────────────────────────────────────────────────────────┤
│ Home       │ Page header: H1 + status + primary action + Actions ▾                   │
│ DESIGN     │ Tabs (URL ?tab=)                                                        │
│  Scenarios │                                                                         │
│  Designer  │ Content (list / object / canvas / panel grid)          │ Inspector 360 │
│  Catalog   │                                                                         │
│ OPERATE …  │                                                                         │
└────────────┴─────────────────────────────────────────────────────────────────────────┘
  rail 224 / 56
```

**Top bar (48 px, left → right)**

| Element | Behaviour | Tag |
|---|---|---|
| Product mark | Links to Home; no tagline | [EXISTING] restyled |
| Tenant switcher | Combobox when the user has >1 tenant; static label otherwise; platform admins also get "All tenants (platform scope)"; switching emits a shell `tenant-changed` event and returns object pages to their list | [EXISTING] (fixes UX-042, UX-053) |
| Breadcrumbs | Area › List › Object (name, mono ID on hover) › Tab; replaces the duplicated page title | [NEW] |
| Search / command palette (⌘K / Ctrl+K) | Destinations, recent objects, object search via list endpoints' `q` (scenarios, instances, knowledge, test cases, users), actions ("New scenario", "Launch…", "Toggle theme") | [NEW] |
| Jobs tray (⏳ n) | vCenter-style "Recent tasks": every 202 job started in this session, polled via `GET /jobs/{id}`, with link to the object; persisted in `sessionStorage` | [NEW] |
| Approvals inbox (✉ n) | Count of items needing my decision; popover with the 5 newest; "Open inbox" → `/approvals` | [NEW] |
| Help (?) | Keyboard shortcuts, glossary, link to docs bundled with the app | [NEW] |
| User menu (avatar) | Display name, role chips (incl. Platform Admin), Change password (existing dialog), Theme: Light/Dark/System, Density: Comfortable/Compact, Keyboard shortcuts on/off, Sign out | [EXISTING] relocated + [NEW] prefs |

On canvas routes (Designer) the top bar keeps the same 48 px height; the canvas toolbar replaces the page header (one bar, not three — UX-013).

### 6.2 Left rail

224 px expanded / 56 px collapsed (persisted); follows the theme; groups collapsible; group dividers remain when collapsed; items show a count badge only where actionable (Approvals). Order:

| # | Group | Item | Target (existing route kept) | Gate (mode) | Tag |
|---|---|---|---|---|---|
| 1 | — | **Home** | `/dashboard` (or `/welcome` → "My work" without `dashboard.view`) | `dashboard.view`, else authenticated | [EXISTING] |
| 2 | Design | **Scenarios** | `/scenarios` | `topology.view` | [EXISTING] |
| 3 | Design | **Designer** | `/designer` | `topology.view` | [EXISTING] |
| 4 | Design | **Catalog** (Templates · Node definitions · Custom nodes) | `/scenarios/templates`, `/admin/definitions` | any of `catalog.view`, `definition.manage`, `definition.approve` | [EXISTING] |
| 5 | Operate | **Ranges** | `/instances` | `range.view` | [EXISTING] |
| 6 | Operate | **Reservations** | `/reservations` (new) | `reservation.view` | [BACKEND-ONLY] |
| 7 | Operate | **Access** (VPN sessions · Grants) | `/admin/vpn` (+ `?tab=grants`) | any of `vpn.session.view`, `vpn.session.revoke`, `access.revoke` | [EXISTING] + [BACKEND-ONLY] |
| 8 | Evaluate | **Test cases** | `/operations/testcases` | `testcase.view` | [EXISTING] |
| 9 | Evaluate | **Runs** | `/operations/runs` | any of `run.view`, `run.approve` | [EXISTING] |
| 10 | Evaluate | **Evidence** | `/operations/evidence` | `evidence.view` | [EXISTING] |
| 11 | Evaluate | **POC programs** | `/operations/poc` | any of `poc.charter_view`, `poc.session_attest` | [EXISTING] |
| 12 | Infrastructure | **Virtualization** (Overview · Inventory · Networks · IPAM · Platforms) | `/virtualization` (+ `/settings/virtualization` as the Platforms tab) | `virtualization.view`; Platforms tab: `settings.view` + `virtualization.manage` | [EXISTING] |
| 13 | Infrastructure | **Integrations** (Health · Connections) | `/admin/health`, `/admin/connections` | any of `integration.view`, `connection.manage` | [EXISTING] |
| 14 | Library | **Knowledge** | `/knowledge` | `knowledge.view` | [EXISTING] |
| 15 | Governance | **Approvals** | `/approvals` (new) | any approve permission, or any submit/create permission (for "My requests") | [NEW] |
| 16 | Governance | **Audit & policy** | `/admin/audit` (+ `?tab=policy`) | any of `audit.view`, `policy.view` | [EXISTING] + [BACKEND-ONLY] |
| 17 | Administration | **Users & roles** (Users · Roles · Assignments · Effective permissions · Tenants & quotas) | `/admin/users`, `/admin/roles`, `/admin/tenants` (new) | any of `user.manage`, `role.view`; quotas tab: `settings.view` | [EXISTING] + [NEW] |
| 18 | Administration | **Settings** | `/settings` | `settings.view` | [EXISTING] |

Same count as today (18) while adding Reservations, Approvals, reservation grants and policy, and removing four duplicates (Node Definitions, Integration Health, VPN Sessions and Roles become tabs of their domain item). The `/welcome` link farm and the `AdminSubnav` strip are retired as navigation (routes stay valid).

### 6.3 Secondary navigation patterns

| Pattern | Use | Rules |
|---|---|---|
| **Object page tabs** | Scenario, Range, Run, Evidence, Platform, Definition, Charter | Kit `Tabs` (full ARIA pattern); `?tab=` in the URL; tab labels carry counts only when meaningful (Runs 3) |
| **List page tabs** | Catalog, Virtualization, Integrations, Users & roles, Access | Same component; each tab is a deep-linkable view |
| **Inspector panel** (right, 360 px, resizable 320–480) | Selecting a row in dense lists (VMs, IPs, audit events, test cases); canvas selection | Non-modal; Esc returns focus to the row; replaces most drawers |
| **Drawer** | Quick create/inspect that must not lose list context (template instantiate, connection usage) | Modal, focus-trapped; S/M/L widths |
| **Dialog** | Confirmations and short forms (≤ 6 fields) | Never for multi-section forms |
| **Full-page flow** | Long creation (custom node, POC charter, add platform) | Stepper + summary rail; draft-safe |
| **Stage flow** | Order-sensitive procedures (POC gates, closeout, range lifecycle) | Shows locked/next/completed; never re-orders (non-negotiable 6) |

### 6.4 Breadcrumbs and titles

- Breadcrumb = Area › List › Object › Tab, generated from route meta + a resolver that loads the object name; IDs appear in mono on hover with copy.
- One H1 per page (the object name or list name); the top bar shows breadcrumbs, not a second title (UX-052).
- `document.title` = "Object — List — AutoInfra" (e.g. "lab-ips-01 — Ranges — AutoInfra").

### 6.5 URL scheme: old route → new location (nothing lost)

All 45 existing route records remain valid and render the same component (e2e safe). New routes are additive. Optional canonical aliases (e.g. `/catalog/templates`) can be added later with redirects; they are not required.

| # | Existing route | New location (rail › tab) | URL change | Notes |
|---|---|---|---|---|
| 1 | `/sign-in` | Sign in | Kept | SSO button [PLANNED T65] |
| 2 | `/forbidden` | Forbidden | Kept | Shows missing permission in plain language |
| 3 | `/welcome` | Home › My work (no `dashboard.view`) | Kept | Replaces module cards |
| 4 | `/` | → Home | Kept | Redirect evaluated after auth init (UX-030) |
| 5 | `/:pathMatch(.*)*` | Not found | Kept | `route_not_found` shown as secondary code |
| 6 | `/dashboard` | Home (operations overview) | Kept | `?tenant=` kept |
| 7 | `/virtualization` | Virtualization › Overview | Kept | `?tab=overview\|inventory\|networks\|ipam` added; existing filter params kept |
| 8 | `/scenarios` | Scenarios | Kept | |
| 9 | `/scenarios/templates` | Catalog › Templates | Kept | `?tab=nodes` → Catalog › Custom nodes |
| 10 | `/scenarios/:id` | Scenario object page | Kept | `?tab=overview\|revisions\|ranges\|sharing\|activity` |
| 11 | `/designer` | Designer (new/blank or last) | Kept | `?scenario=`, `?revision=` kept |
| 12 | `/designer/revision/:revisionId` | Revision viewer (read-only canvas) | Kept | |
| 13 | `/designer/:scenarioId` | Designer › Edit | Kept | `?mode=live&range=<ins_…>` selects Live mode |
| 14 | `/designer/:pathMatch(.*)*` | Designer | Kept | Legacy `#/revision/…` still honoured |
| 15 | `/instances` | Ranges | Kept | Existing filters kept; legacy ranges merged in |
| 16 | `/instances/:id` | Range workspace | Kept | `?tab=overview\|topology\|nodes\|access\|runs\|activity\|reservation\|sharing` |
| 17 | `/knowledge` | Knowledge | Kept | |
| 18 | `/knowledge/:id` | Knowledge entry (reader) | Kept | |
| 19 | `/knowledge/:id/edit` | Knowledge entry (editor) | Kept | |
| 20 | `/operations` | → first permitted Evaluate item | Kept | |
| 21 | `/operations/testcases` | Test cases | Kept | `?case=<id>` opens inspector; `?range=` preselects resolve target |
| 22 | `/operations/runs` | Runs | Kept | `?planId=`, `?reservationId=`, `?rangeId=` kept |
| 23 | `/operations/runs/:id` | Run console | Kept | `?tab=timeline\|approvals\|monitors\|evidence` |
| 24 | `/operations/evidence` | Evidence | Kept | Run picker replaces typed ID |
| 25 | `/operations/evidence/:runId` | Evidence inspector | Kept | |
| 26 | `/operations/poc` | POC programs | Kept | |
| 27 | `/operations/poc/charters/:id` | POC charter workspace | Kept | `?stage=charter\|session\|bakeoff\|vendor\|closeout` replaces sessionStorage-only state |
| 28 | `/admin` | → first permitted admin item | Kept | |
| 29 | `/admin/users` | Users & roles › Users | Kept | |
| 30 | `/admin/roles` | Users & roles › Roles | Kept | `?tab=roles\|assignments\|effective\|catalog` |
| 31 | `/admin/connections` | Integrations › Connections | Kept | |
| 32 | `/admin/health` | Integrations › Health | Kept | |
| 33 | `/admin/definitions` | Catalog › Node definitions | Kept | `?tab=packages\|platform-templates` |
| 34 | `/admin/vpn` | Access › VPN sessions | Kept | `?tab=grants` [BACKEND-ONLY] |
| 35 | `/admin/audit` | Audit & policy › Audit | Kept | `?tab=policy` [BACKEND-ONLY] |
| 36 | `/accept-invitation` | Accept invitation / reset | Kept | public |
| 37 | `/settings` | Settings | Kept | Directory shows settings only; admin links become "see also" |
| 38 | `/settings/setup-checklist` | Settings › Setup checklist (also a Home panel for admins) | Kept | |
| 39 | `/settings/environment-status` | Settings › Environment & restart status | Kept | |
| 40 | `/settings/allowed-file-types` | Settings › Allowed file types | Kept | |
| 41 | `/settings/virtualization` | Virtualization › Platforms | Kept | Rendered inside Virtualization tabs when reached from the rail |
| 42 | `/settings/virtualization/new` | Add platform wizard (full page) | Kept | |
| 43 | `/settings/pages/:pageId` | → settings page | Kept | |
| 44 | `/settings/:pageId` | Settings page | Kept | Appendix C maps the 33 directory links |
| 45 | `/settings/:unmatched(.*)+` | Settings (not found state) | Kept | |

**New routes**

| Route | Screen | Tag |
|---|---|---|
| `/approvals` | Approvals inbox (S-07) | [NEW] (+ reservations [BACKEND-ONLY]) |
| `/reservations`, `/reservations/:id` | Reservations list/queue and detail (S-28, S-29) | [BACKEND-ONLY] |
| `/ranges/:id` | API/CLI-provisioned range detail (S-27) | [BACKEND-ONLY] |
| `/virtualization/platforms/:id` | Platform object page (S-42) | [BACKEND-ONLY] |
| `/admin/tenants` | Tenants & quotas (S-56) | [NEW] |
| `/admin/platform-health` | Platform health & reconcile console (S-49) | [NEW] (partly needs backend) |

### 6.6 RBAC gating rules

| Rule | Implementation (no backend change) |
|---|---|
| G1 — Not permitted → not rendered (A4.1) | Rail items, tabs, actions and palette commands use `hasPermissions(perms, mode)`; routes keep `meta.requiredPermissions` |
| G2 — Permitted but ineligible → disabled + inline reason | State-dependent (e.g. Launch before approval), self-approval ("You submitted this; a different approver is required"), quarantine lift by the stopper |
| G3 — Conditional permissions | `range.connect`, `range.reset`, `run.create`, `run.start`, `access.request`, `vendor.management_access` come back as `conditional`; show the action on objects where the user is a reservation member inside the window, otherwise G2 reason "Only members of this reservation can…" |
| G4 — Admin ≠ approver | `platform_admin` lacks every restricted approver permission; never infer approve rights from admin status |
| G5 — Approver roles cannot be granted in the UI | Role builder disables restricted permissions with the reason (exists); Assign dialog never lists approver-grade built-ins |
| G6 — Tenant opacity | No cross-tenant counts or "access denied" hints; a foreign object renders the same Not found as a missing one |
| G7 — Platform aggregates | Hosts, datastores, platforms, unmanaged VMs only for platform admins (A4.4) |
| G8 — "Why can't I?" | Optional popover on disabled actions, backed by `GET /auth/me/effective-permissions` (exists) |
| G9 — Destructive and high-impact actions | Always via ConfirmDialog; type-to-confirm for teardown/force-cleanup/delete; reason field for stop/quarantine/lift/reject |

---

## 7. Complete screen inventory

Priority: **P0** shell/foundation, **P1** core journey, **P2** operations, **P3** governance/admin, **P4** backend-only additions (matches §10 phases). API paths are `/api/v1`-relative. Personas: PA platform admin, TA tenant admin, RO range operator, TR trainer/author, EV evaluator, TN trainee, AP approver (security/network/template/test owner), AU auditor, KC knowledge curator, VO vendor operator.

### 7.1 Screens

| ID | Screen | IA area | Purpose | Persona | Key components | Data sources (existing endpoints) | Tag | Maps from | Pri |
|---|---|---|---|---|---|---|---|---|---|
| S-01 | Sign in | Global | Password sign-in, expired-session return | All | FormField, ErrorBanner | `POST /auth/sign-in`, `GET /auth/me` | [EXISTING] | `/sign-in` | P0 |
| S-02 | Accept invitation / reset | Global | Redeem token, set password | Invitee | FormField, password rules | `POST /auth/accept-invitation`, `/auth/complete-reset` | [EXISTING] | `/accept-invitation` | P3 |
| S-03 | Forbidden / Not found | Global | Explain missing permission / missing object | All | EmptyState, code text | — | [EXISTING] | `/forbidden`, catch-all | P0 |
| S-04 | Home — operations overview | Home | Health, capacity, attention, my approvals | PA, TA, RO | Panel grid, Stat, Sparkline, ResourceGauge, EntityLink lists, LiveIndicator | `GET /dashboard`, SSE `/dashboard/stream`, `GET /instances` | [EXISTING] | `/dashboard` | P2 |
| S-05 | Home — my work | Home | My drafts, ranges, access, requests (no `dashboard.view`) | TR, TN, VO, viewer | EntityLink lists, ExpiryCountdown | `GET /scenarios`, `/instances`, `/instances/{id}/access` | [NEW] (replaces cards) | `/welcome` | P1 |
| S-06 | Command palette | Global | Jump/search/act by keyboard | All | CommandPalette | list endpoints with `q` | [NEW] | — | P0 |
| S-07 | Approvals inbox | Governance | Everything awaiting my decision + my requests | AP, RO, TA, authors | ApprovalCard, DataTable, Inspector, filters by type | `GET /scenarios` (in_review), `/definitions`, `/runs`, `/poc/charters`, `/poc/reservations/{id}/vendor-access`, `/reservations` | [NEW] (+ reservations [BACKEND-ONLY]) | 7 surfaces (J7) | P1 (v1) / P3 (full) |
| S-08 | Jobs tray | Global | Track async operations | All | JobRow, ProgressBar | `GET /jobs/{id}` | [NEW] | toasts | P0 |
| S-09 | User menu & preferences | Global | Password, theme, density, shortcuts, sign out | All | Menu, Dialog | `POST /auth/change-password`, `/auth/sign-out` | [EXISTING] relocated | top-bar buttons | P0 |
| S-10 | Scenarios | Design | Catalogue, filters, bulk actions | TR, RO | DataTable, FilterBar, StatusPill, OverflowMenu | `GET /scenarios`, import/export/duplicate/archive/restore/delete | [EXISTING] | `/scenarios` | P1 |
| S-11 | Scenario object page | Design | Overview, revisions & diff, ranges, sharing, activity, decisions | TR, AP | ObjectHeader, Tabs, DiffView, ApprovalCard, PropertyGrid | `GET/PATCH /scenarios/{id}`, `/revisions`, `/diff`, `/diagnostics`, `/submit`, `/withdraw`, `/approve`, `/reject`, `/sharing`, `/transfer` | [EXISTING] (+ transfer [BACKEND-ONLY]) | `/scenarios/:id` | P1 |
| S-12 | Designer — Edit mode | Design | Author topology | TR | Canvas, NodeCard, TypedEdge, NodeCreator, Outline, Inspector, ProblemsPanel, CanvasToolbar | `/definitions/palette`, `/templates*`, `/scenarios/{id}/draft`, `/layout`, `/topologies/validate`, `/scenarios/{id}/diagnostics` | [EXISTING] | `/designer`, `/designer/:scenarioId` | P1 |
| S-13 | Designer — Live mode | Design/Operate | Runtime overlay and in-canvas lifecycle (A3 item 4) | TR, RO | RuntimeBadge, RangeActions, ExecutionsPanel | SSE `/instances/{id}/stream`, `/instances/{id}/status`, `/executions`, lifecycle POSTs | [EXISTING] | designer exec bar | P1 |
| S-14 | Revision viewer | Design | Read-only canvas of an approved revision | TR, AP, AU | Canvas (read-only), DiffView | `GET /revisions/{id}` | [EXISTING] | `/designer/revision/:id` | P1 |
| S-15 | Catalog — Templates | Design | Browse and instantiate templates | TR | DataTable/compact cards, TemplateInstantiate drawer, SafetyClassBadge | `GET /templates`, `POST /templates/{id}/preview`, `/scenarios` | [EXISTING] | `/scenarios/templates` | P3 |
| S-16 | Catalog — Node definitions & custom nodes | Design | One list of node kinds by source (package, custom, platform template) | TR, template owner, AP | DataTable, StatusPill, Inspector | `GET /definitions`, `/custom-nodes`, submit/approve/deprecate/export/import, `POST /templates/{id}/deprecate` | [EXISTING] | `/admin/definitions`, Templates tab 2 | P3 |
| S-17 | Node definition object page | Design | Versions, schema, readme, screening, customization, approvals | TR, AP | ObjectHeader, Tabs, CodeBlock, ApprovalCard | `GET /definitions/{id}`, `/readme`, `/custom-nodes/{id}`, `/simulate-run`, `/icon` | [EXISTING] (+ icon [BACKEND-ONLY]) | inspect drawers | P3 |
| S-18 | Custom node builder | Design | Full-page stepped creation incl. pre-script / AI agent | TR | WizardStepper, SummaryRail, CodeEditor (textarea), validation report | `POST /custom-nodes/validate-script`, `/ai-plan-preview`, `/custom-nodes` | [EXISTING] (layout [NEW]; AI agent pending decision) | `CustomNodeCreatorDrawer` | P3 |
| S-19 | Ranges | Operate | All ranges by state/expiry/owner | RO, TR, TN | DataTable, StatusPill, ExpiryCountdown, LiveIndicator | `GET /instances`, `GET /ranges` (merge) | [EXISTING] (+ legacy ranges [BACKEND-ONLY]) | `/instances` | P1 |
| S-20 | Range — Overview | Operate | Lifecycle, window, owner, quick actions, health | RO, TR | ObjectHeader, LifecycleStepper, PropertyGrid, RangeActions | `GET /instances/{id}`, `/status`, extend/suspend/resume/reset/teardown/force-cleanup | [EXISTING] | `/instances/:id` | P1 |
| S-21 | Range — Topology | Operate | Live read-only canvas with node states | RO, TR | Canvas (live), RuntimeBadge | `GET /revisions/{id}`, SSE stream | [EXISTING] | designer overlay | P1 |
| S-22 | Range — Nodes & stages | Operate | Provisioning stage pipeline, component monitor, redeploy | RO | StagePipeline, DataTable, Inspector | `/instances/{id}/status`, `/customizations`, `/nodes/{node}/redeploy` | [EXISTING] | Instance detail sections | P1 |
| S-23 | Range — Access | Operate | Grants, VPN config, jump hosts, addresses, revoke | TN, RO | DataTable, SecretRefField, CopyField | `/instances/{id}/access`, `/access/{grant}/revoke`, `POST /reservations/{id}/access-grants`, `GET /access-grants/{id}/config`, `GET /reservations/{id}/access-grants` | [EXISTING] (+ list [BACKEND-ONLY]) | Instance detail Access | P1 |
| S-24 | Range — Runs & evidence | Operate/Evaluate | Runs on this range; resolve a test case here; evidence validity | TR, EV | DataTable, EvidenceValidityBadge, EntityLink | `GET /runs` (filtered), `POST /testcases/{id}/resolve`, `POST /runs` | [NEW] (composed) | — (gap UX-002) | P1 |
| S-25 | Range — Activity & executions | Operate | Executions, steps, compensation, events, audit | RO, AU | Timeline, LogViewer | `/instances/{id}/executions`, `/events`, `GET /audit` | [EXISTING] | Instance detail, ExecutionsDrawer | P1 |
| S-26 | Range — Reservation | Operate | Window, approval state, compiled plan, extend, cancel | RO, TA | PropertyGrid, StagePlan, ApprovalCard | `GET /reservations/{id}`, `/plan`, `/extend`, `/cancel` | [BACKEND-ONLY] | — | P4 |
| S-27 | API/CLI range detail | Operate | Ranges provisioned outside Instances: provision, teardown, reconcile | RO | ObjectHeader, ReconcileReport | `GET /ranges/{id}`, `POST /ranges`, `/teardown`, `/reconcile`, `/reset` | [BACKEND-ONLY] | — | P4 |
| S-28 | Reservations | Operate | Book a window; approval queue | RO, TA, TR | DataTable, Calendar-less WindowPicker, ApprovalCard | `GET/POST /reservations`, `/approve`, `/reject` | [BACKEND-ONLY] | — | P4 |
| S-29 | Reservation detail | Operate | Decision context with plan stages | RO, TA | ObjectHeader, StagePlan | `GET /reservations/{id}`, `/plan` | [BACKEND-ONLY] | — | P4 |
| S-30 | Access | Operate | Tenant VPN sessions; reservation grants oversight | TA, RO | DataTable, LiveIndicator, Inspector | `GET /vpn/sessions`, `/{id}`, `/revoke`; `GET /reservations/{id}/access-grants`, `DELETE /access-grants/{id}` | [EXISTING] (+ [BACKEND-ONLY]) | `/admin/vpn` | P2 |
| S-31 | Test cases | Evaluate | Catalogue with control/safety filters | EV, TR, test owner | DataTable, SafetyClassBadge, Inspector | `GET /testcases`, `/testcases/{id}` | [EXISTING] | `/operations/testcases` | P1 |
| S-32 | Test case inspector + resolver | Evaluate | Explain the stimulus plan against a chosen range | EV, TR | Inspector, RangePicker, ResolutionResult (resolved/needs_authoring/rejected verbatim) | `POST /testcases/{id}/resolve` | [EXISTING] | drawer + resolve modal | P1 |
| S-33 | Runs | Evaluate | Runs by state; emergency stop | EV, RO, AP | DataTable, StatusPill, DangerAction | `GET /runs`, `POST /runs/{id}/stop` | [EXISTING] | `/operations/runs` | P1 |
| S-34 | Run console | Evaluate | Manifest & approvals, start, phases, monitors, containment | EV, AP, RO | ObjectHeader, HashText, ApprovalCard, Timeline, EmergencyPanel | `GET /runs/{id}`, `/approve`, `/start`, `/stop`, `/timeline`, quarantine, emergency-disconnect, `/evidence/recover` | [EXISTING] | `/operations/runs/:id` | P1 |
| S-35 | Evidence | Evaluate | Packages by validity | AU, EV | DataTable, EvidenceValidityBadge, RunPicker | `GET /runs` | [EXISTING] | `/operations/evidence` | P1 |
| S-36 | Evidence & scorecard inspector | Evaluate | Re-verified manifest, entries, expected vs observed, export, recover | AU, EV | HashText, PropertyGrid, DataTable, ChartWithTable | `GET /runs/{id}/evidence`, `/scorecard`, `/evidence/export`, `/evidence/recover` | [EXISTING] | `/operations/evidence/:runId` | P1 |
| S-37 | POC programs | Evaluate | Charters by state | EV, AP | DataTable, StatusPill | `GET /poc/charters` | [EXISTING] | `/operations/poc` | P3 |
| S-38 | POC charter workspace | Evaluate | Stage flow: charter & approvals → session & gates → bake-off → vendor JIT → closeout | EV, AP, VO | StageFlow, ApprovalCard, ChecklistStep, GateStage | 35 `/poc/*` routes, `POST /poc/charters/{id}/reject` | [EXISTING] (+ reject [BACKEND-ONLY]) | `/operations/poc/charters/:id` | P3 |
| S-39 | Bake-off comparison | Evaluate | Compare candidates on one pinned manifest | EV | ComparisonTable, EvidenceValidityBadge | `GET /poc/bakeoffs/{id}`, `/compare` | [EXISTING] | charter tab 3 | P3 |
| S-40 | Virtualization — Overview | Infrastructure | Capacity, utilization, issues, events | PA, RO | Panel grid, TimeRangePicker, LineChart+table, MeterBar, SimulatedBadge | `/virtualization/summary`, `/utilization`, `/issues`, `/events`, SSE | [EXISTING] | `/virtualization` tab 1 | P2 |
| S-41 | Virtualization — Inventory | Infrastructure | Tree + Hosts / Datastores / VMs tables | PA | TreeView, DataTable, Inspector | `/virtualization/tree`, `/hosts`, `/vms`, `/datastores` | [EXISTING] (+ datastores [BACKEND-ONLY]) | Overview panels | P2 |
| S-42 | Platform object page | Infrastructure | Clusters, hosts, datastores, issue counts, poll status | PA | ObjectHeader, Tabs, PropertyGrid | `GET /virtualization/platforms/{id}` | [BACKEND-ONLY] | — | P4 |
| S-43 | Virtualization — Networks | Infrastructure | vSwitch / dSwitch / port groups / VLANs | PA, RO | DataTable, FilterBar | `GET /virtualization/networks` | [EXISTING] | tab 2 | P2 |
| S-44 | Virtualization — IPAM | Infrastructure | Subnets, address tracker, planner, conflicts, user ranges | PA, RO | DataTable, IpRangeBar, Inspector, Dialog | 14 `/virtualization/ipam/*` routes + `GET /ipam/user-ranges` | [EXISTING] (+ user ranges [BACKEND-ONLY]) | tab 3 | P2 |
| S-45 | Virtualization — Platforms | Infrastructure | Registry, poll, enable/disable, edit, delete, test | PA | DataTable, OverflowMenu | `/virtualization/platforms*`, `/platforms/{id}/test` | [EXISTING] (+ test [BACKEND-ONLY]) | `/settings/virtualization` | P2 |
| S-46 | Add platform wizard | Infrastructure | Type → connection & credential → metrics & polling | PA | WizardStepper, SecretRefField | `/virtualization/platform-types`, `/probe`, `/platforms`, `/connections`, `/settings/status` | [EXISTING] (New credential [PLANNED T72]) | `/settings/virtualization/new` | P2 |
| S-47 | Integrations — Health | Infrastructure | Health board, history, check now, maintenance | PA, TA, RO | DataTable, StatusPill, Sparkline, LiveIndicator | `/integrations*` | [EXISTING] | `/admin/health` | P2 |
| S-48 | Integrations — Connections | Infrastructure | Connections, test, rotate, usage, delete guard | PA, TA | DataTable, SchemaForm, SecretRefField | `/connection-types`, `/connections*` | [EXISTING] | `/admin/connections` | P2 |
| S-49 | Platform health & reconcile | Infrastructure | Deployment checks, orphan/drift reports, sweep | PA, RO | Checklist, ReconcileReport | `POST /ranges/{id}/reconcile`, `GET /health`, `/settings/status`, `/integrations` | [NEW] (deployment-wide checks [PLANNED]: need endpoints) | CLI `health`, `reconcile` | P4 |
| S-50 | Knowledge library | Library | Browse four kinds | All with `knowledge.view` | Tabs (with counts), DataTable/compact cards, FilterBar | `/knowledge/entries`, `/entries/counts` | [EXISTING] (+ counts [BACKEND-ONLY]) | `/knowledge` | P3 |
| S-51 | Knowledge entry | Library | Read/edit per kind, versions, sharing, use/launch | KC, TR | Kind reader/editor, ShareDialog, Launch wizard | `/knowledge/entries/{id}*`, `/related`, `DELETE /knowledge/uploads/{id}` | [EXISTING] (+ related, abort [BACKEND-ONLY]) | `/knowledge/:id(/edit)` | P3 |
| S-52 | Audit & policy — Audit | Governance | Search, inspect, export | AU, PA, TA | FilterBar (single), DataTable, Inspector | `GET /audit` | [EXISTING] | `/admin/audit` | P3 |
| S-53 | Audit & policy — Policy | Governance | Active policy bundle version + hash; quota usage later | AU, TA | PropertyGrid, HashText | `GET /policy` | [BACKEND-ONLY] (quota usage [PLANNED]: no API) | — | P4 |
| S-54 | Users | Administration | Invite, edit, disable, reset, sessions | PA, TA | DataTable, Drawer, InviteLinkPanel | `/users*` | [EXISTING] | `/admin/users` | P3 |
| S-55 | Roles, assignments & effective permissions | Administration | RBAC with explanations | PA, TA | Tabs, PermissionMatrix, Dialog | `/rbac/*`, `/auth/me/effective-permissions` | [EXISTING] | `/admin/roles` | P3 |
| S-56 | Tenants & quotas | Administration | Tenants known to the platform and their quotas vs capacity | PA | DataTable, ResourceGauge, QuotaEditor | `GET/PUT /settings/{tenant-quota key}`, `GET /dashboard` (capacity), `GET /users` (tenants) | [NEW] (no tenant-list API: derived — unverified completeness) | `TenantQuotasEditor` in a setting row | P3 |
| S-57 | Settings home | Administration | Directory of settings only, with filter | PA | SettingsDirectory | `GET /settings`, `/settings/status` | [EXISTING] | `/settings` | P3 |
| S-58 | Settings page | Administration | Schema-driven rows, source/apply badges, before/after confirm | PA | SettingRow, ConfirmDialog, RestartBanner | `GET/PUT/DELETE /settings/{key}` | [EXISTING] | `/settings/:pageId` | P3 |
| S-59 | Setup checklist | Administration | Readiness with fixes | PA | ChecklistStep | `GET /settings/status` | [EXISTING] | `/settings/setup-checklist` | P3 |
| S-60 | Environment & restart status | Administration | Effective config, overridden env, storage warning | PA | PropertyGrid, InlineAlert | `GET /settings`, `/settings/status` | [EXISTING] | `/settings/environment-status` | P3 |
| S-61 | Allowed file types | Administration | Knowledge upload policy | PA, KC | DataTable | `GET /settings/status` | [EXISTING] | `/settings/allowed-file-types` | P3 |
| S-62 | SSO sign-in | Global | OIDC sign-in option | All | Button, ErrorBanner | — | [PLANNED] T65 / D9 | — | Gated |
| S-63 | Readiness (go/no-go) | Operate | Pre-event checklist from range, approvals, integrations, quarantine | RO, EV | ChecklistStep | existing reads only | [NEW] (optional; runbook `pre-event-readiness.md`) | — | P4 |

Every current screen is covered: Sign-in, Welcome, Forbidden/Not found, Accept invitation, Dashboard, Virtualization (3 tabs), Scenarios, Templates gallery, Scenario detail, Designer (3 routes), Instances, Instance detail, Knowledge library/entry, Test cases, Runs, Run console, Evidence (2), POC list, POC charter, Users, Roles, Connections, Integration health, Node definitions, VPN sessions, Audit, Settings home/page, Setup checklist, Environment status, Allowed file types, Virtualization platforms, Add-platform wizard.

### 7.2 Key dialogs, drawers and wizards

| ID | Overlay | Type | Replaces / consolidates | Tag |
|---|---|---|---|---|
| D-01 | Launch range | Wizard dialog (3 steps: window · target · variables & pre-flight) | `LaunchDialog`, `LaunchInstanceModal`, `LaunchEntryModal` | [EXISTING] merged |
| D-02 | Extend window | Dialog (2-step with conflict message) | Instance detail extend | [EXISTING] |
| D-03 | Confirm (default / danger / type-to-confirm / with reason) | Dialog | `ConfirmDialog` + designer `pendingConfirm` | [EXISTING] |
| D-04 | Decision (approve / reject with reason; shows hash + missing roles) | Dialog | Scenario decision modal, run approve, charter approve, vendor approve | [EXISTING] + reject [BACKEND-ONLY] |
| D-05 | Resolve against range | Inspector section → result panel | Resolve-plan modal | [EXISTING] |
| D-06 | New run from plan | Dialog with range + plan pickers | New-run modal | [EXISTING] |
| D-07 | Emergency stop / emergency disconnect / quarantine lift | Danger dialog with reason | Run console controls | [EXISTING] |
| D-08 | Force clean-up (type instance ID) | Danger dialog | Instance detail | [EXISTING] |
| D-09 | Template instantiate (variables, preview, create) | Drawer | Gallery drawer + designer TemplatesGallery | [EXISTING] merged |
| D-10 | Node creator (palette, opens on Tab/N) | Canvas side panel | `NodeCreator.vue` | [EXISTING] |
| D-11 | Connect ports (keyboard alternative) | Dialog | `ConnectDialog.vue` | [EXISTING] |
| D-12 | Open scenario | Command-palette scope | `OpenDialog.vue` | [EXISTING] merged into S-06 |
| D-13 | Import / export package | Dialog | `ImportExportDialog.vue`, Scenarios import/export modals | [EXISTING] merged |
| D-14 | Revisions & diff | Scenario tab + canvas side panel | `RevisionsDialog.vue`, Scenario detail section | [EXISTING] merged |
| D-15 | Keyboard shortcuts | Dialog | `ShortcutsDialog.vue` | [EXISTING] |
| D-16 | Share (audience + right) | Dialog | Scenario sharing, `ShareEntryModal`, instance sharing | [EXISTING] merged |
| D-17 | Transfer ownership | Dialog with member picker | — | [BACKEND-ONLY] |
| D-18 | Invite user + invitation link panel | Dialog | Invite modal + token reveal | [EXISTING] |
| D-19 | Role editor / assign role | Dialog | RolesView modals | [EXISTING] |
| D-20 | Connection editor (SchemaForm) / rotate secret / usage | Dialog / drawer | ConnectionsView | [EXISTING] |
| D-21 | Maintenance mode / history | Dialog / inspector | IntegrationHealthView | [EXISTING] |
| D-22 | Subnet editor / split / resolve conflict / auto-assign | Dialog | IPAM modals | [EXISTING] |
| D-23 | Upload definition package + screening report | Dialog → object page | DefinitionsView upload | [EXISTING] |
| D-24 | Publish scenario (3 steps) / new version | Wizard dialog | `PublishScenarioWizardModal`, `NewVersionModal` | [EXISTING] |
| D-25 | VPN client configuration | Dialog with copy/download | Instance detail modal | [EXISTING] |
| D-26 | Change password | Dialog (from user menu) | ShellLayout inline modal | [EXISTING] |
| D-27 | Settings save (before/after) | Dialog | SettingsPageView confirm | [EXISTING] |
| D-28 | Command palette | Overlay | — | [NEW] |
| D-29 | Approvals popover / Jobs tray | Popover | — | [NEW] |
| D-30 | Book reservation | Dialog / full page | — | [BACKEND-ONLY] |

---

## 8. Reusable component inventory (target library)

**Build rules.** All components are built in-house with Vue 3 SFCs + CSS custom properties (no new dependencies, CSP-safe, no runtime CSS-in-JS). They live in `shell/components/` (exported through the Shell SDK barrel `shell/index.ts`) and **accept and forward `data-testid`/`testId` props** so existing hooks are preserved verbatim; where a component replaces markup that carried a testid, the same testid lands on the equivalent element. Designer class hooks used by e2e (`.node-card`, `.edge-chip`, `.sticky`) are kept.

### 8.1 Foundations

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| Tokens (`tokens.css`) | Semantic colour, type, space, radius, elevation, z, motion (§9) | `--cr-*` (shell.css:7-120), legacy `styles.css:3-27`, designer re-maps | light / dark; compact / comfortable | Contrast-checked pairs; `color-scheme` per theme |
| Theme & density provider | Apply `data-theme` (light/dark/system) and `data-density` | `shell/composables/theme.ts` | system follows `prefers-color-scheme` | Respects `prefers-reduced-motion`, `forced-colors` |
| Icon | Original inline-SVG set, 16/20 px | `ShellIcon.vue`, `designer/components/Icon.vue` | size 16/20; stroke 1.5/1.75 | `aria-hidden` unless labelled |
| Layout utilities | Stack, Cluster, Grid, Split, Inset classes | ≈1,328 inline styles (layout/typography) | gap scale | — |
| Text utilities | `cr-text-{xs…2xl}`, `cr-mono`, `cr-num` (tabular) | 17 literal font sizes | weight 400/500/600 | Min 11 px |

### 8.2 Layout and shell

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| AppShell | Grid: top bar, rail, main, optional inspector | `ShellLayout.vue` (fixes UX-001) | rail expanded/collapsed; canvas mode | Skip link, `<main tabindex=-1>`, landmarks |
| TopBar | Mark, tenant, breadcrumbs, search, jobs, inbox, help, user | `ShellLayout.vue:228-298`, designer `TopBar.vue` brand area | single / multi-tenant; platform scope | Buttons labelled; counts in accessible names |
| Rail / NavGroup / NavItem | Grouped, permission-filtered navigation | rail in `ShellLayout`, `AdminSubnav.vue`, `ScenariosSubnav.vue` | active, collapsed, badge | `aria-current`, `aria-expanded` on groups |
| PageHeader | H1, status, primary action, Actions menu | ad-hoc `cr-page-header` + inline styles | list / object | One H1 per page |
| ObjectHeader | Object name, type icon, mono ID + copy, status, key facts, actions | run/instance/scenario headers | compact on scroll | ID copy button labelled |
| Panel | Grafana-like container: title, info, live/stale state, actions, body | dashboard/virtualization cards (`cr-dash-*`, `cr-virt-*`) | loading, empty, error, stale, collapsed | Heading level prop; region label |
| SplitPane / Inspector | Resizable right panel bound to selection | SlideDrawer used for inspect; designer `side-panel` | open/closed, width 320–480 | Resizer is a keyboard-operable separator |
| Toolbar | Grouped actions with overflow | designer toolbar, page action rows | dense / labelled | `role=toolbar`, arrow-key roving |

### 8.3 Navigation

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| Tabs | Section/object tabs with URL sync | kit `Tabs.vue` (extend) + 6 hand-rolled sets (UX-019) | with counts, overflow | ARIA tabs, roving tabindex, arrows/Home/End |
| Breadcrumbs | Area › List › Object › Tab | `SettingsBreadcrumb.vue`, Knowledge hand-built crumb | truncation | `nav[aria-label=Breadcrumb]`, `aria-current` |
| TenantSwitcher | Change active tenant | top-bar `<select>` | single (static), multi, platform scope | Combobox pattern |
| CommandPalette | ⌘K jump/search/act | — | scopes: go to, objects, actions | Dialog + listbox, type-ahead, Esc |
| SegmentedControl | Small mode switches (time window, Edit/Live) | expiry threshold control, theme toggle | — | Radio group semantics |
| Pagination | Offset/limit for list envelopes | DataTable paging | compact | Labelled buttons; page size select themed |

### 8.4 Data display

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| DataTable v2 | Sortable, paged, selectable tables with sticky header, sticky first/actions columns, column chooser, density, row overflow menu, inspector binding | `DataTable.vue` + 31 raw `<table>` in 21 files (e.g. `EvidenceView.vue:319`, `VirtualNetworksPanel.vue`, `InstanceDetailView.vue`) | loading (skeleton rows), empty (first-run / filtered), error, partial | Caption, `aria-sort`, keyboard rows (fixes UX-020), row actions reachable |
| PropertyGrid | Label/value pairs, copyable values | inline `dl`/grids in detail views | inline edit (optional), mono values | `dl` semantics |
| StatusPill | Status with icon + label + tone | `StatusBadge.vue` + `statusMeta.ts`, `.badge`/`.status` legacy | tone × emphasis (subtle/solid/outline); sizes | Never colour-only; text label always present |
| EntityLink | Typed reference chip to any object | raw IDs and ad-hoc RouterLinks | with status, compact | Link text = name; ID in description |
| IdText / HashText | Mono ID or digest, truncate middle, copy, verify state | `<code>` usages | verified / mismatch / unknown | Copy button labelled; full value in `title` and on focus |
| RelativeTime | "4 min ago" with absolute on hover/focus | formatters in 3 features | live-updating | `<time datetime>` |
| Timeline | Phase/step/event sequence | run phase timeline, instance step timeline, executions | vertical / compact; exception branch | Ordered list semantics |
| LogViewer | Streaming events/log lines with filter and pause | events & alarms panel, instance events | live / paused / ended | `role=log`, pause control |
| Stat | Single value with unit, delta, threshold tone | KPI tiles (`DashboardKpiGrid.vue`) | normal / warning / danger / no data | Value + unit read together |
| Sparkline | Inline trend | kit `Sparkline.vue` (unused today) | with threshold line | Has text summary |
| LineChart | Time series with table alternative | kit `LineChart.vue` | 1–8 series, thresholds | "View as table" fixed (UX-001 cause) |
| MeterBar / ResourceGauge | Used/allocated/quota vs capacity | kit `MeterBar.vue`, dashboard capacity bars | thresholds; over-quota | Text "48 / 64 vCPU (75%)" |
| TreeView | Inventory tree | kit `TreeView.vue` | lazy load, counts | Tree pattern (exists) |
| DiffView | Graph/structural diff | Scenario detail diff, `RevisionsDialog` | added/removed/changed | +/−/~ glyphs, not colour only |
| CodeBlock | Read-only YAML/JSON/script | `.code` (styles.css:235), readme views | wrap / no-wrap, copy | Scrollable region labelled |

### 8.5 Inputs and forms

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| Button | primary / secondary / ghost / danger / icon; sm/md/lg | `.cr-btn*` (448) + designer `.btn`/`.icon-btn` (40) | loading, disabled + reason | Min target 24 px (28 default); icon buttons have `aria-label` + tooltip |
| OverflowMenu / MenuButton | Row and object actions | up to 6 inline row buttons (`ScenariosListView.vue:538-590`, `ConnectionsView.vue:650+`) | danger items last, separated | Menu pattern |
| SplitButton | "New ▾" patterns | kit `SplitButton.vue` | — | Menu button |
| FormField | Label above, required marker, help, error + code | kit `FormField.vue`, IPAM bare labels (UX-012) | horizontal (settings rows) / vertical | Generated ids, `aria-describedby`, `aria-invalid` |
| TextField / TextArea / NumberField | Inputs | global `input` rules (`styles.css:162`) | prefix/suffix units, mono | Themed native controls (`color-scheme`) |
| Select | Native select styled | raw `cr-select` | — | Native semantics |
| EntityPicker (Combobox) | Search and pick ranges, runs, plans, users, scenarios | free-text ID inputs (`TestCasesView.vue:757-768`, `EvidenceView.vue:296-311`, POC CSV fields) | async, multi, recent | Combobox + listbox pattern |
| TagInput | Chips | kit `TagInput.vue` | — | Exists |
| Checkbox / RadioCard / Switch | Choices | ad-hoc | RadioCard for modes (customization mode) | Native inputs underneath |
| WindowPicker | Start + end **or** duration with presets | 3 launch dialogs' time fields | conflicts shown inline | Labelled groups |
| TimeRangePicker | 1h/24h/7d/30d shared panel range | virtualization range toggle | live / fixed | Radio group |
| FilterBar | Search + filters + saved query in URL | per-page filter rows; Audit dual filters (UX-033) | compact / expanded, chips of active filters | Labelled controls; result count live region |
| FileDropzone | Upload with size pre-check | kit `FileDropzone.vue` | progress, cancel (server abort [BACKEND-ONLY]) | Button alternative |
| SchemaForm | JSON-Schema subset forms (inspectors, connections, launch variables) | `SchemaForm.vue` (keep engine, re-skin) | compact inspector layout | Uses FormField |
| SecretRefField | `secret://` reference + resolution status, never a value | wizard/connection credential fields | resolves / unresolved / env var names | No value ever rendered or stored |

### 8.6 Overlays

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| OverlayManager | Stack, focus trap, inert background, Esc to top-most, teleport | logic in `ModalDialog.vue`, `SlideDrawer.vue`, designer `.modal-backdrop` (UX-009/010) | — | Core of WCAG fixes |
| Dialog | Short tasks | `ModalDialog.vue` + 6 designer custom modals | sm/md/lg | `role=dialog`, `aria-modal`, labelled, focus restore |
| ConfirmDialog | Destructive/high-impact | `ConfirmDialog.vue` (keep features) | default / danger / type-to-confirm / reason | Names object and consequence |
| Drawer | Contextual create/inspect | `SlideDrawer.vue` | S 400 / M 560 / L 720 | As Dialog |
| Popover / Tooltip | Hints and small forms | `title` attributes | tooltip on hover *and* focus | Disabled reasons never tooltip-only |
| Toast | Transient success/info; persistent errors with code | `ToastHost.vue` + designer `Toasts.vue` (UX-021) | success/info auto-dismiss; error/warning persist | `aria-live` polite/assertive; dismiss button |

### 8.7 Feedback

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| EmptyState | First-run vs filtered vs no-permission | `EmptyState.vue` (UX-050, UX-057) | with primary action; heading level prop | Correct heading order |
| LoadingState / Skeleton | Load feedback | `LoadingState.vue` (spinner only) | skeleton rows/panels | `role=status` |
| ErrorBanner / InlineAlert | Errors with stable `code`, retry | `ErrorBanner.vue` (46 files) | page / panel / field | `role=alert`; code in mono |
| LiveIndicator | Connected / reconnecting / paused / stale + last update | Pause Live, "Live stream active", Poll now variants (UX-047) | per page/panel | Status text, not just a dot |
| ProgressBar / JobRow | Long operations | job polling in 4 features | queued/running/succeeded/failed | Determinate when possible |
| DisabledReason | Inline reason under/next to a disabled action | `title`-only reasons (UX-022) | permission / state / separation-of-duties | Associated via `aria-describedby` |

### 8.8 Canvas (designer and range topology)

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| CanvasViewport | Vue Flow wrapper: grid, zoom (with %), fit, minimap theming | `Canvas.vue` | edit / live / read-only | Keyboard pan/zoom; reduced-motion fit |
| NodeCard | Role icon, name, role·plane, definition badge, diagnostics, runtime state | `NodeCard.vue` (keep `.node-card`) | selected, error, warning, unapproved, running, failed; level-of-detail by zoom | Focusable, `aria-label` with role/state (exists) |
| Port / Handle | Typed port with glyph and colour | port rows in `NodeCard` | compatible / incompatible while dragging | Port type in label |
| TypedEdge + EdgeLabel | Link pill with type and errors | `TypedEdge.vue` (keep `.edge-chip`) | selected, error, inspection-required | Pill is a button (exists) |
| NoteNode | Sticky notes | `NoteNode.vue` (keep `.sticky`) | 4 neutral tints | Editable text labelled |
| NodeCreator (palette) | Search/drag/click definitions; opens on Tab/N (A2) | `NodeCreator.vue` | categories, recents | Listbox; ↓ into list (exists) |
| Outline panel | Figma-style layer list grouped by plane/zone; problems filter | — | collapsed / expanded | Tree pattern; selection sync |
| Inspector (node/link/multi) | Sectioned properties, SchemaForm parameters, diagnostics at top | `NodeDetails.vue`, `LinkDetails.vue` | single, multi-select common fields, read-only (live) | Section headings; errors linked to fields |
| ProblemsPanel | Diagnostics list that focuses elements | `ProblemsDrawer.vue` | stale indicator | List with counts |
| CanvasToolbar | Single bar: name, save state, mode, history, validate, primary | `TopBar.vue` + `InstanceExecutionBar.vue` | edit / live | Toolbar pattern; labelled primary |
| ConnectDialog | Keyboard connection | `ConnectDialog.vue` | — | Keep |

### 8.9 Domain components

| Component | Purpose | Replaces | States / variants | A11y |
|---|---|---|---|---|
| LifecycleStepper | Primary chain of RangeState/RunState with exception branch and end condition | `ProvisioningStagePipeline.vue`, ad-hoc lifecycle bars | compact (header) / full | Ordered list; current step `aria-current=step` |
| StageFlow / ChecklistStep | Order-locked procedures (POC gates, closeout, setup checklist) | POC tabs, closeout buttons, `SetupChecklistView` | locked / next / done / failed / not applicable | Locked reason text |
| ApprovalCard | Subject, exact hash, required vs given roles, requester, decision buttons, self-approval guard | 7 approval surfaces | pending / approved / rejected / expired / revoked | Decision buttons with reasons |
| EvidenceValidityBadge | `valid` / `partial` / `invalid` / `failed` — never pass/fail | ad-hoc qualification badges | with re-verification state | Icon + label |
| SafetyClassBadge | standard_training → prohibited | existing safety badges | 4 levels | Icon + label |
| SimulatedBadge / RealInfraBadge | Disclosure per object (A4.4) | page-wide "Simulated" (UX-006) | simulated (hatched) / live infra | Text always present |
| ResourceGauge | vCPU, memory, storage, DUTs, generator ports, licences, grants vs quota | capacity bars in dashboard | within / near / over quota | Numeric text |
| IpRangeBar | Address utilisation by status in a subnet | IPAM utilisation cells | used / reserved / transient / available / conflict | Legend + table alternative |
| ExpiryCountdown | Window end with threshold warning | `ExpiryCountdownBadge.vue` | normal / warning / expired | Updates politely, not every second to SR |
| RangeActions | Suspend/resume/extend/reset/redeploy/teardown/force-cleanup with gating | Instance detail actions + `InstanceExecutionBar.vue` | per state | Confirm via D-03/D-08 |
| ResolutionResult | resolved / needs_authoring / rejected shown verbatim, no override (G6) | resolver preview | — | Reasons as list |
| ReconcileReport | Provider truth vs recorded resources | — | clean / drift / orphan | Table |
| PermissionHint | "Why can't I?" from effective permissions | — | — | Popover |
| UserChip | Display name + initials; ID on demand | `usr_…` text, "PL" initials (UX-034) | — | Name is the accessible label |

---

## 9. Recommended design system

### 9.0 Selected direction — Direction C (owner decision, 2026-12-24)

| Attribute | Direction A | Direction B | **Direction C (selected)** |
|---|---|---|---|
| Style | Modern minimalist | Infrastructure console | **Premium enterprise** |
| Inspiration | Linear | Grafana + vCenter | **Azure + Figma** |
| Theme | Light | Dark | **Both (dark and light, designed together)** |
| Accent | Indigo | Cyan-blue | **Royal blue** |
| Density | Medium | High | **Balanced** |
| Focus | Simplicity | Operations | **Professional usability** |

How Direction C refines the rest of §9 (where they differ, §9.0 wins):

- **Accent.** A royal blue family (hue ≈ 222–228°) replaces the generic blue proposal in §9.2, with white text on accent ≥ 4.5:1 in both themes and the focus ring derived from the accent. Brand red stays on the product mark only.
- **Azure portal patterns.** Resource-centric object pages with a command bar of verbs above the content, an "Essentials" summary block, tabbed blades (Overview / Monitor / Configure / Activity), resource-group-like scoping by tenant and site, a notifications and jobs flyout from the top bar, and a global search and ⌘K command palette. vCenter-style inventory trees remain for virtualization.
- **Figma patterns.** The designer is canvas-first, with a left Outline/Layers panel, a right sectioned property inspector that follows the selection, a zoom % control, and a floating minimal toolbar inside the canvas.
- **Balanced density.** The default sits between §9.4's comfortable and compact settings: 32 px table rows, 32 px controls, 13 px base text and 20 px page padding. Compact (28 px rows) stays available per user on inventory-heavy screens.
- **Premium enterprise finish.** It comes from precision, not decoration: hairline borders, a restrained two-level elevation, crisp 6 px panel radii, tabular numerals and consistent alignment. There are still no gradients, glows, glassmorphism or oversized KPI typography.
- **Linear, n8n and Grafana** (§9.12) remain secondary references for specific patterns: the approvals inbox, node-card anatomy, and time-ranged panels.

### 9.1 Principles

1. **State before decoration.** Every pixel of colour encodes state (lifecycle, health, validity, simulated); surfaces stay neutral. One accent, used only for interaction.
2. **Truth over reassurance.** Show the source and age of every status, show `needs_authoring`/rejections verbatim, never imply pass/fail for evidence, never label real infrastructure as simulated (or the reverse).
3. **Objects, then actions.** Users navigate to an object and act on it from one place (header actions + overflow); the same action never has three dialogs.
4. **Dense, not cramped.** 13 px base text, 28–36 px rows, single-line cells, detail in an inspector — information density without stacked badges or tiny type.
5. **Keyboard parity.** Every pointer action has a keyboard path (canvas included); ⌘K reaches every destination; Esc always closes exactly one layer.
6. **Order is safety.** Order-sensitive procedures (closeout, revoke-before-release, enforcement gating) are rendered as locked sequences that cannot be reordered or skipped.
7. **Theme parity.** Dark and light are designed together, checked together, and shipped together.

### 9.2 Colour tokens

Naming: `--cr-{category}-{role}[-{variant}]`. The `--cr-` prefix is kept so the migration can alias old names (§9.13). Values below are proposals; ratios computed with the WCAG 2.x relative-luminance formula.

**Neutrals and accent**

| Token | Light | Dark | Use |
|---|---|---|---|
| `--cr-bg-app` | `#f4f5f7` | `#0e1014` | Behind panels; canvas background |
| `--cr-surface-base` | `#ffffff` | `#14171c` | Panels, tables, rail, top bar |
| `--cr-surface-raised` | `#ffffff` | `#1a1e24` | Cards inside panels, node cards |
| `--cr-surface-overlay` | `#ffffff` | `#20252c` | Menus, popovers, dialogs |
| `--cr-surface-sunken` | `#eef0f3` | `#101216` | Inputs, table header, code |
| `--cr-surface-hover` | `#e9ecf0` | `#21262e` | Row/menu hover |
| `--cr-surface-selected` | `#e4eafb` | `#1b2646` | Selected row/node, active nav (blue 100 / 900) |
| `--cr-border-subtle` | `#e3e6eb` | `#242931` | Dividers (decorative) |
| `--cr-border-default` | `#d0d5dd` | `#313741` | Panel/card outlines (decorative) |
| `--cr-border-strong` | `#7f8899` | `#687182` | Input and control boundaries (≥3:1) |
| `--cr-border-focus` | `#234cc7` | `#8aa7ff` | Focus ring (blue 700 / 400) |
| `--cr-text-primary` | `#14181f` | `#e6e9ef` | Body, values |
| `--cr-text-secondary` | `#3d4554` | `#b3bac6` | Labels, secondary values |
| `--cr-text-tertiary` | `#5b6474` | `#8d96a5` | Metadata, placeholders, axis |
| `--cr-text-disabled` | `#8f97a5` | `#5f6775` | Disabled (exempt from contrast) |
| `--cr-text-link` | `#1e41a9` | `#8aa7ff` | Links, EntityLink (blue 800 / 400) |
| `--cr-accent` | `#234cc7` | `#3864e8` | Primary buttons, selection, active tab (blue 700 / 500) |
| `--cr-accent-hover` | `#1e41a9` | `#2b56d6` | Hover/pressed (blue 800 / 600) |
| `--cr-accent-fg` | `#ffffff` | `#ffffff` | Text on accent |
| `--cr-accent-subtle` | `#e4eafb` | `#1b2646` | Selected backgrounds (= surface-selected) |
| `--cr-brand` | `#c73724` | `#ff8575` | Product mark only (keeps brand red out of the action palette) |
| `--cr-canvas-dot` | `#c9ced6` | `#2a2f38` | Designer grid (decorative) |

**Royal-blue ramp (Direction C, hue 225°).** `--cr-blue-50` `#f0f4fe` · `100` `#e4eafb` · `200` `#c9d6f8` · `300` `#a5bbf5` · `400` `#8aa7ff` · `500` `#3864e8` · `600` `#2b56d6` · `700` `#234cc7` · `800` `#1e41a9` · `900` `#1b2646`. Light theme takes the accent from 700 (hover and link 800, selected 100); dark takes it from 500 (hover 600, link and focus 400, selected 900), which keeps white labels ≥ 4.5:1 and the button edge ≥ 3:1 on every dark surface. Steps 50, 200 and 300 are unassigned. The accent and focus tokens all come from this ramp; brand red stays on the product mark.

**Status families** (fg = text/icon on bg or surface; bg = subtle fill; border; solid = dots, bars, icons)

| Family | Light fg / bg / border / solid | Dark fg / bg / border / solid | Meaning |
|---|---|---|---|
| `success` | `#17663a` / `#e4f3e9` / `#a6d6b5` / `#1f8a4c` | `#6fd39a` / `#11301e` / `#25593a` / `#2ea865` | Healthy, active, approved, valid |
| `warning` | `#8a4f00` / `#fcf0da` / `#eccb88` / `#b8740b` | `#f0bd5c` / `#33260d` / `#694d15` / `#d6981d` | Needs attention or a decision; partial; stale; expiring |
| `danger` | `#b42318` / `#fde8e6` / `#f2b5ad` / `#c9372c` | `#ff8d82` / `#3a1614` / `#7a2b25` / `#e5534b` | Failed, invalid, stopped, down, conflict, rejected |
| `info` | `#0b6374` / `#e0f2f5` / `#a3d5df` / `#13849b` | `#5fc6d9` / `#0e2b32` / `#1d5965` / `#27a2ba` | In progress / transitional; informational |
| `neutral` | `#465063` / `#edeff2` / `#d0d5dd` / `#6b7485` | `#b3bac6` / `#222730` / `#3a414d` / `#7d8697` | Draft, queued, inactive, archived, unknown |
| `sim` (simulated) | `#6a3db3` / `#f0eafb` / `#cbb6ee` / `#7b4ccb` | `#b89bf0` / `#291e41` / `#4e3a7c` / `#9a74e0` | Simulated provider/engine/VPN (badge + 45° hatch on bars) |
| `--cr-danger-fill` (buttons) | `#c9372c` + white text | `#c9372c` + white text | Confirm buttons inside danger dialogs only |

Aliases (no new colours): `--cr-validity-{valid→success, partial→warning, invalid→danger (outline), failed→danger (solid)}`; `--cr-lifecycle-{draft→neutral, pending→warning, progress→info, active→success, paused→neutral, ending→info, ended→neutral, exception→danger}`; `--cr-real-*` = neutral fg with `--cr-border-strong` outline and a "Live infra" label.

**Key contrast pairs (all meet WCAG 2.2 AA)**

| Pair | Light | Dark | Requirement |
|---|---:|---:|---|
| text-primary on surface-base | 17.79 | 14.77 | 4.5 |
| text-primary on bg-app | 16.31 | 15.66 | 4.5 |
| text-secondary on surface-base | 9.64 | 9.20 | 4.5 |
| text-tertiary on surface-base / bg-app / sunken | 5.97 / 5.47 / 5.23 | 6.02 / 6.38 / 6.28 | 4.5 |
| text-tertiary on hover / selected / overlay | 5.03 / 4.96 / 5.97 | 5.10 / 4.98 / 5.17 | 4.5 |
| text-primary on selected | 14.80 | 12.23 | 4.5 |
| accent-fg on accent | 7.17 | 5.05 | 4.5 |
| accent-fg on accent-hover | 8.81 | 6.17 | 4.5 |
| text-link on surface-base / bg-app / selected | 8.81 / 8.07 / 7.32 | 7.74 / 8.21 / 6.41 | 4.5 |
| border-focus vs surface-base / bg-app | 7.17 / 6.57 | 7.74 / 8.21 | 3 (non-text) |
| border-strong vs surface-base / bg-app / sunken | 3.57 / 3.27 / 3.13 | 3.66 / 3.87 / 3.81 | 3 (non-text) |
| accent fill vs surface-base / raised / overlay (as a component) | 7.17 / 7.17 / 7.17 | 3.56 / 3.31 / 3.05 | 3 (non-text) |
| status fg on own bg: success / warning / danger / info / neutral / sim | 6.10 / 5.82 / 5.59 / 5.96 / 7.04 / 6.10 | 7.82 / 8.53 / 7.19 / 7.49 / 7.68 / 6.62 | 4.5 |
| status fg on surface-base: success / warning / danger / info / sim | 7.00 / 6.56 / 6.57 / 6.88 / 7.16 | 9.80 / 10.38 / 8.03 / 9.04 / 7.69 | 4.5 |
| status solid vs surface-base: success / warning / danger / info / neutral / sim | 4.38 / 3.79 / 5.16 / 4.37 / 4.71 / 5.62 | 5.91 / 7.16 / 4.85 / 5.96 / 4.90 / 5.09 | 3 (non-text) |
| white on danger-fill | 5.16 | 5.16 | 4.5 |
| *Current, for comparison:* white on legacy `--accent #ff6d5a` / legacy `--warning #e8a317` on white / `--cr-primary` vs `--cr-danger` | 2.77 / 2.17 / 1.08 | — | fails |

Focus ring sits on a 2 px offset of the surrounding surface, so its contrast is measured against the surface, not the accent fill.

### 9.3 Typography

- **Font stack (CSP- and licence-safe, no download):** `--cr-font-sans: system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, "Noto Sans", sans-serif`; `--cr-font-mono: ui-monospace, "SF Mono", "Cascadia Mono", "Segoe UI Mono", Menlo, Consolas, "Liberation Mono", monospace`. Remove the undeclared `Inter` (`styles.css:25`). A self-hosted face (e.g. an OFL font) would need an owner decision because OFL is not in the `LICENSES.json` allowlist (§10.8 Q5).
- **Numbers:** `font-variant-numeric: tabular-nums` for metrics, tables, countdowns.

| Token | Size / line height | Weight | Use |
|---|---|---|---|
| `--cr-fs-xs` | 11 / 16 px | 500–600 | Badges, column headers, rail group labels (sentence case, no letter-spaced caps) |
| `--cr-fs-sm` | 12 / 16 px | 400–500 | Metadata, help text, timestamps, mono IDs in tables |
| `--cr-fs-md` | 13 / 20 px | 400 / 500 / 600 | **Default UI text**: cells, inputs, buttons, menus |
| `--cr-fs-lg` | 14 / 20 px | 600 | Panel and section titles; dialog titles |
| `--cr-fs-xl` | 16 / 24 px | 600 | Object names in object headers |
| `--cr-fs-2xl` | 20 / 28 px | 600 | Page H1; stat values |

Long-form Knowledge reader text may use 15/24 px inside the reader only. Mapping of the 17 current sizes: 10.5–11.5 → xs; 12–12.5 → sm; 13–13.5 → md; 14–14.5 → lg; 15–17 → xl; 20–28 → 2xl.

### 9.4 Spacing, density, radii, borders, elevation

**Spacing (4 px base):** `--cr-space-0` 0 · `-0.5` 2 · `-1` 4 · `-1.5` 6 · `-2` 8 · `-3` 12 · `-4` 16 · `-5` 20 · `-6` 24 · `-8` 32 · `-10` 40 · `-12` 48.

| Density | Table row | Control height | Page padding | Panel padding | Form gap |
|---|---|---|---|---|---|
| Compact (`data-density=compact`) | 28 px | 24 px (sm) / 28 px | 16 px | 12 px | 12 px |
| Comfortable (default) | 36 px | 32 px | 24 px | 16 px | 16 px |

Default comfortable; inventory-heavy screens (Virtualization, IPAM, Audit, Runs) remember a per-user density choice (`localStorage['cyberrange.density']`). Minimum interactive target stays ≥24×24 px (WCAG 2.5.8).

| Radius | Value | Use | Border / elevation | Value |
|---|---|---|---|---|
| `--cr-radius-xs` | 2 px | Inline code, tiny tags | Hairline | 1 px `border-default`/`subtle` |
| `--cr-radius-sm` | 4 px | Buttons, inputs, menu items | Strong boundary | 1 px `border-strong` (inputs) |
| `--cr-radius-md` | 6 px | Panels, popovers, menus | Focus | 2 px `border-focus`, 2 px offset |
| `--cr-radius-lg` | 8 px | Dialogs, node cards | `--cr-elev-0` | none — panels are flat with a border |
| `--cr-radius-pill` | 999 px | Status pills and count badges only | `--cr-elev-1` | L `0 2px 8px rgba(16,24,40,.08)` · D `0 2px 8px rgba(0,0,0,.45)` (menus, popovers) |
| | | | `--cr-elev-2` | L `0 12px 32px rgba(16,24,40,.16)` · D `0 12px 32px rgba(0,0,0,.55)` (dialogs, drawers, palette) |

### 9.5 Z-index and motion

| Layer | Token | Value | Replaces |
|---|---|---|---|
| Base | `--cr-z-base` | 0 | — |
| Canvas UI (minimap, controls, banners) | `--cr-z-canvas` | 10 | 4, 5, 12, 15, 18, 19 |
| Sticky headers/columns | `--cr-z-sticky` | 20 | 20 |
| Rail | `--cr-z-rail` | 30 | 25 |
| Top bar | `--cr-z-topbar` | 40 | 30 |
| Menus, popovers | `--cr-z-popover` | 100 | — |
| Drawers | `--cr-z-drawer` | 200 | 90 (shared) |
| Dialogs | `--cr-z-dialog` | 300 | 50, 90 |
| Toasts | `--cr-z-toast` | 400 | 80, 120 |
| Command palette | `--cr-z-palette` | 500 | — |
| Tooltip | `--cr-z-tooltip` | 600 | — |
| Skip link | `--cr-z-skip` | 700 | 200 |

**Motion:** `--cr-dur-fast` 100 ms (hover, press), `--cr-dur-base` 150 ms (menus, tabs), `--cr-dur-slow` 200 ms (drawer/dialog enter); `--cr-ease-standard: cubic-bezier(.2,0,0,1)`, `--cr-ease-exit: cubic-bezier(.4,0,1,1)`. No decorative loops; the only continuous motion is spinners and the live dot. `@media (prefers-reduced-motion: reduce)`: all durations 0, Vue Flow `fitView` without duration, no smooth scrolling, live dot static.

### 9.6 Layout grid and breakpoints

| Region | Size |
|---|---|
| Top bar | 48 px |
| Rail | 224 px expanded / 56 px collapsed (auto-collapse < 1280 px) |
| Inspector | 360 px default, resizable 320–480 px; overlays the content below 1280 px |
| Canvas page | Toolbar 44 px · Outline 240 px (collapsible) · Inspector 320–400 px · node creator 320 px (slides over the inspector, A2) |
| Content | 12-column fluid grid, 16 px gutters (24 px ≥ 1920); dashboard panels snap to 8 px rows |
| Readable widths | Forms ≤ 720 px; prose ≤ 72 ch; tables full width |

| Breakpoint | Target | Behaviour |
|---|---|---|
| `--cr-bp-lg` 1280 | Minimum supported desktop | Rail collapsed by default; inspector overlays; tables use column chooser and sticky action column |
| `--cr-bp-xl` 1440 | **Design reference** | Rail expanded; inspector docked; designer toolbar fully labelled |
| `--cr-bp-2xl` 1920 | Wide operations displays | Object pages add a persistent side panel (related objects, activity); dashboards use 3–4 columns |
| < 1024 | Not designed | Read-only usability only; designer shows a "use a wider window" notice |

### 9.7 Iconography

Original inline-SVG set (A2/A3): 16 px grid with 1.5 px stroke for in-content icons, 20 px grid with 1.75 px stroke for rail/top bar; round caps and joins; 1 px safe area; `currentColor`; no fills except status glyph dots. One `Icon` component replaces `ShellIcon.vue` and the designer `Icon.vue`. Families: navigation (≈20), actions (≈30), status (check, alert-triangle, x-octagon, info, pause, clock, spinner, lock, shield, hatch), objects (scenario, range, run, evidence, reservation, approval, template, definition, platform, cluster, host, datastore, VM, network, subnet), designer (13 node roles, 6 planes, 6 link types, 6 port types). Icon-only buttons always carry `aria-label` and a tooltip on hover **and** focus.

### 9.8 Data visualisation

| Slot | Light | Dark | Slot | Light | Dark |
|---|---|---|---|---|---|
| `--cr-viz-1` | `#234cc7` | `#7b9dff` | `--cr-viz-5` | `#9a6a00` | `#d9b13f` |
| `--cr-viz-2` | `#0f8384` | `#2fc1c0` | `--cr-viz-6` | `#b8327a` | `#f07ab8` |
| `--cr-viz-3` | `#c2560c` | `#f2894a` | `--cr-viz-7` | `#4f7a12` | `#97c75a` |
| `--cr-viz-4` | `#7442c8` | `#a98bf8` | `--cr-viz-8` | `#56627a` | `#9aa6ba` |

All slots ≥ 4.5:1 against `surface-base` in light (4.54–7.17) and ≥ 6.6:1 in dark. Rules: 1.5 px lines, no gradients or glow, optional flat 10 % area fill; gridlines `border-subtle`; axis text `fs-xs` tertiary; threshold lines dashed in warning/danger solid; series distinguished by colour **and** legend order/markers; every chart has the "View as table" alternative (T69 AC2). Utilisation meters: < 70 % neutral fill, 70–85 % warning, > 85 % danger (or the live Settings thresholds where the API provides them). Port types reuse slots: data viz-1, management viz-8, mirror viz-4, tunnel viz-2, access success-solid, telemetry viz-3 — each with a glyph.

### 9.9 Status mapping (every domain enum → token family)

Emphasis: *subtle* (tinted pill, default), *solid* (filled, for terminal/critical), *outline*. Every pill has an icon and a text label.

| Concept (source) | neutral | info (in progress) | success | warning | danger |
|---|---|---|---|---|---|
| Instance / RangeState (`domain/lifecycle.py:36`) | draft, scheduled, suspended (pause), archived | launching, validating, provisioning, configuring, readiness_verification, resetting, teardown | active | waiting_for_approval, expiring, degraded | invalid, stopped (solid) |
| RunState (`domain/lifecycle.py:55`) | draft, closed (+ end condition pill), cleaning | planned, provisioning, ready, executing (live dot), collecting, scoring | approved (outline) | degraded | invalid, stopped (solid) |
| EndCondition / StopReason | completed | — | — | degraded; duration_budget_reached, operator_stop | invalid, stopped; emergency_stop, path_violation |
| RunPhase | timeline labels only (health_check, baseline, stimulus, recovery, cooldown) | current phase | — | — | — |
| ApprovalStatus | expired | — | approved | pending | rejected, revoked (outline) |
| ReservationState | released, expired | held | — | — | rejected, revoked |
| JobStatus | queued | running | succeeded | — | failed |
| WorkflowStatus / StepStatus | pending | running, compensating (warning-tinted spinner) | succeeded | compensated | stopped; failed, timed_out, compensation_failed (solid) |
| NodeState | pending | running | succeeded | — | failed |
| PlanStage / TeardownStage | not started | current | done | — | failed step |
| Access grant / Vendor grant | revoked, expired | — | active | requested (vendor) | — |
| TunnelState | requested, suspended, closed | provisioned, validating, tearing_down | active | — | teardown_incomplete |
| SafetyClass | standard_training | controlled_validation | — | live_fire_poc | prohibited (solid, "rejected — no override") |
| EvidenceValidity / report | report draft, superseded | — | valid; released | partial | invalid (outline), failed (solid) — label "Evidence failed", never "Fail" |
| Resolution | — | — | resolved | needs_authoring | rejected |
| Policy effect / Audit outcome | — | — | allow; success | approval_required; denied | deny; failure |
| ScenarioStatus / RevisionStatus | draft, archived | — | approved | in_review | rejected |
| Diagnostic severity / Diff | — | info | added (+) | warning; changed (~) | error; removed (−) |
| DefinitionStatus / resolution | draft, deprecated | — | approved | in_review; unknown, unapproved, deprecated pin | digest_mismatch |
| OS customization risk | low | — | — | medium | high |
| Knowledge entry | draft, unpublished | — | published | — | — |
| User status | disabled | invited | active | — | — |
| Connection / HealthStatus / preflight | disabled; unknown | maintenance (wrench) | enabled+healthy; allow | degraded; warn | down; refuse |
| Setting source / apply | default; deployment | environment | live | restart (pending restart) | — |
| Virtualization platform poll | not_opted_in, disabled, no_data | poll in progress (UI state) | ok | stale | unreachable, auth_failed |
| Virtualization data / widget | no_platforms, monitoring_off, no_data | — | ok | stale | unreachable |
| Virtualization issue severity | — | info | — | warning | error |
| Host connection / power | stand_by, unknown, powered_off | — | connected, powered_on | — | disconnected, not_responding |
| VM power / tools | powered_off, suspended; not_installed, unknown | — | powered_on; running | not_running | — |
| IPAM address (IpRangeBar segments) | available | transient (viz-3) | used (viz-2) | reserved (viz-5) | conflict |
| IPAM conflict | ignored | — | resolved | — | open |
| Real infrastructure (opt-in vCenter, IaC engines, WireGuard) | "Live infra" (neutral, `border-strong` outline) | — | — | — | — |

**Simulated** is a sixth family (`sim`, violet) applied per object — simulated platforms, VMs, utilisation series, stimulus engines, VPN backend and tunnels — as a "Simulated" pill and a 45° hatch on bars and gauges. It is never a page-wide label (UX-006), and it combines with the state pill (e.g. "Simulated · active").

### 9.10 Accessibility standard

| Area | Standard |
|---|---|
| Conformance | WCAG 2.2 AA on every screen in both themes; extend existing axe runs with the `wcag22aa` tag; zero violations is a phase gate |
| Focus | `:focus-visible` ring 2 px `--cr-border-focus`, 2 px offset, never removed; canvas nodes add the ring outside the card; focus never obscured by sticky bars or toasts (2.4.11) |
| Keyboard model | Tab = sequential; arrows inside composite widgets (tabs, menus, tree, toolbar, listbox, canvas selection); Enter/Space activate; Esc closes the top-most layer only; ⌘K/Ctrl+K palette; `?` shortcuts; single-key shortcuts can be turned off (2.1.4) |
| Overlays | Focus trap, inert background, initial focus on the first field or the dialog title, focus restore |
| Targets | ≥ 24×24 px minimum (2.5.8); 28 px default controls |
| Colour not alone | Status = icon + label; ports = glyph + label; diff = +/−/~; charts = legend + table |
| Motion | Reduced-motion override (§9.5) |
| Forms | Visible label above, `for`/`id` linkage, required marker in text, errors next to the field with the stable `code` (A3/A4.7) |
| Live regions | Toasts polite (errors assertive and persistent); list result counts polite; countdowns not announced every tick |
| Dark theme | `color-scheme` set per theme so native controls, scrollbars and autofill follow the theme |
| Headings | One H1 per page; components accept a heading level |

### 9.11 Content and voice

- Sentence case; verbs on buttons ("Tear down range", not "Teardown"); one primary action per view.
- Errors: human message first, then the stable code in mono (`evidence_integrity_failed`), then the next step. Never a stack trace or an internal reference (no "Invariant 13", "plan §6.2", task IDs).
- IDs (`scn_`, `ins_`, `res_`, `run_`, `usr_`, hashes, IPs, CIDRs) in mono, middle-truncated, with copy; people are shown by display name.
- Times: relative with absolute on hover/focus; durations with units; windows as "Mon 09:00 → 17:00 (8 h)".
- Evidence: validity words only (valid / partial / invalid / evidence failed); never pass/fail or "success".
- Simulated: the exact word "Simulated"; never "demo" or "mock" in UI copy.
- Secrets: "secret://vcenter/prod · resolves" — never a value, never in URLs, storage, toasts or errors.
- Destructive confirmations name the object, the consequence and what is kept ("Addresses are released; evidence is kept").
- Tenant-opaque wording: "Not found" for both missing and foreign objects.
- English first, routed through `t()` for new strings.

### 9.12 How the five inspirations are applied

| Inspiration | Applied concretely | Explicitly not borrowed |
|---|---|---|
| **n8n** (visual workflow usability) | Node-card anatomy with typed handles and per-node execution state; "+" insert on handles; node creator sliding from the right on Tab (A2); executions list with step timelines; linear *StageFlow* for POC gates and closeout | n8n colours, branding, icons, coral accent, sticky-note styling |
| **Linear** (minimalism) | Quiet 48 px top bar, 13 px type, single accent; ⌘K palette; Approvals inbox with "needs my decision"; compact list rows with inline status and owner; keyboard-first | Issue-tracker metaphors, gradient backgrounds, decorative illustrations |
| **VMware vCenter** (resource management) | Inventory tree + object pages with tabs (Overview / Monitor / Configure-like); related-objects panel; consistent per-object Actions menu; "Recent tasks" Jobs tray for 202 jobs | Legacy chrome density, Clarity visual language |
| **Grafana** (operational visibility) | Panel grid with consistent headers, shared time range, per-panel live/stale/last-updated state, Stat + Sparkline, threshold colours, collapsible rows, table view of every chart | Dark-only styling, neon series, free-form dashboard editing |
| **Figma** (canvas and inspectors) | Left Outline (layers grouped by plane/zone), right sectioned property inspector following selection, multi-select common properties, zoom % control, canvas-first chrome | Floating toolbars, multiplayer cursors, design-tool vocabulary |

**Avoided everywhere:** card grids as the default layout, KPI tiles with oversized numbers, gradients, glows/neon, glassmorphism, decorative illustrations and emoji, coloured left-border "accent cards", all-caps letter-spaced labels, more than one primary button per view, hero banners on working pages.

### 9.13 Migration from current tokens

**Steps.** (1) Add `tokens.css` with the new semantic tokens, imported before `shell.css`. (2) Redefine every old `--cr-*` token as an alias of a new token (below) so the whole app moves at once and axe can verify it. (3) Re-point legacy designer tokens in `styles.css`/`designer.css` to new tokens; scope `styles.css` element rules (`label`, `input`, `select`, `textarea`, `.btn`, `.card`, `.modal`, `.tabs`, …) under `.designer-root`. (4) Replace inline styles with utilities screen-by-screen as each screen is redesigned. (5) Delete aliases when grep shows zero uses. Note: `--cr-accent`/`--cr-accent-soft` are currently undefined but referenced in `CustomNodeCreatorDrawer.vue` and `TemplatesGalleryView.vue`; defining `--cr-accent` will change their rendering — review both during step 2.

| Current token | New token | Current token | New token |
|---|---|---|---|
| `--cr-bg` | `--cr-bg-app` | `--cr-success-bg/-ink/-border` | `--cr-status-success-bg/-fg/-border` |
| `--cr-surface` | `--cr-surface-base` | `--cr-warning-bg/-ink/-border` | `--cr-status-warning-bg/-fg/-border` |
| `--cr-surface-subtle` | `--cr-surface-sunken` | `--cr-danger-bg/-ink/-border` | `--cr-status-danger-bg/-fg/-border` |
| `--cr-surface-hover` | `--cr-surface-hover` | `--cr-danger` / `--cr-danger-hover` | `--cr-danger-fill` / `--cr-danger-fill-hover` |
| `--cr-rail-bg`, `--cr-rail-surface` | `--cr-surface-base` (rail follows theme) | `--cr-info-bg/-ink/-border` | `--cr-status-info-bg/-fg/-border` |
| `--cr-rail-ink` / `--cr-rail-muted` | `--cr-text-primary` / `--cr-text-tertiary` | `--cr-neutral-bg/-ink/-border` | `--cr-status-neutral-bg/-fg/-border` |
| `--cr-rail-border` | `--cr-border-subtle` | `--cr-radius-sm` (6) / `--cr-radius` (10) / `--cr-radius-lg` (14) | `--cr-radius-md` (6) / `--cr-radius-lg` (8) / `--cr-radius-lg` (8) |
| `--cr-rail-active-bg` / `-ink` | `--cr-surface-selected` / `--cr-text-primary` | `--cr-shadow-sm` / `--cr-shadow` / `--cr-shadow-lg` | none (border) / `--cr-elev-1` / `--cr-elev-2` |
| `--cr-rail-accent` | `--cr-accent` | `--cr-mono` | `--cr-font-mono` |
| `--cr-ink` / `-secondary` / `-muted` | `--cr-text-primary` / `-secondary` / `-tertiary` | legacy `--bg` / `--panel` | `--cr-bg-app` / `--cr-surface-base` |
| `--cr-border` / `--cr-border-strong` | `--cr-border-default` / `--cr-border-strong` | legacy `--ink` / `--muted` / `--line` | `--cr-text-primary` / `--cr-text-tertiary` / `--cr-border-default` |
| `--cr-primary` / `-hover` / `-ink` | `--cr-accent` / `-hover` / `-fg` | legacy `--accent` / `--accent-ink` | `--cr-accent` / `--cr-accent-fg` |
| `--cr-primary-soft` | `--cr-accent-subtle` | legacy `--ok` / `--warning` / `--error` / `--info` | `--cr-status-{success,warning,danger,info}-solid` |
| `--cr-focus-ring` | `--cr-border-focus` | legacy `--grid-dot` / `--minimap-mask` | `--cr-canvas-dot` / `--cr-canvas-mask` (new, themed) |
| *(undefined)* `--cr-accent`, `--cr-accent-soft` | `--cr-accent`, `--cr-accent-subtle` | legacy `--t-data/-management/-mirror/-tunnel/-access/-telemetry` | `--cr-port-*` (§9.8) |
| `SERIES_COLORS` (`kitLogic.ts`) | `--cr-viz-1…8` | literal z-index / font sizes / radii | `--cr-z-*` / `--cr-fs-*` / `--cr-radius-*` |

---

## 10. Prioritized redesign roadmap

Effort: **S** ≈ ≤ 1 week, **M** ≈ 2–3 weeks, **L** ≈ 4–6 weeks for one frontend engineer with design support (rough, unvalidated). Every phase is frontend-only: no API, backend, route-removal or dependency change.

**Acceptance criteria common to every phase**

- All 22 Playwright specs and 24 Vitest files green; `vue-tsc`, ESLint and `npm run build` (incl. the licence plugin) pass.
- axe: zero violations (WCAG 2.0/2.1/2.2 A+AA tags) on every touched route in **light and dark**.
- All 1,888 `data-testid` attributes preserved (diff of testid inventory = additions only); designer classes `.node-card`, `.edge-chip`, `.sticky` preserved.
- `package.json` dependencies and `LICENSES.json` unchanged; CSP unchanged; no external requests.
- Every existing route (45) still resolves to the same capability.
- Destructive actions confirmed; API errors show their `code`; no secret rendered.

### 10.1 P0 — Foundations and shell

| Item | Detail |
|---|---|
| Goals | Stable shell, new tokens in both themes, accessible overlays, new navigation frame without moving any route |
| Screens / components | Tokens v2 + aliases (§9.13), theme (Light/Dark/System) + density, `color-scheme`, Icon set v1, Button hierarchy (accent ≠ danger), StatusPill v2 + full status map, OverlayManager (Dialog/Drawer/Confirm), Toast v2 (persistent errors), DataTable v2 (keyboard rows, sticky actions column, overflow menu), AppShell grid fix, TopBar (breadcrumbs, tenant switcher, user menu, help), Rail v2 (§6.2 order, persisted collapse), CommandPalette v1 (destinations + recent), Jobs tray v1, `document.title`, landing-after-auth fix, legacy CSS scoped under `.designer-root` (S-01, S-03, S-06, S-08, S-09) |
| Findings addressed | UX-001, 007, 008, 009, 010 (shared Dialog), 019 (Tabs), 020, 021, 029, 030, 035, 037, 038 (unit check that every called path exists in `docs/openapi.json`; mode stays hidden), 043, 044 (start), 052, 053, 054, 055, 056, 057, 060 |
| Dependencies | Approval of §9 palette and font (Q5, Q6); IA amendment for the rail (Q1) |
| Risks | Global colour change shifts every screen at once (mitigated by aliasing + axe in both themes); e2e locators that rely on rail/topbar markup; dark minimap/Vue Flow theme overrides |
| Acceptance (specific) | No window-level scroll and no horizontal scrollbar at 1280/1440/1920 on Dashboard and Virtualization; Tab never leaves an open dialog; Esc closes one layer; error toasts persist until dismissed; native selects readable in dark (≥ 4.5:1) |
| Effort | **L** (tokens M · shell M · overlays/table S each) |

### 10.2 P1 — Core journey (design → approve → launch → range → run → evidence → teardown)

| Item | Detail |
|---|---|
| Goals | J1 without typed IDs; one launch flow; a Range workspace that owns its runs and evidence; designer Edit/Live modes |
| Screens / components | S-05, S-07 (v1: scenario reviews, definitions, runs, charters from existing lists), S-10–S-14, S-19–S-25, S-31–S-36; D-01 Launch wizard, D-04 Decision, D-05 Resolve, D-06 New run, D-14 Revisions; EntityPicker, EntityLink, LifecycleStepper, ApprovalCard, EvidenceValidityBadge, CanvasToolbar, Outline, docked Inspector, autosave snapshot |
| Findings addressed | UX-002, 004 (v1), 011, 013, 014 (Range), 015 (Test cases), 016, 017, 022, 023, 024, 025, 027, 045, 050, 051, 058 |
| Dependencies | P0; vocabulary decision "Range" (Q4); A2 conformance (palette right on Tab, double-click still opens details) |
| Risks | Designer singleton store and 21 designer e2e tests; splitting modes without forking state; keeping A3 item 4 "in-canvas lifecycle controls" (they live in Live mode) |
| Acceptance (specific) | J1 completes with 0 typed IDs and ≤ 25 clicks (from ≈40–45); every Range page lists its runs and evidence and every run/evidence links back; Launch is one component used from designer, scenario and knowledge; designer keyboard parity (ConnectDialog, shortcuts, nudge, Tab→creator only on canvas focus) retained |
| Effort | **L** |

### 10.3 P2 — Operations and monitoring

| Item | Detail |
|---|---|
| Goals | Grafana-grade monitoring with truthful status; one widget set |
| Screens / components | S-04 Home overview, S-30 Access, S-40 Overview, S-41 Inventory, S-43 Networks, S-44 IPAM, S-45 Platforms, S-46 Add platform, S-47 Health, S-48 Connections; Panel, TimeRangePicker, Stat, Sparkline, LineChart, ResourceGauge, IpRangeBar, LiveIndicator, SimulatedBadge, shared SSE client |
| Findings addressed | UX-005 (UI reconciliation: source + age per status), 006, 012, 028, 031, 032, 047, 048, 049 |
| Dependencies | P0; owner decision on backend health alignment for monitor-only connections (Q11) |
| Risks | Unscoped dashboard/virtualization CSS (1,508 lines) leaking during migration; SSE reconnect cadence; 10,000-VM scale (T79 AC6) — keep server paging |
| Acceptance (specific) | One status per platform with visible source and timestamp on all three screens; "Simulated" appears only on simulated objects; VM table single-line rows at compact density; Virtualization overview fits ≤ 2 viewport heights at 1440×900 with inventory moved to its tab |
| Effort | **L** |

### 10.4 P3 — Governance and administration

| Item | Detail |
|---|---|
| Goals | Decisions in one place; POC as a guided stage flow; administration without duplicate trees |
| Screens / components | S-07 (full: separation-of-duties reasons, hashes, missing roles), S-15–S-18 Catalog + custom-node builder page, S-37–S-39 POC, S-50–S-52 Knowledge/Audit, S-54–S-61 Users, Roles, Tenants & quotas, Settings; StageFlow, ChecklistStep, PermissionHint, UserChip, invitation-link panel |
| Findings addressed | UX-004 (full), 014 (POC), 026, 029 (Settings directory admin links → "see also"), 033, 034, 036, 039, 042, 046 |
| Dependencies | P1 (ApprovalCard, EntityPicker); decisions on custom nodes/AI agent (Q2, Q3) and invitation UX (Q12) |
| Risks | `PocCharterDetailView` (2,478 lines) refactor; order-sensitive POC sequences must stay locked (non-negotiable 6); `rbac` restricted-permission rules |
| Acceptance (specific) | Every approval kind reachable from the inbox in ≤ 2 clicks; self-approval disabled with reason; POC stages show locked/next/done and cannot be reordered; no `/admin/*` destination duplicated in Settings home or a sub-nav |
| Effort | **M–L** |

### 10.5 P4 — Backend-only capabilities

| Item | Detail |
|---|---|
| Goals | Expose existing, unused backend value |
| Screens / components | S-26 Reservation tab, S-27 API/CLI range detail (provision/teardown/reconcile), S-28/S-29 Reservations + approval queue, S-42 Platform object page, Datastores tab, platform *Test connection*, reservation grants list + revoke, VPN session detail, POC charter Reject, scenario Transfer ownership, KC related entries/counts/upload abort, IPAM user ranges tab, S-53 Policy, definition icons, S-63 Readiness checklist (optional), S-49 health console (range reconcile only) |
| Findings addressed | UX-003, 018, 040, 041, 059 |
| Dependencies | P1 (Range workspace) and P3 (Approvals) |
| Risks | Legacy range vs instance merge logic; approval queue semantics (`reservation.approve` held by `range_operator`, `tenant_admin`) |
| Acceptance (specific) | A `controlled_validation` launch can be approved by a permitted second identity from the inbox; every route listed in Appendix B as "Proposed screen" is reachable or explicitly deferred |
| Effort | **M** |

### 10.6 Gated track — [PLANNED]

| Item | Gate | Design now? |
|---|---|---|
| SSO / OIDC sign-in (S-62) | T65, decision D9 | Placeholder button + error states only |
| "New credential" entry in Add-platform wizard / Connections | T72, decision D18 (route missing today, UX-038) | Design the masked, write-only form; keep hidden until the route exists |
| Quota usage (`quota.view`) | Needs a backend API | Reserve a tab in S-53/S-56 |
| Deployment-wide health, sweep, offline evidence verify (S-49) | Needs endpoints for CLI `health`, `reconcile`, `instances sweep`, `verify` | Wireframe only |
| Two-person scenario approval | Later policy task (T47 note) | ApprovalCard already supports the rule; do not imply it today |
| Notifications (email/push) | Out of scope (A4.9) | In-app inbox only |

### 10.7 Phase 2 (Pencil design) plan — `design/autoinfra.pen`

The file is organised into 17 pages, in this order and with these names (owner request, 2026-12-24). Screens are 1440×900 unless noted. Every screen is drawn in **dark and light**, with dark frames on the top row and light frames directly below. All colours are Pencil variables with a `mode` axis (`light`, `dark`); component masters live on page 02, and every other page uses instances of them. A page without designs yet holds only a cover frame: its scope and the planned frames mapped to the §7 screen and dialog IDs and their tags.

| Page | Contents | Status | Exit criterion |
|---|---|---|---|
| `00 — Design Exploration` | Direction C overview: attributes against A and B, seven principles, how Azure and Figma are applied, secondary references, what is avoided | Done | Direction approved (§9.0) |
| `01 — Design System` | Colour (royal-blue ramp, accent map, neutrals and surfaces, six status families including Simulated, eight data-viz slots, all with contrast labels); type, spacing, radii, elevation and balanced density. 104 variables. Later: z-index, motion, icon grid, status mapping matrix (§9.9) | Done (first pass) | Owner sign-off on palette, font, accent |
| `02 — Component Library` | Component masters (dark) and a linked light copy: Button, Text field, Select, Icon button, Segmented control, StatusPill and status matrix, Live indicator, Tabs, Breadcrumbs, Rail item, Top bar, Command bar, Essentials, DataTable rows, Panel, Property row, Inspector section, panel states, Toast, Dialog, Port, NodeCard, Edge label. Later: FilterBar, EntityLink, Drawer, CommandPalette, LifecycleStepper, ApprovalCard, ResourceGauge, IpRangeBar, Outline | Done (first pass) | Every component with states and annotations |
| `03 — Application Shell` | Cover. Planned: S-01, S-02, S-06/D-28, S-08, D-29, S-09, S-62; rail expanded/collapsed, top bar variants, 1280 / 1440 / 1920 | Cover only | Navigation approved (Q1) |
| `04 — Dashboard` | Home — operations overview (S-04). Later: Home — my work (S-05) | S-04 done | Status truthfulness reviewed |
| `05 — Scenario Management` | Cover. Planned: S-10, S-11, S-14, D-13, D-14, D-16, D-17 | Cover only | — |
| `06 — Topology Designer` | Designer — Edit mode (S-12) with Outline, typed links and inspector. Later: Live mode (S-13), node creator (D-10), connect dialog (D-11) | S-12 done | Designer keyboard parity reviewed |
| `07 — Asset Library` | Cover. Planned: S-15, S-16, S-17, S-18, D-09, D-23 | Cover only | — |
| `08 — Deployment Workflow` | Cover. Planned: D-01 launch wizard, S-07 approvals inbox, D-04, S-26, S-28, S-29, D-30, S-63 | Cover only | J1 walkthrough with ≤ 25 clicks |
| `09 — Lab Instances` | Range object page — Overview (S-20). Later: S-19 list, S-21 Topology, S-22 Nodes, S-23 Access, S-24 Runs & evidence, S-25 Activity, S-27 API/CLI range | S-20 done | Range links to its runs and evidence |
| `10 — Infrastructure` | Virtualization › IPAM (S-44) with the inventory tree. Later: S-40, S-41, S-42, S-43, S-45, S-46, S-48 | S-44 done | One status per platform, with source and age |
| `11 — TrafficGen` | Cover. **Scope to be defined** — new area not covered by this audit. Related today: test cases and stimulus plans resolved to TRex / Ostinato (S-31, S-32, D-05, D-06); the stimulus package is frozen | Scope to be defined | Owner defines scope |
| `12 — Monitoring` | Cover. Planned: S-47, S-49, S-33, S-34; evidence (S-35, S-36) and POC (S-37–S-39) placed here tentatively | Cover only | — |
| `13 — AI Assistant` | Cover. **Scope to be defined** — new area not covered by this audit. Related today: the custom-node AI-agent option with plan preview (S-18) and §10.8 Q3 | Scope to be defined | Owner defines scope; Q3 decided |
| `14 — Knowledge Center` | Cover. Planned: S-50, S-51, D-24, D-16 | Cover only | — |
| `15 — Administration` | Cover. Planned: S-54, S-55, S-56, S-57, S-58, S-59, S-60, S-61, S-52, S-53, D-18, D-19 | Cover only | — |
| `16 — Dialogs and System States` | Cover. Planned: D-02, D-03, D-07, D-08, D-15, D-25, D-26, drawers, toasts, empty / loading / error states, S-03 | Cover only | Overlay a11y rules (§9.10) verified |

User-flow storyboards (J1, J5, J7 with click counts) live with the screens they walk through, not on a separate page.

### 10.8 Open questions and decisions for the owner

Direction C was approved for implementation on 2026-12-24. The approval includes the two assumptions the Direction C screens are built on: Q1 (the §6.2 rail order) and Q4 ("Range" as the user-facing noun). Both are marked decided below. The other questions stay open unless marked.

| # | Question | Why it matters | Recommendation |
|---|---|---|---|
| Q1 | Approve an amendment (A5) replacing the A3 item 1 / A4.1 rail rules ("existing Administration entries stay in the rail… nothing is removed") with §6.2? | The new rail consolidates Node definitions, Integration health, VPN sessions and Roles into domain items | **Decided 2026-12-24 with Direction C: §6.2 rail order approved**; all routes stay valid. Recording it as amendment A5 in `docs/plan/amendments.md` is a separate change |
| Q2 | Make the undocumented post-T86 features (custom nodes, Core IPAM, per-component stage monitoring) first-class in the redesign? | They are in code (`f55090a`, `0db034a`, `0a8e64f`) but absent from plan, backlog, acceptance and `CLAUDE.md` | Include, tagged [EXISTING]; document them |
| Q3 | Show, hide or label the **AI Agent** custom-node option? | May conflict with `CLAUDE.md` ("nothing else shells out to real tools", closed list of real-infra exceptions) | Keep visible only with an explicit "Simulated plan preview" label until the owner rules |
| Q4 | User-facing noun for instance + reservation + range: "Range"? | Unifies four nouns (UX-017) | **Decided 2026-12-24 with Direction C: "Range"**; IDs keep their prefixes |
| Q5 | Font: system stack, or a self-hosted face (OFL is outside the `LICENSES.json` allowlist)? | CSP and licence gate | System stack |
| Q6 | Accent: move brand red to the logo only and use a blue accent? | Primary ≠ danger (UX-007) | **Decided 2026-12-24: royal blue (Direction C, §9.0)** |
| Q7 | Rail follows the theme (light rail in light theme) instead of always-dark? | Visual weight, consistency | Follow theme |
| Q8 | Add "System" theme and make it the default? | Respects OS preference | Yes |
| Q9 | Designer: keep the A2 right-side node creator on Tab and add a left Outline + docked Inspector? | A2 is binding; Figma-style inspector changes panel layout | Yes (A2-compatible) |
| Q10 | Default density: comfortable everywhere with per-user compact? | Density vs readability | Yes |
| Q11 | Align backend health for monitor-only vCenter connections, or accept a UI-only reconciliation? | UX-005 root cause is backend (`connections/service.py:711-714`) | UI reconciliation in P2; backend fix later |
| Q12 | Keep out-of-band invitation/reset tokens (no email, A4.9)? | UX-046 | Keep; design a copyable invitation link panel |
| Q13 | Timing of T65 (SSO) and T72 (credential store) — design placeholders now? | Gated features | Placeholders only |
| Q14 | Deprecate unused legacy routes (topologies/revisions, catalog templates)? | 13 of 38 unused routes; no UI planned | Deprecate in docs; no UI |
| Q15 | Allow a reservation-booking UI for restricted safety classes (P4)? | Unblocks `controlled_validation`/`live_fire_poc` outside POC (UX-003) | Yes |
| Q16 | Should the Pencil screens become the canonical reference images (A4.0 references `docs/design/revision-3/`, which does not exist)? | Single visual source of truth | Yes; PNG exports in `design/exports/`, tokens in `design/tokens.json` |
| Q17 | Tenants & quotas without a tenant-list API — acceptable to derive tenants from users and quota settings? | S-56 completeness unverified | Yes, labelled "tenants with users or quotas" |

---

## Appendix A — Evidence index (Phase 1 audit screenshot set, 89 files)

| Screen | Screenshots |
|---|---|
| Sign in | `00-sign-in-light` |
| Welcome | `01-welcome-light` |
| Dashboard | `02-dashboard-light`, `02-dashboard-light-full`, `02-dashboard-light-part2`…`part5`, `02-dashboard-dark`, `02-dashboard-dark-part2`, `02-dashboard-dark-part4`, `48-dashboard-double-scroll-shell-shift-light`, `50-dashboard-1920-light`, `53-dashboard-1280-light` |
| Virtualization — Overview | `03-virtualization-light`, `03-virtualization-light-part2`…`part7`, `03-virtualization-dark`, `51-virtualization-1920-light`, `54-virtualization-1280-light` |
| Virtualization — Networks | `04-virtualization-networks-light`, `04-virtualization-networks-light-part2` |
| Virtualization — IPAM | `05-virtualization-ipam-light`, `05-virtualization-ipam-dark`, `05b-ipam-tracker-light`, `05c-ipam-planner-light`, `05d-ipam-conflicts-light` |
| Scenarios | `06-scenarios-light`, `06-scenarios-dark` |
| Templates gallery / custom nodes | `07-templates-gallery-light`, `07-templates-gallery-dark`, `08-template-inspect-dialog-light`, `09-node-templates-light`, `10-create-custom-node-dialog-light` |
| Designer | `11-designer-light`, `12-designer-add-node-palette-light`, `13-designer-templates-panel-light`, `13b-designer-template-variables-light`, `14-designer-loaded-template-light`, `15-designer-node-selected-light`, `16-designer-node-inspector-light`, `17-designer-problems-light`, `18-designer-executions-light`, `19-designer-dark-rail-collapsed`, `52-designer-1920-light`, `55-designer-1280-light` |
| Instances | `21-instances-dark`, `40-instances-launch-from-scenario-light` |
| Knowledge | `22-knowledge-light`, `22-knowledge-dark`, `23-knowledge-article-light`, `24-knowledge-new-menu-light`, `60-knowledge-table-view-light` |
| Test cases | `25-test-cases-light`, `25-test-cases-dark`, `30-test-case-inspect-light`, `31-resolve-plan-dialog-light`, `56-test-cases-1280-light` |
| Runs | `26-evaluation-runs-light`, `26-evaluation-runs-dark` |
| Evidence | `27-evidence-scorecards-light` |
| POC | `28-poc-bakeoffs-light`, `29-new-poc-charter-dialog-light` |
| Settings | `32-settings-light`, `32-settings-dark`, `43-settings-setup-checklist-light`, `44-settings-virtualization-platforms-light`, `45-settings-add-virtualization-wizard-light` |
| Users | `33-users-light`, `33-users-dark`, `41-invite-user-dialog-light` |
| Roles | `34-roles-light`, `59-role-inspect-drawer-light` |
| Connections | `35-connections-light`, `57-connections-1280-light` |
| Integration health | `36-integration-health-light`, `36-integration-health-dark` |
| Node definitions | `37-node-definitions-light` |
| VPN sessions | `38-vpn-sessions-light` |
| Audit log | `39-audit-log-light`, `39-audit-log-dark` |
| Shell / keyboard | `42-change-password-dialog-light`, `46-keyboard-skip-link-dark`, `47-keyboard-focus-ring-dark` |
| Not found | `58-not-found-light` |

Pre-shell designer references in the repo (`docs/designer/01–05*.png`) show the T17-era standalone designer and are not a valid visual baseline.

## Appendix B — Backend routes without a frontend

All paths `/api/v1`-relative; all exist in `docs/openapi.json`. "Proposed screen" uses §7 IDs.

**Not used (38)**

| Method | Path | Proposed screen | Value |
|---|---|---|---|
| POST | `/reservations` | S-28 Book reservation (D-30) | High |
| GET | `/reservations/{id}` | S-29 Reservation detail, S-26 | High |
| GET | `/reservations/{id}/plan` | S-29 / S-26 compiled plan | High |
| POST | `/reservations/{id}/approve` | S-28 queue, S-07 inbox | High |
| POST | `/reservations/{id}/reject` | S-28 queue, S-07 inbox | High |
| POST | `/reservations/{id}/extend` | S-26 | Med |
| POST | `/reservations/{id}/cancel` | S-26 | Med |
| POST | `/ranges` | S-27 (provision on approved reservation) | High |
| GET | `/ranges/{id}` | S-27 | High |
| POST | `/ranges/{id}/teardown` | S-27 | High |
| POST | `/ranges/{id}/reconcile` | S-27, S-49 | Med |
| GET | `/reservations/{id}/access-grants` | S-23, S-30 grants tab | Med |
| DELETE | `/access-grants/{id}` | S-30 grants tab | Med |
| GET | `/vpn/sessions/{id}` | S-30 inspector | Low |
| GET | `/virtualization/platforms/{id}` | S-42 Platform object page | Med |
| POST | `/virtualization/platforms/{id}/test` | S-45 action | Med |
| GET | `/virtualization/datastores` | S-41 Datastores tab | Med |
| POST | `/scenarios/{id}/transfer` | S-11 D-17 | Med |
| GET | `/policy` | S-53 Policy tab | Med |
| GET | `/health` | S-49 | Low |
| POST | `/connections/{id}/select` | D-01 pre-check (optional) | Low |
| GET | `/definitions/{id}/icon` | S-16/S-17, palette | Low |
| GET | `/users/{id}` | S-54 deep link | Low |
| GET | `/rbac/roles/{id}` | S-55 deep link | Low |
| GET | `/rbac/assignments/{id}` | S-55 deep link | Low |
| GET | `/catalog/components/{id}` | none (legacy; Q14) | Low |
| GET | `/catalog/templates` | none (superseded by `/templates`) | Low |
| GET | `/catalog/templates/{id}` | none | Low |
| POST | `/catalog/templates/{id}/instantiate` | none | Low |
| POST | `/topologies` | none (superseded by scenarios) | Low |
| GET | `/topologies` | none | Low |
| GET | `/topologies/{id}/revisions` | none | Low |
| POST | `/topologies/{id}/revisions` | none | Low |
| PUT | `/revisions/{id}` | none | Low |
| GET | `/revisions/{id}/diagnostics` | none (use scenario diagnostics) | Low |
| POST | `/revisions/{id}/approve` | none | Low |
| POST | `/revisions/{id}/reject` | none | Low |
| GET | `/revisions/{id}/diff` | none (use scenario diff) | Low |

**Helper exists, never called (9)**

| Method | Path | Helper | Proposed screen |
|---|---|---|---|
| POST | `/poc/charters/{id}/reject` | `rejectCharter` (`operations/api.ts:269`) | S-38 Reject (High) |
| GET | `/virtualization/ipam/user-ranges` | `fetchUserIpRanges` | S-44 User ranges tab |
| PUT | `/knowledge/entries/{id}/related` | `setRelatedEntries` | S-51 Related entries |
| GET | `/knowledge/entries/counts` | `getEntryCounts` | S-50 tab counts |
| DELETE | `/knowledge/uploads/{id}` | `abortUpload` | FileDropzone cancel |
| POST | `/poc/vendor-grants/{id}/check` | `checkVendorGrant` | S-38 vendor panel (optional) |
| GET | `/connections/{id}` | `getConnection` | S-48 deep link |
| GET | `/integrations/{id}` | `getIntegration` | S-47 deep link |
| GET | `/templates/{id}` | `getTemplate` | D-09 deep link |

**Frontend call with no backend route (1):** `PUT /secrets` (`settings/virtualization/api.ts:99-110`) — see UX-038; [PLANNED] T72.

## Appendix C — Settings directory (33 links) → new locations

| Directory section | Link | Current target | New location |
|---|---|---|---|
| Getting started | Setup checklist | `/settings/setup-checklist` | Settings › Setup checklist (+ Home panel for admins) |
| Getting started | Add a virtualization platform | `/settings/virtualization/new` | Virtualization › Platforms › Add |
| Getting started | Add a connection | `/admin/connections` | Integrations › Connections (see-also link) |
| Getting started | Invite a user | `/admin/users` | Users & roles › Users (see-also link) |
| Getting started | Set tenant quotas | `/settings/tenant-quotas` | Users & roles › Tenants & quotas (S-56) |
| Getting started | Turn on schedulers | `/settings/schedulers` | Settings › Schedulers (duplicate link removed) |
| Platform configuration | Storage & data · API & jobs · Schedulers · Advanced | `/settings/storage-data`, `/api-jobs`, `/schedulers`, `/advanced` | Settings (unchanged) |
| Platform configuration | Environment & restart status | `/settings/environment-status` | Settings (unchanged) |
| Virtualization & infrastructure | Virtualization platforms | `/settings/virtualization` | Virtualization › Platforms |
| Virtualization & infrastructure | Add a virtualization platform | `/settings/virtualization/new` | (duplicate removed) |
| Virtualization & infrastructure | Monitoring & polling · Inventory sites · Real vCenter opt-in (read-only) · VPN gateway | `/settings/monitoring-polling`, `/inventory-sites`, `/real-vcenter-opt-in`, `/vpn-gateway` | Settings (unchanged) |
| Virtualization & infrastructure | Connections · Integration health · Node definitions | `/admin/connections`, `/admin/health`, `/admin/definitions` | Integrations › Connections / Health; Catalog › Node definitions (see-also links) |
| Users, tenants & access | Users · Roles & permissions · VPN sessions | `/admin/users`, `/admin/roles`, `/admin/vpn` | Users & roles; Access (see-also links) |
| Users, tenants & access | Sign-in & session policy · Bootstrap administrator | `/settings/signin-session-policy`, `/bootstrap-admin` | Settings (unchanged) |
| Users, tenants & access | Tenant quotas | `/settings/tenant-quotas` | Users & roles › Tenants & quotas (setting page kept) |
| Knowledge Center | Storage & limits · Allowed file types | `/settings/knowledge-storage-limits`, `/allowed-file-types` | Settings (unchanged) |
| Security, secrets & audit | Secret references · Credential store · Run-manifest signing · Audit paging | `/settings/secret-references`, `/credential-store`, `/manifest-signing`, `/audit-paging` | Settings (unchanged) |
| Security, secrets & audit | Audit log | `/admin/audit` | Audit & policy (see-also link) |

## Appendix D — Glossary

| Term | Meaning in the UI | ID prefix |
|---|---|---|
| Scenario | A named, versioned topology design; wraps revisions | `scn_` |
| Revision | Immutable, content-hashed version of a topology (draft → approved/rejected) | `rev_` |
| Template | Approved starter topology with safe variables | — |
| Node definition | Versioned, approved package defining a node kind; pinned by id, version, digest | `ndf_` |
| Custom node | User-created node definition with optional in-OS customization (pre-script or AI agent) — undocumented in `docs/` | — |
| **Range** (proposed UX term) | A provisioned, isolated environment for a time window: an instance (reservation + range) or an API/CLI-provisioned range | `ins_` / `rng_` |
| Reservation | Time window, quota, locks, access grants and approval behind a range | `res_` |
| Access grant | Per-user VPN grant limited to the lab routes | — |
| Quarantine / emergency disconnect | End sessions, revoke grants, block new access; lifting needs a separate permission | — |
| Test case | Selectable evaluation unit with control/safety class | — |
| Stimulus plan | Resolver output: resolved, needs_authoring or rejected (no override) | — |
| Run | One execution of a resolved plan under a signed manifest | `run_` |
| Run manifest | Frozen, signed record that approvals bind to by hash | — |
| Evidence package | Hash-verifiable package; validity valid/partial/invalid/failed — never pass/fail | — |
| Scorecard | Expected vs observed with a validity qualification | — |
| Safety class | standard_training < controlled_validation < live_fire_poc < prohibited | — |
| POC charter | Scope, test cases, safety mode, route matrix, stop authority; dual approval | — |
| Bake-off | Two candidates on one pinned manifest, compared | — |
| Closeout | Six ordered POC steps ending in range release | — |
| Virtualization platform | One monitored vCenter or simulated provider — never called "tenant" (D21) | `vpl_` |
| Connection / Integration | Saved external endpoint with `secret://` credentials / its adapter health | `con_` |
| Tenant | The isolation boundary; foreign objects look identical to missing ones | — |
| Quota | Concurrent-use limits per role or tenant; a tenant without limits is denied | — |
| Job | Async handle for long operations (202 → poll) | — |
| Simulated | Provider/engine/VPN behaviour that does not touch real systems; labelled per object | — |
| Object page | A page for one object: header, tabs, actions (vCenter-style) | — |
| Inspector | Right-hand, non-modal properties panel bound to the current selection (Figma-style) | — |
| Approvals inbox | Single queue of decisions for the signed-in user (Linear-style) | — |
| Jobs tray | Session list of running/finished async jobs (vCenter "Recent tasks") | — |
| Live mode | Designer mode showing a range's runtime state and lifecycle controls | — |
