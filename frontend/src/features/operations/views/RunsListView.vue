<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  usePolling,
  useToasts,
} from '../../../shell'
import { operationsApi } from '../api'
import type { RangeSummaryView, RunView } from '../types'
import {
  RUN_STATE_OPTIONS,
  canCreateRun,
  canEmergencyStopRun,
  formatOpsTimestamp,
  isPocCharterBoundError,
  shortHash,
  toIsoFromLocalInput,
} from '../utils'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const { confirm } = useConfirm()
const toasts = useToasts()
const uid = useId()

const stateFilterId = `cr-runs-state-${uid}`
const createPlanIdInput = `cr-runs-plan-${uid}`
const createRangeSelectId = `cr-runs-rng-sel-${uid}`
const createRangeInputId = `cr-runs-rng-inp-${uid}`
const createSeedInputId = `cr-runs-seed-${uid}`
const createStartsInputId = `cr-runs-starts-${uid}`

// Table state
const runs = ref<RunView[]>([])
const total = ref(0)
const limit = ref(25)
const offset = ref(0)
const sortToken = ref('-created_at')
const searchQuery = ref('')
const stateFilter = ref('')
const loading = ref(true)
const listError = ref<ApiError | { code: string; message: string } | null>(null)

// Create Run Dialog state
const createModalOpen = ref(false)
const activeRanges = ref<RangeSummaryView[]>([])
const planId = ref('')
const rangeId = ref('')
const reservationHint = ref('')
const seed = ref(1)
const startsAtLocal = ref('')
const createBusy = ref(false)
const createError = ref<ApiError | { code: string; message: string } | null>(null)
const pocGuidanceError = ref<ApiError | null>(null)

const mayCreateRun = computed(() => canCreateRun(auth))
const mayStopRun = computed(() => canEmergencyStopRun(auth))

const hasLiveRuns = computed(() => runs.value.some((r) => r.state !== 'closed'))

const columns: DataTableColumn<RunView>[] = [
  { key: 'id', label: 'Run / Test Case', sortable: false },
  { key: 'state', label: 'State', sortable: true, width: '140px' },
  { key: 'safety_class', label: 'Safety Class', sortable: true, width: '170px' },
  { key: 'manifest_hash', label: 'Manifest Pin', sortable: false, width: '190px' },
  { key: 'approvals', label: 'Approvals', sortable: false, width: '170px' },
  { key: 'result', label: 'Validity / End', sortable: false, width: '150px' },
  { key: 'created_at', label: 'Created', sortable: true, width: '175px' },
]

const selectedRangeRecord = computed(
  () => activeRanges.value.find((r) => r.id === rangeId.value.trim()) ?? null,
)

const resolvedPocReservationId = computed(() => {
  const fromDetails = pocGuidanceError.value?.details?.reservation_id
  if (typeof fromDetails === 'string' && fromDetails) return fromDetails
  if (selectedRangeRecord.value?.reservation_id) return selectedRangeRecord.value.reservation_id
  return reservationHint.value || undefined
})

async function loadRuns(silent = false) {
  if (!silent) loading.value = true
  listError.value = null
  try {
    const res = await operationsApi.listRuns({
      limit: limit.value,
      offset: offset.value,
      sort: sortToken.value || undefined,
      q: searchQuery.value || undefined,
      state: stateFilter.value || undefined,
    })
    runs.value = res.items
    total.value = res.total
  } catch (err) {
    listError.value =
      err instanceof ApiError
        ? err
        : { code: 'runs_load_failed', message: 'Unable to load evaluation runs.' }
  } finally {
    if (!silent) loading.value = false
  }
}

const poller = usePolling({
  fetcher: () => loadRuns(true),
  intervalMs: 2500,
  immediate: false,
})

watch(
  hasLiveRuns,
  (live) => {
    if (live) poller.start()
    else poller.stop()
  },
  { immediate: true },
)

async function openCreateModal() {
  createError.value = null
  pocGuidanceError.value = null
  createModalOpen.value = true
  try {
    const res = await operationsApi.listRanges({ state: 'active', limit: 100 })
    activeRanges.value = res.items
    if (!rangeId.value && reservationHint.value) {
      const match = res.items.find((r) => r.reservation_id === reservationHint.value)
      if (match) rangeId.value = match.id
    }
    if (!rangeId.value && res.items.length > 0) {
      rangeId.value = res.items[0].id
    }
  } catch {
    activeRanges.value = []
  }
}

async function onSubmitCreateRun() {
  const cleanPlan = planId.value.trim()
  const cleanRange = rangeId.value.trim()
  if (!cleanPlan || !cleanRange) {
    createError.value = {
      code: 'missing_fields',
      message: 'Enter both a resolved Stimulus Plan ID (spl_...) and an Active Range ID (rng_...).',
    }
    return
  }
  createBusy.value = true
  createError.value = null
  pocGuidanceError.value = null
  try {
    const created = await operationsApi.createRun({
      stimulus_plan_id: cleanPlan,
      range_id: cleanRange,
      seed: Number.isFinite(seed.value) && seed.value >= 0 ? Math.floor(seed.value) : 0,
      starts_at: toIsoFromLocalInput(startsAtLocal.value),
    })
    createModalOpen.value = false
    toasts.success(`Created evaluation run ${created.id} (state: ${created.state}).`)
    await router.push(`/operations/runs/${created.id}`)
  } catch (err) {
    if (isPocCharterBoundError(err)) {
      pocGuidanceError.value = err
    } else if (err instanceof ApiError) {
      createError.value = err
    } else {
      createError.value = {
        code: 'run_create_failed',
        message: 'Failed to create evaluation run.',
      }
    }
  } finally {
    createBusy.value = false
  }
}

async function onQuickEmergencyStop(run: RunView) {
  const decision = await confirm({
    title: `Emergency Stop Run ${run.id}?`,
    message:
      'Synchronous emergency stop immediately halts every attached stimulus adapter for this run, transitions the run to Stopped, and preserves collected evidence as INVALID (never pass/fail).',
    confirmLabel: 'Emergency Stop Now',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Emergency stop reason',
    reasonPlaceholder: 'e.g. Target service instability observed during stimulus…',
  })
  if (!decision.confirmed) return
  try {
    const updated = await operationsApi.emergencyStopRun(run.id, decision.reason)
    toasts.warning(`Emergency stop executed for ${updated.id} (state: ${updated.state}).`)
    await loadRuns()
  } catch (err) {
    toasts.fromError(err, 'Emergency stop failed.')
  }
}

function openRunRow(row: RunView) {
  void router.push(`/operations/runs/${row.id}`)
}

function hydrateFromRouteQuery() {
  const qPlan = typeof route.query.planId === 'string' ? route.query.planId.trim() : ''
  const qRange = typeof route.query.rangeId === 'string' ? route.query.rangeId.trim() : ''
  const qRes =
    typeof route.query.reservationId === 'string' ? route.query.reservationId.trim() : ''
  if (qPlan) planId.value = qPlan
  if (qRange) rangeId.value = qRange
  if (qRes) reservationHint.value = qRes
  if (qPlan && mayCreateRun.value) {
    void openCreateModal()
  }
}

watch(
  () => [offset.value, limit.value, sortToken.value, searchQuery.value, stateFilter.value],
  () => {
    void loadRuns()
  },
)

onMounted(() => {
  void loadRuns()
  hydrateFromRouteQuery()
})
</script>

<template>
  <div class="cr-ops-page" data-testid="runs-list-view">
    <div class="cr-page-header">
      <div>
        <h1>Evaluation Runs &amp; Emergency Controls</h1>
        <p>
          Signed manifest-pinned stimulus runs with distinct multi-role approval, synchronized
          five-phase execution timelines, and synchronous emergency stop.
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center">
        <button
          type="button"
          class="cr-btn"
          data-testid="runs-refresh-btn"
          @click="loadRuns()"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button
          v-if="mayCreateRun"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="runs-open-create-btn"
          @click="openCreateModal"
        >
          <ShellIcon name="plus" :size="15" />
          <span>New Run from Plan</span>
        </button>
      </div>
    </div>

    <DataTable
      v-model:search="searchQuery"
      v-model:sort="sortToken"
      v-model:limit="limit"
      v-model:offset="offset"
      :columns="columns"
      :items="runs"
      :total="total"
      clickable-rows
      :loading="loading"
      :error="listError"
      search-placeholder="Search runs by ID, requester, or reservation…"
      empty-title="No evaluation runs yet"
      empty-description="Resolve a test case against an active range to produce a Stimulus Plan ID, then request a run."
      caption="Evaluation runs table"
      @row-click="openRunRow"
      @retry="loadRuns()"
    >
      <template #filters>
        <div style="display: inline-flex; align-items: center; gap: 6px">
          <label
            :for="stateFilterId"
            style="font-size: 12.5px; font-weight: 600; color: var(--cr-ink-secondary)"
          >
            State:
          </label>
          <select
            :id="stateFilterId"
            v-model="stateFilter"
            class="cr-select"
            style="width: auto; min-width: 140px; padding: 5px 8px; font-size: 12.5px"
            data-testid="runs-state-filter"
            @change="offset = 0"
          >
            <option value="">All states</option>
            <option v-for="opt in RUN_STATE_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>
      </template>

      <template #cell-id="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <RouterLink
              :to="`/operations/runs/${row.id}`"
              style="font-weight: 650; color: var(--cr-ink); text-decoration: underline"
              :data-testid="`run-link-${row.id}`"
              @click.stop
            >
              {{ row.id }}
            </RouterLink>
            <code class="cr-format-tag">
              {{ row.test_case.test_case_id ?? 'test_case' }}
              <span v-if="row.test_case.variant_id">({{ row.test_case.variant_id }})</span>
            </code>
          </div>
          <span class="cr-field-desc">
            Range: {{ row.range_id ?? '—' }} · Reservation: {{ row.reservation_id }} · By:
            {{ row.requested_by }}
          </span>
        </div>
      </template>

      <template #cell-state="{ row }">
        <StatusBadge :status="row.state" />
      </template>

      <template #cell-safety_class="{ row }">
        <StatusBadge :status="row.safety_class" />
      </template>

      <template #cell-manifest_hash="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <code class="cr-format-tag" :title="row.manifest_hash">
            {{ shortHash(row.manifest_hash, 12) }}
          </code>
          <span style="font-size: 11.5px; color: var(--cr-ink-secondary)">
            {{ row.signed ? 'Signed Manifest' : 'Unsigned Draft' }}
          </span>
        </div>
      </template>

      <template #cell-approvals="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px">
          <StatusBadge
            v-if="row.signed"
            status="approved"
            :label="`Signed (${row.approvals.length})`"
            :dot="false"
          />
          <template v-else-if="row.approval_required_roles.length > 0">
            <StatusBadge
              v-for="r in row.approval_required_roles"
              :key="r"
              status="waiting_for_approval"
              :label="`Needs: ${r}`"
              :dot="false"
            />
          </template>
          <span v-else class="cr-field-desc">—</span>
        </div>
      </template>

      <template #cell-result="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px; align-items: center">
          <StatusBadge v-if="row.result?.validity" :status="row.result.validity" />
          <StatusBadge
            v-else-if="row.end_condition"
            :status="row.end_condition"
            :dot="false"
          />
          <span v-else class="cr-field-desc">In progress</span>
        </div>
      </template>

      <template #cell-created_at="{ row }">
        <span style="font-size: 12.5px">{{ formatOpsTimestamp(row.created_at) }}</span>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; gap: 6px">
          <RouterLink
            :to="`/operations/runs/${row.id}`"
            class="cr-btn cr-btn-sm"
            :data-testid="`run-open-${row.id}`"
          >
            Console
          </RouterLink>
          <button
            v-if="mayStopRun && row.state !== 'closed' && !row.stop"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            :data-testid="`run-quick-stop-${row.id}`"
            @click="onQuickEmergencyStop(row)"
          >
            Emergency Stop
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Create Run from Resolved Stimulus Plan Dialog -->
    <ModalDialog
      :open="createModalOpen"
      title="Request Evaluation Run from Resolved Plan"
      wide
      test-id="create-run-dialog"
      @close="createModalOpen = false"
    >
      <div style="display: flex; flex-direction: column; gap: 14px">
        <div class="cr-banner cr-banner-info">
          <ShellIcon name="info" :size="18" />
          <div>
            Runs execute only server-stored plans produced by
            <code>POST /testcases/{id}/resolve</code>. All manifest pins, thresholds, and snapshot
            receipts are verified server-side.
          </div>
        </div>

        <!-- Criterion 4: Clear Guidance when attempting generic /runs on a POC Charter-Bound Range -->
        <div
          v-if="pocGuidanceError"
          class="cr-banner cr-banner-warning"
          role="alert"
          data-testid="poc-session-required-guidance"
        >
          <ShellIcon name="warning" :size="20" />
          <div style="flex: 1; display: flex; flex-direction: column; gap: 6px">
            <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
              <code class="cr-error-code" data-testid="poc-guidance-code">
                {{ pocGuidanceError.code }}
              </code>
              <strong>Charter-Bound / POC Range — Use POC Session Workflow</strong>
            </div>
            <p style="margin: 0; font-size: 13px">
              {{ pocGuidanceError.message }} Direct run creation on <code>/api/v1/runs</code> is
              refused so charter scope, baseline attestations, and stage gates are enforced first.
            </p>
            <div>
              <RouterLink
                :to="{
                  path: '/operations/poc',
                  query: {
                    reservationId: resolvedPocReservationId,
                    planId: planId.trim() || undefined,
                  },
                }"
                class="cr-btn cr-btn-sm cr-btn-primary"
                data-testid="poc-guidance-link"
                @click="createModalOpen = false"
              >
                Open POC Session Flow →
              </RouterLink>
            </div>
          </div>
        </div>

        <ErrorBanner
          v-if="createError"
          :error="createError"
          dismissible
          @dismiss="createError = null"
        />

        <form id="cr-create-run-form" novalidate @submit.prevent="onSubmitCreateRun">
          <div class="cr-field">
            <label class="cr-field-label" :for="createPlanIdInput">
              Stimulus Plan ID <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="createPlanIdInput"
              v-model="planId"
              type="text"
              class="cr-input"
              placeholder="spl_..."
              data-testid="create-run-plan-input"
            />
            <p class="cr-field-desc">
              Produced by resolving a test case on
              <RouterLink to="/operations/testcases">Test Cases &amp; Resolver</RouterLink>.
            </p>
          </div>

          <div v-if="activeRanges.length > 0" class="cr-field">
            <label class="cr-field-label" :for="createRangeSelectId">
              Select Active Range
            </label>
            <select
              :id="createRangeSelectId"
              v-model="rangeId"
              class="cr-select"
              data-testid="create-run-range-select"
            >
              <option v-for="rng in activeRanges" :key="rng.id" :value="rng.id">
                {{ rng.id }} (reservation {{ rng.reservation_id }} · site {{ rng.site }})
              </option>
            </select>
          </div>

          <div class="cr-field">
            <label class="cr-field-label" :for="createRangeInputId">
              Active Range ID <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="createRangeInputId"
              v-model="rangeId"
              type="text"
              class="cr-input"
              placeholder="rng_..."
              data-testid="create-run-range-input"
            />
          </div>

          <div
            style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px"
          >
            <div class="cr-field">
              <label class="cr-field-label" :for="createSeedInputId">Deterministic Seed</label>
              <input
                :id="createSeedInputId"
                v-model.number="seed"
                type="number"
                min="0"
                class="cr-input"
                data-testid="create-run-seed-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="createStartsInputId">
                Scheduled Start (optional; blank = immediately)
              </label>
              <input
                :id="createStartsInputId"
                v-model="startsAtLocal"
                type="datetime-local"
                class="cr-input"
                data-testid="create-run-starts-input"
              />
            </div>
          </div>
        </form>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" @click="createModalOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-create-run-form"
          class="cr-btn cr-btn-primary"
          :disabled="createBusy"
          data-testid="create-run-submit-btn"
        >
          {{ createBusy ? 'Requesting Run…' : 'Request Draft Run' }}
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
:deep(.cr-table-footer),
:deep(.cr-table-footer label),
.cr-field-desc,
.cr-field-label,
label {
  color: var(--cr-ink-secondary);
}
</style>
