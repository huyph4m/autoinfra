<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useId } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import {
  ApiError,
  DataTable,
  type DataTableColumn,
  ShellIcon,
  StatusBadge,
  apiClient,
  useAuth,
  usePolling,
} from '../../../shell'
import { instancesApi } from '../api'
import ExpiryCountdownBadge from '../components/ExpiryCountdownBadge.vue'
import type { InstanceView } from '../types'
import { DEFAULT_EXPIRY_WARNING_MINUTES, formatInstanceTimestamp } from '../utils'

interface ScenarioFilterOption {
  id: string
  title: string
}

const route = useRoute()
const auth = useAuth()

const uid = useId()
const stateFilterId = `cr-ins-state-${uid}`
const ownerFilterId = `cr-ins-owner-${uid}`
const scenarioFilterId = `cr-ins-scn-${uid}`
const expiringFilterId = `cr-ins-exp-${uid}`
const thresholdSelectId = `cr-ins-thresh-${uid}`

const items = ref<InstanceView[]>([])
const total = ref(0)
const limit = ref(25)
const offset = ref(0)
const sort = ref('-created_at')
const search = ref('')

const stateFilter = ref<string>('')
const ownerScope = ref<'all' | 'mine'>('all')
const scenarioFilter = ref<string>(
  typeof route.query.scenario_id === 'string' ? route.query.scenario_id : '',
)
const expiringWithin = ref<string>('')
const warningThresholdMinutes = ref<number>(DEFAULT_EXPIRY_WARNING_MINUTES)

const scenarioOptions = ref<ScenarioFilterOption[]>([])
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const initialLoading = ref(true)

const nowMs = ref(Date.now())
let clockTimer: ReturnType<typeof setInterval> | null = null

const columns: DataTableColumn<InstanceView>[] = [
  { key: 'title', label: 'Instance', sortable: true },
  { key: 'state', label: 'Range State', sortable: true, width: '150px' },
  { key: 'expires_at', label: 'Expiry Countdown', sortable: true, width: '220px' },
  { key: 'owner', label: 'Owner', sortable: true, width: '160px' },
  { key: 'created_at', label: 'Created', sortable: true, width: '185px' },
]

async function fetchInstances() {
  try {
    const expMins =
      expiringWithin.value !== '' && Number.isFinite(Number(expiringWithin.value))
        ? Number(expiringWithin.value)
        : undefined

    const res = await instancesApi.listInstances({
      q: search.value.trim() || undefined,
      state: stateFilter.value || undefined,
      owner: ownerScope.value === 'mine' ? (auth.state.user?.id ?? undefined) : undefined,
      scenario_id: scenarioFilter.value || undefined,
      expiring_within_minutes: expMins,
      sort: sort.value || undefined,
      limit: limit.value,
      offset: offset.value,
    })
    items.value = res.items
    total.value = res.total
    pageError.value = null
  } catch (err) {
    if (err instanceof ApiError) pageError.value = err
    else if (err instanceof Error) pageError.value = { code: 'instances_load_failed', message: err.message }
  } finally {
    initialLoading.value = false
  }
}

async function loadScenarioOptions() {
  if (!auth.hasPermission('topology.view')) return
  try {
    const res = await apiClient.list<ScenarioFilterOption>('/scenarios', {
      status: 'all',
      limit: 100,
    })
    scenarioOptions.value = res.items
  } catch {
    scenarioOptions.value = []
  }
}

const poller = usePolling({
  fetcher: fetchInstances,
  intervalMs: 2000,
  immediate: true,
})

function onFilterChange() {
  offset.value = 0
  void poller.refresh()
}

function clearFilters() {
  search.value = ''
  stateFilter.value = ''
  ownerScope.value = 'all'
  scenarioFilter.value = ''
  expiringWithin.value = ''
  offset.value = 0
  void poller.refresh()
}

onMounted(() => {
  void loadScenarioOptions()
  clockTimer = setInterval(() => {
    nowMs.value = Date.now()
  }, 1000)
})

onBeforeUnmount(() => {
  if (clockTimer !== null) {
    clearInterval(clockTimer)
    clockTimer = null
  }
})
</script>

<template>
  <div data-testid="instances-list-view">
    <div class="cr-page-header">
      <div>
        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
          <h1 style="margin: 0">Scenario Instances</h1>
          <StatusBadge
            status="running"
            label="Live updates"
            data-testid="instances-live-indicator"
          />
        </div>
        <p style="margin-top: 4px">
          Provisioned range instances, live reservation countdowns, and tenant-scoped fleet operations.
        </p>
      </div>

      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
        <label :for="thresholdSelectId" style="display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--cr-ink-secondary)">
          <span>Warning threshold:</span>
          <select
            :id="thresholdSelectId"
            v-model.number="warningThresholdMinutes"
            class="cr-select cr-select-compact"
            data-testid="instances-warning-threshold"
          >
            <option :value="15">15m</option>
            <option :value="60">60m</option>
            <option :value="240">4h</option>
            <option :value="1440">24h</option>
          </select>
        </label>

        <button
          type="button"
          class="cr-btn"
          data-testid="instances-refresh-btn"
          @click="poller.refresh()"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>

        <RouterLink
          v-if="auth.hasPermission('topology.view')"
          to="/scenarios"
          class="cr-btn cr-btn-primary"
          data-testid="instances-go-scenarios-btn"
        >
          <ShellIcon name="scenarios" :size="15" />
          <span>Launch from Scenario</span>
        </RouterLink>
      </div>
    </div>

    <DataTable
      :columns="columns"
      :items="items"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      search-placeholder="Search instances by title, ID, scenario, or owner…"
      :loading="initialLoading"
      :error="pageError"
      empty-title="No scenario instances match the current filters"
      empty-description="Launch an approved scenario revision or adjust state and expiry filters."
      caption="Scenario instances fleet table"
      @update:search="(v) => (search = v)"
      @update:sort="(v) => (sort = v)"
      @update:limit="(v) => (limit = v)"
      @update:offset="(v) => (offset = v)"
      @query-change="poller.refresh()"
      @retry="poller.refresh()"
    >
      <template #filters>
        <div>
          <label :for="stateFilterId" class="cr-sr-only">Filter by state</label>
          <select
            :id="stateFilterId"
            v-model="stateFilter"
            class="cr-select cr-select-compact"
            aria-label="Filter by state"
            data-testid="instances-state-filter"
            @change="onFilterChange"
          >
            <option value="">Active fleet (non-archived)</option>
            <option value="active">Active</option>
            <option value="launching">Launching</option>
            <option value="provisioning">Provisioning</option>
            <option value="suspended">Suspended</option>
            <option value="expiring">Expiring</option>
            <option value="degraded">Degraded</option>
            <option value="failed">Failed</option>
            <option value="archived">Archived</option>
            <option value="all">All (incl. archived)</option>
          </select>
        </div>

        <div>
          <label :for="ownerFilterId" class="cr-sr-only">Filter by owner</label>
          <select
            :id="ownerFilterId"
            v-model="ownerScope"
            class="cr-select cr-select-compact"
            aria-label="Filter by owner"
            data-testid="instances-owner-filter"
            @change="onFilterChange"
          >
            <option value="all">All visible owners</option>
            <option value="mine">Owned by me</option>
          </select>
        </div>

        <div>
          <label :for="scenarioFilterId" class="cr-sr-only">Filter by scenario</label>
          <select
            :id="scenarioFilterId"
            v-model="scenarioFilter"
            class="cr-select cr-select-compact"
            aria-label="Filter by scenario"
            data-testid="instances-scenario-filter"
            @change="onFilterChange"
          >
            <option value="">All scenarios</option>
            <option v-for="scn in scenarioOptions" :key="scn.id" :value="scn.id">
              {{ scn.title }} ({{ scn.id.slice(0, 12) }})
            </option>
          </select>
        </div>

        <div>
          <label :for="expiringFilterId" class="cr-sr-only">Expiring within</label>
          <select
            :id="expiringFilterId"
            v-model="expiringWithin"
            class="cr-select cr-select-compact"
            aria-label="Expiring within"
            data-testid="instances-expiring-filter"
            @change="onFilterChange"
          >
            <option value="">Any expiry</option>
            <option value="15">Expiring ≤ 15m</option>
            <option value="60">Expiring ≤ 60m</option>
            <option value="240">Expiring ≤ 4h</option>
            <option value="1440">Expiring ≤ 24h</option>
          </select>
        </div>

        <button
          v-if="search || stateFilter || ownerScope !== 'all' || scenarioFilter || expiringWithin"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-ghost"
          data-testid="instances-clear-filters"
          @click="clearFilters"
        >
          Clear filters
        </button>
      </template>

      <template #cell-title="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <RouterLink
            :to="`/instances/${row.id}`"
            class="cr-instance-link"
            :data-testid="`instance-link-${row.id}`"
          >
            {{ row.title }}
          </RouterLink>
          <div style="font-family: var(--cr-mono); font-size: 11.5px; color: var(--cr-ink-muted)">
            {{ row.id }} · Scenario {{ row.scenario_id }}
          </div>
        </div>
      </template>

      <template #cell-state="{ row }">
        <StatusBadge :status="row.state" :data-testid="`instance-state-${row.id}`" />
      </template>

      <template #cell-expires_at="{ row }">
        <ExpiryCountdownBadge
          :expires-at="row.expires_at"
          :instance-state="row.state"
          :now-ms="nowMs"
          :warning-threshold-minutes="warningThresholdMinutes"
        />
      </template>

      <template #cell-owner="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <code style="font-size: 12px">{{ row.owner }}</code>
          <span v-if="row.shared_with.length > 0" style="font-size: 11.5px; color: var(--cr-ink-muted)">
            Shared with {{ row.shared_with.length }}
          </span>
        </div>
      </template>

      <template #cell-created_at="{ row }">
        <span style="font-size: 12.5px; color: var(--cr-ink-secondary)">
          {{ formatInstanceTimestamp(row.created_at) }}
        </span>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; gap: 6px">
          <RouterLink
            :to="`/instances/${row.id}`"
            class="cr-btn cr-btn-sm cr-btn-primary"
            :aria-label="`Inspect instance ${row.title}`"
            :data-testid="`instance-inspect-${row.id}`"
          >
            Inspect
          </RouterLink>
          <RouterLink
            v-if="auth.hasPermission('topology.view')"
            :to="`/scenarios/${row.scenario_id}`"
            class="cr-btn cr-btn-sm"
            :aria-label="`Open scenario for ${row.title}`"
          >
            Scenario
          </RouterLink>
        </div>
      </template>
    </DataTable>
  </div>
</template>

<style scoped>
.cr-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
.cr-select-compact {
  padding: 6px 9px;
  font-size: 12.5px;
  width: auto;
}
.cr-instance-link {
  font-weight: 650;
  color: var(--cr-ink);
  text-decoration: none;
}
.cr-instance-link:hover {
  color: var(--cr-primary);
  text-decoration: underline;
}
:deep(.cr-table-footer label) {
  color: var(--cr-ink-secondary);
}
</style>
