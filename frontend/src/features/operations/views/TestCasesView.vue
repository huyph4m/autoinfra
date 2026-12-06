<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue'
import { useRouter } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  LoadingState,
  ModalDialog,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  useAuth,
  useToasts,
} from '../../../shell'
import { operationsApi } from '../api'
import type {
  RangeSummaryView,
  ReservationSummaryView,
  ResolutionView,
  TestCaseDetailView,
  TestCaseSummary,
} from '../types'
import {
  CONTROL_CLASS_OPTIONS,
  SAFETY_CLASS_OPTIONS,
  SCENARIO_FAMILY_OPTIONS,
  canCreateRun,
  canResolveTestCase,
  formatOpsDuration,
  sanitizeOperationsText,
  shortHash,
} from '../utils'

const auth = useAuth()
const router = useRouter()
const toasts = useToasts()
const uid = useId()

const controlFilterId = `cr-tc-ctrl-${uid}`
const safetyFilterId = `cr-tc-safe-${uid}`
const familyFilterId = `cr-tc-fam-${uid}`
const tagFilterId = `cr-tc-tag-${uid}`
const resolveResSelectId = `cr-tc-res-sel-${uid}`
const resolveResInputId = `cr-tc-res-inp-${uid}`
const resolveVariantId = `cr-tc-var-${uid}`
const resolveModeId = `cr-tc-mode-${uid}`

// Table & Filters state
const allItems = ref<TestCaseSummary[]>([])
const loading = ref(true)
const listError = ref<ApiError | { code: string; message: string } | null>(null)
const searchQuery = ref('')
const controlFilter = ref('')
const safetyFilter = ref('')
const familyFilter = ref('')
const tagFilter = ref('')
const sortToken = ref('id')
const pageLimit = ref(25)
const pageOffset = ref(0)

// Detail Drawer state
const drawerOpen = ref(false)
const detailLoading = ref(false)
const detailError = ref<ApiError | { code: string; message: string } | null>(null)
const selectedDetail = ref<TestCaseDetailView | null>(null)

// Resolve Plan Modal state
const resolveModalOpen = ref(false)
const resolveTargetCase = ref<TestCaseSummary | null>(null)
const resolveTargetDetail = ref<TestCaseDetailView | null>(null)
const heldReservations = ref<ReservationSummaryView[]>([])
const activeRanges = ref<RangeSummaryView[]>([])
const resolveReservationId = ref('')
const resolveVariant = ref('')
const resolveMode = ref<'observation' | 'enforcement'>('observation')
const resolving = ref(false)
const resolveError = ref<ApiError | { code: string; message: string } | null>(null)
const resolution = ref<ResolutionView | null>(null)

const mayResolve = computed(() => canResolveTestCase(auth))
const mayCreateRun = computed(() => canCreateRun(auth))

const columns: DataTableColumn<TestCaseSummary>[] = [
  { key: 'id', label: 'Test Case', sortable: true },
  { key: 'control_class', label: 'Control Class', sortable: true, width: '150px' },
  { key: 'safety_class', label: 'Safety Class', sortable: true, width: '175px' },
  { key: 'scenario_family', label: 'Family', sortable: true, width: '145px' },
  { key: 'requirements', label: 'Reqs', sortable: false, width: '75px', align: 'right' },
  { key: 'tags', label: 'Tags', sortable: false },
]

const filteredItems = computed<TestCaseSummary[]>(() => {
  const fam = familyFilter.value.trim().toLowerCase()
  const tg = tagFilter.value.trim().toLowerCase()
  return allItems.value.filter((item) => {
    if (fam && item.scenario_family.toLowerCase() !== fam) return false
    if (tg && !item.tags.some((t) => t.toLowerCase().includes(tg))) return false
    return true
  })
})

const hasActiveFilters = computed(
  () =>
    Boolean(
      searchQuery.value ||
        controlFilter.value ||
        safetyFilter.value ||
        familyFilter.value ||
        tagFilter.value,
    ),
)

const rangeByReservation = computed(() => {
  const map = new Map<string, RangeSummaryView>()
  for (const r of activeRanges.value) {
    map.set(r.reservation_id, r)
  }
  return map
})

const selectedRangeForResolvedPlan = computed(() => {
  const resId = resolveReservationId.value.trim()
  if (!resId) return null
  return rangeByReservation.value.get(resId) ?? null
})

const variantChoices = computed(() => {
  if (resolveTargetDetail.value?.test_case.variants?.length) {
    return resolveTargetDetail.value.test_case.variants
  }
  return (resolveTargetCase.value?.variants ?? ['default']).map((id) => ({
    id,
    title: id,
  }))
})

async function loadCatalog() {
  loading.value = true
  listError.value = null
  try {
    const res = await operationsApi.listTestCases({
      limit: 200,
      offset: 0,
      control_class: controlFilter.value || undefined,
      safety_class: safetyFilter.value || undefined,
    })
    allItems.value = res.items
  } catch (err) {
    listError.value =
      err instanceof ApiError
        ? err
        : { code: 'testcase_load_failed', message: 'Unable to load test-case catalog.' }
  } finally {
    loading.value = false
  }
}

function clearFilters() {
  const needReload = Boolean(controlFilter.value || safetyFilter.value)
  searchQuery.value = ''
  controlFilter.value = ''
  safetyFilter.value = ''
  familyFilter.value = ''
  tagFilter.value = ''
  pageOffset.value = 0
  if (needReload) {
    void loadCatalog()
  }
}

async function onServerFilterChange() {
  pageOffset.value = 0
  await loadCatalog()
}

async function openDetailDrawer(summary: TestCaseSummary) {
  drawerOpen.value = true
  detailLoading.value = true
  detailError.value = null
  selectedDetail.value = null
  try {
    selectedDetail.value = await operationsApi.getTestCase(summary.id)
  } catch (err) {
    detailError.value =
      err instanceof ApiError
        ? err
        : { code: 'testcase_detail_failed', message: 'Failed to load test case details.' }
  } finally {
    detailLoading.value = false
  }
}

async function openResolveDialog(summary: TestCaseSummary) {
  resolveTargetCase.value = summary
  resolveTargetDetail.value =
    selectedDetail.value?.id === summary.id ? selectedDetail.value : null
  resolveVariant.value = summary.variants[0] ?? 'default'
  resolveMode.value = 'observation'
  resolveError.value = null
  resolution.value = null
  resolveModalOpen.value = true

  // Fetch full test case variants + held reservations + active ranges in parallel
  const tasks: Promise<unknown>[] = []
  if (!resolveTargetDetail.value) {
    tasks.push(
      operationsApi
        .getTestCase(summary.id)
        .then((d) => {
          resolveTargetDetail.value = d
          if (d.test_case.variants.length > 0 && !resolveVariant.value) {
            resolveVariant.value = d.test_case.variants[0].id
          }
        })
        .catch(() => undefined),
    )
  }
  tasks.push(
    operationsApi
      .listReservations({ state: 'held', limit: 100 })
      .then((r) => {
        heldReservations.value = r.items
        if (!resolveReservationId.value && r.items.length > 0) {
          resolveReservationId.value = r.items[0].id
        }
      })
      .catch(() => {
        heldReservations.value = []
      }),
  )
  tasks.push(
    operationsApi
      .listRanges({ state: 'active', limit: 100 })
      .then((r) => {
        activeRanges.value = r.items
        if (!resolveReservationId.value && r.items.length > 0) {
          resolveReservationId.value = r.items[0].reservation_id
        }
      })
      .catch(() => {
        activeRanges.value = []
      }),
  )
  await Promise.all(tasks)
}

async function onSubmitResolve() {
  if (!resolveTargetCase.value) return
  const resId = resolveReservationId.value.trim()
  if (!resId) {
    resolveError.value = {
      code: 'reservation_required',
      message: 'Select an active range reservation or enter a held reservation ID.',
    }
    return
  }
  resolving.value = true
  resolveError.value = null
  resolution.value = null
  try {
    const out = await operationsApi.resolveTestCase(resolveTargetCase.value.id, {
      reservation_id: resId,
      variant_id: resolveVariant.value || null,
      enforcement_mode: resolveMode.value,
    })
    resolution.value = out
    if (out.status === 'resolved') {
      toasts.success(`Resolved explainable stimulus plan ${out.plan_id ?? ''}.`)
    } else if (out.status === 'needs_authoring') {
      toasts.warning('Resolution returned NEEDS_AUTHORING — no silent adapter fallback.')
    } else {
      toasts.warning('Resolution refused by topology or safety policy.')
    }
  } catch (err) {
    resolveError.value =
      err instanceof ApiError
        ? err
        : { code: 'resolve_failed', message: 'Failed to resolve stimulus plan.' }
  } finally {
    resolving.value = false
  }
}

async function copyPlanId(planId: string) {
  try {
    await navigator.clipboard?.writeText(planId)
    toasts.info(`Copied plan ID ${planId}.`)
  } catch {
    toasts.info(`Plan ID: ${planId}`)
  }
}

async function copyTestCaseId(testCaseId: string) {
  try {
    await navigator.clipboard?.writeText(testCaseId)
    toasts.info(`Copied test case ID ${testCaseId}.`)
  } catch {
    toasts.info(`Test case ID: ${testCaseId}`)
  }
}

function goToCreateRun(planId: string) {
  const resId = resolveReservationId.value.trim()
  const rng = selectedRangeForResolvedPlan.value
  resolveModalOpen.value = false
  void router.push({
    path: '/operations/runs',
    query: {
      planId,
      reservationId: resId || undefined,
      rangeId: rng?.id || undefined,
    },
  })
}

function goToPocWithPlan(planId: string) {
  const resId = resolveReservationId.value.trim()
  resolveModalOpen.value = false
  void router.push({
    path: '/operations/poc',
    query: {
      planId,
      reservationId: resId || undefined,
    },
  })
}

onMounted(() => {
  void loadCatalog()
})
</script>

<template>
  <div class="cr-ops-page" data-testid="testcases-view">
    <div class="cr-page-header">
      <div>
        <h1>Test-Case Catalog &amp; Stimulus Resolver</h1>
        <p>
          Tool-independent evaluation catalog across IDS, IPS, NGFW, Database Firewall, and EDR
          controls. Preview explainable adapter bindings against an active range with zero silent
          fallback.
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center">
        <button
          type="button"
          class="cr-btn"
          data-testid="testcases-refresh-btn"
          @click="loadCatalog"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>
    </div>

    <DataTable
      v-model:search="searchQuery"
      v-model:sort="sortToken"
      v-model:limit="pageLimit"
      v-model:offset="pageOffset"
      :columns="columns"
      :items="filteredItems"
      client-side
      clickable-rows
      :loading="loading"
      :error="listError"
      search-placeholder="Search test cases by ID, title, objective, or tag…"
      empty-title="No matching test cases"
      empty-description="Clear or adjust control class, safety class, family, or tag filters."
      caption="Evaluation test-case catalog"
      @row-click="openDetailDrawer"
      @retry="loadCatalog"
    >
      <template #filters>
        <div class="cr-ops-inline-filter">
          <label :for="controlFilterId" class="cr-ops-filter-label">Control:</label>
          <select
            :id="controlFilterId"
            v-model="controlFilter"
            class="cr-select cr-ops-filter-select"
            data-testid="testcases-control-filter"
            @change="onServerFilterChange"
          >
            <option value="">All controls</option>
            <option v-for="opt in CONTROL_CLASS_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <div class="cr-ops-inline-filter">
          <label :for="safetyFilterId" class="cr-ops-filter-label">Safety:</label>
          <select
            :id="safetyFilterId"
            v-model="safetyFilter"
            class="cr-select cr-ops-filter-select"
            data-testid="testcases-safety-filter"
            @change="onServerFilterChange"
          >
            <option value="">All safety classes</option>
            <option v-for="opt in SAFETY_CLASS_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <div class="cr-ops-inline-filter">
          <label :for="familyFilterId" class="cr-ops-filter-label">Family:</label>
          <select
            :id="familyFilterId"
            v-model="familyFilter"
            class="cr-select cr-ops-filter-select"
            data-testid="testcases-family-filter"
            @change="pageOffset = 0"
          >
            <option value="">All families</option>
            <option v-for="opt in SCENARIO_FAMILY_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>

        <div class="cr-ops-inline-filter">
          <label :for="tagFilterId" class="cr-ops-filter-label">Tag:</label>
          <input
            :id="tagFilterId"
            v-model="tagFilter"
            type="search"
            class="cr-input cr-ops-filter-input"
            placeholder="e.g. baseline, edr"
            data-testid="testcases-tag-filter"
            @input="pageOffset = 0"
          />
        </div>

        <button
          v-if="hasActiveFilters"
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="testcases-clear-filters"
          @click="clearFilters"
        >
          Clear filters
        </button>
      </template>

      <template #cell-id="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <span style="font-weight: 650" :data-testid="`testcase-title-${row.id}`">
              {{ row.title }}
            </span>
            <code class="cr-format-tag">{{ row.id }} · v{{ row.number }}</code>
          </div>
          <span class="cr-field-desc" style="max-width: 520px">
            {{ sanitizeOperationsText(row.objective) }}
          </span>
        </div>
      </template>

      <template #cell-control_class="{ row }">
        <StatusBadge :status="row.control_class" :dot="false" />
      </template>

      <template #cell-safety_class="{ row }">
        <StatusBadge :status="row.safety_class" />
      </template>

      <template #cell-scenario_family="{ row }">
        <code class="cr-format-tag">{{ row.scenario_family }}</code>
      </template>

      <template #cell-requirements="{ row }">
        <span style="font-weight: 600">{{ row.requirements }}</span>
      </template>

      <template #cell-tags="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px">
          <span v-for="tag in row.tags" :key="tag" class="cr-format-tag">
            {{ tag }}
          </span>
        </div>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; gap: 6px">
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`testcase-inspect-${row.id}`"
            @click="openDetailDrawer(row)"
          >
            Inspect
          </button>
          <button
            v-if="mayResolve"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-primary"
            :data-testid="`testcase-resolve-${row.id}`"
            @click="openResolveDialog(row)"
          >
            Resolve Plan
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Test Case Detail Inspector Drawer -->
    <SlideDrawer
      :open="drawerOpen"
      :title="selectedDetail?.title ?? 'Test Case Inspector'"
      :subtitle="selectedDetail ? `${selectedDetail.id} · Revision v${selectedDetail.number}` : ''"
      test-id="testcase-detail-drawer"
      @close="drawerOpen = false"
    >
      <LoadingState v-if="detailLoading" label="Loading test-case specification…" />
      <ErrorBanner v-else-if="detailError" :error="detailError" />
      <div v-else-if="selectedDetail" style="display: flex; flex-direction: column; gap: 16px">
        <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center">
          <StatusBadge :status="selectedDetail.control_class" :dot="false" />
          <StatusBadge :status="selectedDetail.safety_class" />
          <code class="cr-format-tag">family: {{ selectedDetail.scenario_family }}</code>
          <code class="cr-format-tag" :title="selectedDetail.content_hash">
            {{ shortHash(selectedDetail.content_hash) }}
          </code>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            style="margin-left: auto"
            data-testid="drawer-copy-id-btn"
            @click="copyTestCaseId(selectedDetail.id)"
          >
            Copy ID
          </button>
        </div>

        <section class="cr-card" style="padding: 14px 16px">
          <h3 class="cr-ops-section-h3">Objective</h3>
          <p style="margin: 0; font-size: 13.5px; line-height: 1.5">
            {{ sanitizeOperationsText(selectedDetail.test_case.objective) }}
          </p>
          <div
            v-if="selectedDetail.test_case.prerequisites?.length"
            style="margin-top: 10px"
          >
            <strong style="font-size: 12.5px">Prerequisites:</strong>
            <ul class="cr-ops-compact-list">
              <li v-for="(pre, idx) in selectedDetail.test_case.prerequisites" :key="idx">
                {{ sanitizeOperationsText(pre) }}
              </li>
            </ul>
          </div>
        </section>

        <section class="cr-card" style="padding: 14px 16px">
          <h3 class="cr-ops-section-h3">
            Stimulus Requirements ({{ selectedDetail.test_case.requirements.length }})
          </h3>
          <div style="display: flex; flex-direction: column; gap: 10px">
            <div
              v-for="req in selectedDetail.test_case.requirements"
              :key="req.id"
              class="cr-ops-subcard"
              :data-testid="`testcase-req-${req.id}`"
            >
              <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
                <code class="cr-format-tag" style="font-weight: 700">{{ req.id }}</code>
                <StatusBadge :status="req.input_kind" tone="info" :dot="false" />
                <StatusBadge
                  v-if="req.require_inspection"
                  status="inspection_required"
                  label="Inspection Path Required"
                  tone="warning"
                  :dot="false"
                />
                <StatusBadge
                  v-if="req.snapshot_required"
                  status="snapshot_required"
                  label="Pre-Stimulus Snapshot Required"
                  tone="warning"
                  :dot="false"
                />
              </div>

              <p v-if="req.description" class="cr-field-desc" style="margin-top: 6px">
                {{ sanitizeOperationsText(req.description) }}
              </p>

              <dl class="cr-ops-kv-grid" style="margin-top: 8px">
                <div v-if="req.source_role || req.destination_role">
                  <dt>Logical Path</dt>
                  <dd>{{ req.source_role ?? 'endpoint' }} → {{ req.destination_role ?? 'target' }}</dd>
                </div>
                <div v-if="req.protocol">
                  <dt>Protocol / Ports</dt>
                  <dd>
                    {{ req.protocol.toUpperCase() }}
                    <span v-if="req.ports?.length">({{ req.ports.join(', ') }})</span>
                  </dd>
                </div>
                <div v-if="req.profile">
                  <dt>Profile Ref</dt>
                  <dd><code class="cr-format-tag">{{ req.profile }}</code></dd>
                </div>
                <div v-if="req.rate_pps || req.duration_seconds">
                  <dt>Rate / Duration</dt>
                  <dd>
                    <span v-if="req.rate_pps">{{ req.rate_pps.toLocaleString() }} pps · </span>
                    <span>{{ formatOpsDuration(req.duration_seconds) }}</span>
                  </dd>
                </div>
                <div v-if="req.capabilities?.length">
                  <dt>Required Capabilities</dt>
                  <dd>{{ req.capabilities.join(', ') }}</dd>
                </div>
                <div v-if="req.technique_ids?.length">
                  <dt>ATT&amp;CK Metadata</dt>
                  <dd>{{ req.technique_ids.join(', ') }}</dd>
                </div>
                <div v-if="req.adversary_profile">
                  <dt>Adversary Profile</dt>
                  <dd>{{ req.adversary_profile }} ({{ req.planner ?? 'default' }})</dd>
                </div>
                <div v-if="req.target_os?.length">
                  <dt>Target OS</dt>
                  <dd>{{ req.target_os.join(', ') }}</dd>
                </div>
                <div v-if="req.expected_telemetry?.length">
                  <dt>Expected Telemetry</dt>
                  <dd>
                    <span
                      v-for="tel in req.expected_telemetry"
                      :key="tel"
                      class="cr-format-tag"
                      style="margin-right: 4px"
                    >
                      {{ tel }}
                    </span>
                  </dd>
                </div>
              </dl>
            </div>
          </div>
        </section>

        <section class="cr-card" style="padding: 14px 16px">
          <h3 class="cr-ops-section-h3">Declared Variants</h3>
          <div style="display: flex; flex-wrap: wrap; gap: 8px">
            <div
              v-for="v in selectedDetail.test_case.variants"
              :key="v.id"
              class="cr-ops-subcard"
              style="flex: 1 1 160px"
            >
              <strong>{{ v.title }}</strong>
              <code class="cr-format-tag" style="margin-left: 6px">{{ v.id }}</code>
              <div class="cr-field-desc" style="margin-top: 4px">
                <span v-if="v.rate_pps">{{ v.rate_pps.toLocaleString() }} pps · </span>
                <span v-if="v.duration_seconds">{{ formatOpsDuration(v.duration_seconds) }}</span>
                <span v-if="!v.rate_pps && !v.duration_seconds">Requirement defaults</span>
              </div>
            </div>
          </div>
        </section>

        <section
          v-if="
            selectedDetail.test_case.expected_observations?.length ||
            selectedDetail.test_case.assertions?.length
          "
          class="cr-card"
          style="padding: 14px 16px"
        >
          <h3 class="cr-ops-section-h3">Expected Telemetry Observations &amp; Assertions</h3>
          <ul class="cr-ops-compact-list">
            <li
              v-for="obs in selectedDetail.test_case.expected_observations ?? []"
              :key="obs.id"
            >
              <code class="cr-format-tag">{{ obs.telemetry }}</code>
              {{ sanitizeOperationsText(obs.description) }}
            </li>
            <li v-for="asrt in selectedDetail.test_case.assertions ?? []" :key="asrt.id">
              <strong>Assertion ({{ asrt.id }}):</strong>
              {{ sanitizeOperationsText(asrt.statement) }}
            </li>
          </ul>
        </section>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" @click="drawerOpen = false">Close</button>
        <button
          v-if="selectedDetail && mayResolve"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="drawer-open-resolve-btn"
          @click="
            drawerOpen = false;
            openResolveDialog(selectedDetail)
          "
        >
          Resolve Plan Against Range…
        </button>
      </template>
    </SlideDrawer>

    <!-- Interactive Explainable Stimulus Resolver Dialog -->
    <ModalDialog
      :open="resolveModalOpen"
      :title="`Resolve Stimulus Plan — ${resolveTargetCase?.title ?? ''}`"
      wide
      test-id="resolve-plan-dialog"
      @close="resolveModalOpen = false"
    >
      <div style="display: flex; flex-direction: column; gap: 14px">
        <div class="cr-banner cr-banner-info">
          <ShellIcon name="info" :size="18" />
          <div>
            <strong>Deterministic Explainable Binding (Invariant 2):</strong>
            The resolver selects only approved, capability-matching stimulus adapters against your
            reservation's pinned topology. Missing capabilities return
            <code>needs_authoring</code> and policy violations return <code>rejected</code> — never
            a silent fallback or tool override.
          </div>
        </div>

        <ErrorBanner
          v-if="resolveError"
          :error="resolveError"
          dismissible
          @dismiss="resolveError = null"
        />

        <form id="cr-tc-resolve-form" novalidate @submit.prevent="onSubmitResolve">
          <div class="cr-ops-form-grid">
            <div v-if="heldReservations.length > 0" class="cr-field">
              <label class="cr-field-label" :for="resolveResSelectId">
                Held Range Reservations
              </label>
              <select
                :id="resolveResSelectId"
                v-model="resolveReservationId"
                class="cr-select"
                data-testid="resolve-reservation-select"
              >
                <option v-for="res in heldReservations" :key="res.id" :value="res.id">
                  {{ res.id }} ({{ res.site ?? 'site' }} · {{ res.approval_status }}
                  {{ rangeByReservation.has(res.id) ? `· range ${rangeByReservation.get(res.id)?.id}` : '' }})
                </option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="resolveResInputId">
                Reservation ID <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <input
                :id="resolveResInputId"
                v-model="resolveReservationId"
                type="text"
                class="cr-input"
                placeholder="res_..."
                data-testid="resolve-reservation-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="resolveVariantId">Variant</label>
              <select
                :id="resolveVariantId"
                v-model="resolveVariant"
                class="cr-select"
                data-testid="resolve-variant-select"
              >
                <option v-for="v in variantChoices" :key="v.id" :value="v.id">
                  {{ v.title }} ({{ v.id }})
                </option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="resolveModeId">Enforcement Mode</label>
              <select
                :id="resolveModeId"
                v-model="resolveMode"
                class="cr-select"
                data-testid="resolve-mode-select"
              >
                <option value="observation">Observation (observe-only)</option>
                <option value="enforcement">Enforcement (block/drop)</option>
              </select>
            </div>
          </div>
        </form>

        <!-- Outcome 1: RESOLVED -->
        <div
          v-if="resolution?.status === 'resolved' && resolution.plan"
          class="cr-ops-resolution-box"
          data-testid="resolution-resolved-panel"
        >
          <div
            class="cr-banner"
            style="
              background: var(--cr-success-bg);
              color: var(--cr-success-ink);
              border-color: var(--cr-success-border);
              align-items: center;
            "
          >
            <ShellIcon name="check" :size="18" />
            <div style="flex: 1">
              <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
                <StatusBadge status="resolved" label="RESOLVED" tone="success" />
                <span>
                  Frozen Plan ID:
                  <code class="cr-error-code" data-testid="resolved-plan-id">
                    {{ resolution.plan_id }}
                  </code>
                </span>
                <button
                  v-if="resolution.plan_id"
                  type="button"
                  class="cr-btn cr-btn-sm"
                  data-testid="copy-plan-id-btn"
                  @click="copyPlanId(resolution.plan_id)"
                >
                  Copy Plan ID
                </button>
              </div>
              <div style="font-size: 12.5px; margin-top: 4px">
                Topology revision <code>{{ resolution.plan.topology_revision.id }}</code>
                (v{{ resolution.plan.topology_revision.number }}) · Safety:
                <strong>{{ resolution.plan.safety_class }}</strong> · Mode:
                <strong>{{ resolution.plan.enforcement_mode }}</strong>
              </div>
            </div>
            <div v-if="resolution.plan_id" style="display: flex; gap: 6px; flex-wrap: wrap">
              <button
                v-if="mayCreateRun"
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                data-testid="resolved-create-run-btn"
                @click="goToCreateRun(resolution.plan_id)"
              >
                Create Run from Plan
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                data-testid="resolved-open-poc-btn"
                @click="goToPocWithPlan(resolution.plan_id)"
              >
                Use in POC Session
              </button>
            </div>
          </div>

          <!-- Explainable Adapter Bindings -->
          <div style="margin-top: 12px; display: flex; flex-direction: column; gap: 10px">
            <h3 class="cr-ops-section-h3">
              Explainable Adapter Bindings ({{ resolution.plan.bindings.length }})
            </h3>
            <div
              v-for="binding in resolution.plan.bindings"
              :key="binding.requirement_id"
              class="cr-ops-subcard"
              :data-testid="`resolved-binding-${binding.requirement_id}`"
            >
              <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
                <code class="cr-format-tag" style="font-weight: 700">
                  {{ binding.requirement_id }}
                </code>
                <span>→ Selected Engine:</span>
                <strong data-testid="resolved-selected-adapter">
                  {{ binding.adapter.name }} v{{ binding.adapter.version }}
                </strong>
                <code class="cr-format-tag">rule: {{ binding.binding_rule }}</code>
                <StatusBadge
                  v-if="binding.fallback_used"
                  status="fallback"
                  label="Approved Fallback"
                  tone="warning"
                  :dot="false"
                />
                <StatusBadge
                  v-else
                  status="preferred"
                  label="Preferred Engine"
                  tone="success"
                  :dot="false"
                />
              </div>

              <dl class="cr-ops-kv-grid" style="margin-top: 8px">
                <div>
                  <dt>Mapped Topology Nodes</dt>
                  <dd>
                    {{ (binding.source_nodes ?? []).join(', ') || 'endpoint' }} →
                    {{ (binding.destination_nodes ?? []).join(', ') || '—' }}
                    <span v-if="binding.inspection_node">
                      (inspected by <code>{{ binding.inspection_node }}</code>)
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>Pinned Profile &amp; Budget</dt>
                  <dd>
                    <code>{{ binding.profile ?? 'default' }}</code>
                    <span v-if="binding.rate_ceiling_pps">
                      · {{ binding.rate_ceiling_pps.toLocaleString() }} pps
                    </span>
                    <span v-if="binding.duration_seconds">
                      · {{ formatOpsDuration(binding.duration_seconds) }}
                    </span>
                  </dd>
                </div>
              </dl>

              <div style="margin-top: 8px">
                <strong style="font-size: 12px">Selection Rationale:</strong>
                <ul class="cr-ops-compact-list" data-testid="resolved-binding-rationale">
                  <li v-for="(rat, rIdx) in binding.rationale" :key="rIdx">
                    {{ sanitizeOperationsText(rat) }}
                  </li>
                </ul>
              </div>

              <div v-if="binding.rejected?.length" style="margin-top: 8px">
                <strong style="font-size: 12px">Rejected Candidates:</strong>
                <ul class="cr-ops-compact-list">
                  <li v-for="(rej, jIdx) in binding.rejected" :key="jIdx">
                    <code>{{ rej.adapter }}</code> —
                    <code class="cr-format-tag">{{ rej.code }}</code>:
                    {{ sanitizeOperationsText(rej.reason) }}
                  </li>
                </ul>
              </div>
            </div>
          </div>

          <!-- Planned Phase Durations & Approval Requirement -->
          <div class="cr-ops-subcard" style="margin-top: 10px">
            <strong style="font-size: 12.5px">Synchronized Timeline Phases:</strong>
            <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px">
              <span
                v-for="ph in resolution.plan.phases"
                :key="ph.phase"
                class="cr-format-tag"
              >
                {{ ph.phase }}: {{ formatOpsDuration(ph.duration_seconds) }}
              </span>
            </div>
            <div
              v-if="resolution.plan.approval_requirement?.required_approver_roles?.length"
              style="margin-top: 8px; font-size: 12.5px"
            >
              <strong>Required Manifest Approver Roles:</strong>
              {{ resolution.plan.approval_requirement.required_approver_roles.join(', ') }}
            </div>
          </div>
        </div>

        <!-- Outcome 2: NEEDS_AUTHORING (Invariant 2 — Zero Silent Fallback) -->
        <div
          v-else-if="resolution?.status === 'needs_authoring'"
          data-testid="needs-authoring-banner"
        >
          <div class="cr-banner cr-banner-warning" role="alert">
            <ShellIcon name="warning" :size="20" />
            <div style="flex: 1">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <StatusBadge status="needs_authoring" label="NEEDS_AUTHORING" tone="warning" />
                <strong>No Eligible Approved Stimulus Adapter — Zero Silent Fallback</strong>
              </div>
              <p style="margin: 6px 0 0; font-size: 13px">
                Safety Invariant 2 forbids substituting an unapproved or non-matching tool. Author
                or approve an adapter capability manifest covering the unmet requirement(s) below;
                no plan ID was produced and no override is permitted.
              </p>
            </div>
          </div>

          <div style="margin-top: 10px; display: flex; flex-direction: column; gap: 8px">
            <div
              v-for="gap in resolution.unmet"
              :key="gap.requirement_id"
              class="cr-ops-subcard"
              :data-testid="`unmet-req-${gap.requirement_id}`"
            >
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <code class="cr-format-tag" style="font-weight: 700">{{ gap.requirement_id }}</code>
                <code class="cr-format-tag">{{ gap.input_kind }}</code>
                <code v-if="gap.binding_rule" class="cr-format-tag">
                  rule: {{ gap.binding_rule }}
                </code>
              </div>
              <p style="margin: 6px 0 0; font-size: 13px">
                {{ sanitizeOperationsText(gap.reason) }}
              </p>
              <div v-if="gap.rejected?.length" style="margin-top: 6px">
                <strong style="font-size: 12px">Evaluated &amp; Rejected Candidates:</strong>
                <ul class="cr-ops-compact-list" data-testid="needs-authoring-rejected-list">
                  <li v-for="(cand, cIdx) in gap.rejected" :key="cIdx">
                    <code>{{ cand.adapter }}</code>
                    <span v-if="cand.version"> (v{{ cand.version }})</span> —
                    <code class="cr-format-tag">{{ cand.code }}</code>:
                    {{ sanitizeOperationsText(cand.reason) }}
                  </li>
                </ul>
              </div>
            </div>
          </div>
        </div>

        <!-- Outcome 3: REJECTED (Structural or Policy Rejection — Invariant 9) -->
        <div
          v-else-if="resolution?.status === 'rejected'"
          data-testid="resolution-rejected-banner"
        >
          <div class="cr-banner cr-banner-danger" role="alert">
            <ShellIcon name="error" :size="20" />
            <div style="flex: 1">
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <StatusBadge status="rejected" label="REJECTED" tone="danger" />
                <strong>Resolution Refused by Topology or Safety Policy (No Override)</strong>
              </div>
              <p style="margin: 6px 0 0; font-size: 13px">
                This test case cannot execute against the selected topology/reservation. No plan
                was created and policy rejections cannot be bypassed.
              </p>
            </div>
          </div>

          <div style="margin-top: 10px; display: flex; flex-direction: column; gap: 8px">
            <div
              v-for="(rej, idx) in resolution.rejections"
              :key="`${rej.code}-${idx}`"
              class="cr-ops-subcard"
              :data-testid="`rejection-item-${rej.code}`"
            >
              <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <code class="cr-error-code">{{ rej.code }}</code>
                <span v-if="rej.subject" class="cr-format-tag">subject: {{ rej.subject }}</span>
              </div>
              <p style="margin: 6px 0 0; font-size: 13px">
                {{ sanitizeOperationsText(rej.reason) }}
              </p>
              <div
                v-if="rej.decision?.rule_ids?.length"
                class="cr-field-desc"
                style="margin-top: 4px"
              >
                Policy rules: <code>{{ rej.decision.rule_ids.join(', ') }}</code>
              </div>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" @click="resolveModalOpen = false">Close</button>
        <button
          type="submit"
          form="cr-tc-resolve-form"
          class="cr-btn cr-btn-primary"
          :disabled="resolving"
          data-testid="resolve-submit-btn"
        >
          {{ resolving ? 'Resolving…' : 'Preview Stimulus Plan' }}
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-ops-inline-filter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.cr-ops-filter-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}
.cr-ops-filter-select {
  width: auto;
  min-width: 135px;
  padding: 5px 8px;
  font-size: 12.5px;
}
.cr-ops-filter-input {
  width: 150px;
  padding: 5px 8px;
  font-size: 12.5px;
}
.cr-ops-section-h3 {
  font-size: 14px;
  font-weight: 700;
  margin: 0 0 8px;
  color: var(--cr-ink);
}
.cr-ops-subcard {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 10px 12px;
}
.cr-ops-kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 8px 12px;
  margin: 0;
}
.cr-ops-kv-grid dt {
  font-size: 11.5px;
  font-weight: 650;
  color: var(--cr-ink-secondary);
}
.cr-ops-kv-grid dd {
  margin: 2px 0 0;
  font-size: 13px;
  color: var(--cr-ink);
}
.cr-ops-compact-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--cr-ink);
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.cr-ops-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px 14px;
}
:deep(.cr-table-footer),
:deep(.cr-table-footer label),
:deep(.cr-drawer-header .cr-field-desc),
.cr-field-desc,
.cr-field-label {
  color: var(--cr-ink-secondary);
}
</style>
