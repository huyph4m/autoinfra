<script setup lang="ts">
import { onMounted, ref, useId, watch } from 'vue'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ModalDialog,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  useAuth,
  useConfirm,
  usePolling,
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type { IntegrationSampleView, IntegrationView } from '../types'
import { formatTimestamp } from '../utils'

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const kindFilterId = `cr-health-kind-${useId()}`
const statusFilterId = `cr-health-status-${useId()}`
const maintFilterId = `cr-health-maint-${useId()}`
const maintNoteId = `cr-maint-note-${useId()}`

const search = ref('')
const kindFilter = ref('')
const statusFilter = ref('')
const maintenanceFilter = ref('')
const sort = ref('name')
const limit = ref(50)
const offset = ref(0)

const integrations = ref<IntegrationView[]>([])
const total = ref(0)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)
const liveEnabled = ref(true)
const checkingIds = ref<Set<string>>(new Set())

// Maintenance dialog state
const maintenanceTarget = ref<IntegrationView | null>(null)
const maintenanceNote = ref('')
const maintenanceBusy = ref(false)
const maintenanceError = ref<ApiError | { code: string; message: string } | null>(null)

// History drawer state
const historyTarget = ref<IntegrationView | null>(null)
const historySamples = ref<IntegrationSampleView[]>([])
const historyLoading = ref(false)
const historyError = ref<ApiError | Error | null>(null)

const columns: DataTableColumn<IntegrationView>[] = [
  { key: 'name', label: 'Integration', sortable: true },
  { key: 'kind', label: 'Kind', sortable: true },
  { key: 'status', label: 'Status / Availability', sortable: true },
  { key: 'reason', label: 'Reason Code' },
  { key: 'latency_ms', label: 'Latency' },
  { key: 'consecutive_failures', label: 'Failures', sortable: true },
  { key: 'last_checked_at', label: 'Last Check', sortable: true },
]

async function fetchBoard() {
  const maintParam =
    maintenanceFilter.value === 'true'
      ? true
      : maintenanceFilter.value === 'false'
        ? false
        : undefined
  const res = await adminApi.listIntegrations({
    q: search.value || undefined,
    kind: kindFilter.value || undefined,
    status: statusFilter.value || undefined,
    maintenance: maintParam,
    sort: sort.value || undefined,
    limit: limit.value,
    offset: offset.value,
  })
  integrations.value = res.items
  total.value = res.total
  return res
}

const poller = usePolling({
  fetcher: fetchBoard,
  intervalMs: 4000,
  immediate: false,
})

function toggleLiveUpdates() {
  if (liveEnabled.value) {
    poller.stop()
    liveEnabled.value = false
  } else {
    liveEnabled.value = true
    poller.start()
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    offset.value = 0
    void poller.refresh()
  },
)

onMounted(() => {
  poller.start()
})

async function onCheckNow(row: IntegrationView) {
  actionError.value = null
  const nextSet = new Set(checkingIds.value)
  nextSet.add(row.id)
  checkingIds.value = nextSet
  try {
    const updated = await adminApi.checkIntegrationNow(row.id)
    integrations.value = integrations.value.map((item) => (item.id === updated.id ? updated : item))
    toasts.success(`Checked ${updated.name}: ${updated.status} (${updated.observed_reason}).`)
    if (historyTarget.value?.id === row.id) {
      await loadHistory(updated)
    }
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'check_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    const cleaned = new Set(checkingIds.value)
    cleaned.delete(row.id)
    checkingIds.value = cleaned
  }
}

function openMaintenanceModal(row: IntegrationView) {
  maintenanceTarget.value = row
  maintenanceNote.value = row.maintenance.reason ?? ''
  maintenanceError.value = null
}

async function submitMaintenanceToggle() {
  const target = maintenanceTarget.value
  if (!target) return
  const nextEnabled = !target.maintenance.enabled

  const decision = await confirm({
    title: nextEnabled
      ? `Place "${target.name}" into maintenance mode?`
      : `Clear maintenance mode for "${target.name}"?`,
    message: nextEnabled
      ? 'While maintenance mode is active, pre-flight launch checks refuse new scenario launches targeting this integration.'
      : 'Clearing maintenance mode allows pre-flight launch checks to evaluate live health probes again.',
    confirmLabel: nextEnabled ? 'Enable maintenance' : 'Clear maintenance',
    tone: nextEnabled ? 'danger' : 'primary',
  })
  if (!decision.confirmed) return

  maintenanceBusy.value = true
  maintenanceError.value = null
  try {
    const updated = await adminApi.setIntegrationMaintenance(
      target.id,
      nextEnabled,
      maintenanceNote.value.trim() || null,
    )
    integrations.value = integrations.value.map((item) => (item.id === updated.id ? updated : item))
    maintenanceTarget.value = null
    toasts.success(
      nextEnabled
        ? `Enabled maintenance mode on ${updated.name}.`
        : `Cleared maintenance mode on ${updated.name}.`,
    )
  } catch (err) {
    maintenanceError.value =
      err instanceof ApiError
        ? err
        : { code: 'maintenance_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    maintenanceBusy.value = false
  }
}

async function openHistoryDrawer(row: IntegrationView) {
  historyTarget.value = row
  await loadHistory(row)
}

async function loadHistory(row: IntegrationView) {
  historyLoading.value = true
  historyError.value = null
  try {
    const res = await adminApi.getIntegrationHistory(row.id, 50)
    historySamples.value = res.items
  } catch (err) {
    historyError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    historyLoading.value = false
  }
}
</script>

<template>
  <section data-testid="admin-health-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Integration Health Board</h1>
        <p>
          Live damped health status, probe latency, reason codes, consecutive failure counters,
          on-demand checks, and pre-flight maintenance gates.
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 8px">
        <StatusBadge
          :status="liveEnabled ? 'healthy' : 'neutral'"
          :label="liveEnabled ? 'Live polling (4s)' : 'Polling paused'"
          data-testid="health-live-indicator"
        />
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="health-toggle-live-btn"
          @click="toggleLiveUpdates"
        >
          {{ liveEnabled ? 'Pause Live' : 'Resume Live' }}
        </button>
        <button
          type="button"
          class="cr-btn"
          :disabled="poller.loading.value"
          data-testid="health-refresh-btn"
          @click="poller.refresh()"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>
    </header>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      dismissible
      style="margin-bottom: 14px"
      @dismiss="actionError = null"
    />

    <DataTable
      :columns="columns"
      :items="integrations"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      :loading="poller.loading.value"
      :error="poller.error.value"
      search-placeholder="Search integration name, connection type, or reason…"
      caption="Integration health board"
      empty-title="No integrations visible"
      empty-description="Save a connection or adjust your health filters to view integration probes."
      @update:search="(q) => { search = q; offset = 0; poller.refresh() }"
      @update:sort="(s) => { sort = s; offset = 0; poller.refresh() }"
      @update:limit="(l) => { limit = l; offset = 0; poller.refresh() }"
      @update:offset="(o) => { offset = o; poller.refresh() }"
      @retry="poller.refresh()"
    >
      <template #filters>
        <label :for="kindFilterId" class="cr-inline-filter-label">
          <span>Kind</span>
          <select
            :id="kindFilterId"
            v-model="kindFilter"
            class="cr-select cr-select-compact"
            data-testid="health-kind-filter"
            @change="() => { offset = 0; poller.refresh() }"
          >
            <option value="">All kinds</option>
            <option value="connection">External Connection</option>
            <option value="platform">Platform Component</option>
          </select>
        </label>

        <label :for="statusFilterId" class="cr-inline-filter-label">
          <span>Status</span>
          <select
            :id="statusFilterId"
            v-model="statusFilter"
            class="cr-select cr-select-compact"
            data-testid="health-status-filter"
            @change="() => { offset = 0; poller.refresh() }"
          >
            <option value="">All statuses</option>
            <option value="healthy">Healthy</option>
            <option value="degraded">Degraded</option>
            <option value="down">Down</option>
            <option value="unknown">Unknown</option>
          </select>
        </label>

        <label :for="maintFilterId" class="cr-inline-filter-label">
          <span>Maintenance</span>
          <select
            :id="maintFilterId"
            v-model="maintenanceFilter"
            class="cr-select cr-select-compact"
            data-testid="health-maintenance-filter"
            @change="() => { offset = 0; poller.refresh() }"
          >
            <option value="">Any</option>
            <option value="true">In maintenance</option>
            <option value="false">Operational</option>
          </select>
        </label>
      </template>

      <template #cell-name="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <strong :data-testid="`health-name-${row.id}`">{{ row.name }}</strong>
          <span style="font-size: 11.5px; color: var(--cr-ink-muted)">
            {{ row.connection_type ?? row.kind }}
            <template v-if="row.scope"> · {{ row.scope }}</template>
          </span>
        </div>
      </template>

      <template #cell-kind="{ row }">
        <span class="cr-format-tag">{{ row.kind }}</span>
      </template>

      <template #cell-status="{ row }">
        <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 4px">
          <div style="display: flex; align-items: center; gap: 6px" :data-testid="`health-status-${row.id}`">
            <StatusBadge :status="row.status" />
            <StatusBadge
              v-if="row.maintenance.enabled"
              status="warning"
              label="Maintenance"
              :dot="false"
              :data-testid="`health-maintenance-badge-${row.id}`"
            />
          </div>
          <span
            v-if="row.maintenance.enabled && row.maintenance.reason"
            style="font-size: 11.5px; color: var(--cr-warning-ink)"
            :data-testid="`health-maintenance-note-${row.id}`"
          >
            Note: {{ row.maintenance.reason }}
          </span>
        </div>
      </template>

      <template #cell-reason="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <code class="cr-format-tag" :data-testid="`health-reason-${row.id}`">{{ row.reason }}</code>
          <span
            v-if="row.observed_reason !== row.reason"
            style="font-size: 11.5px; color: var(--cr-ink-muted)"
          >
            latest: {{ row.observed_reason }} ({{ row.observed_status }})
          </span>
        </div>
      </template>

      <template #cell-latency_ms="{ row }">
        <span :data-testid="`health-latency-${row.id}`">{{ row.latency_ms }} ms</span>
      </template>

      <template #cell-consecutive_failures="{ row }">
        <span :data-testid="`health-failures-${row.id}`">{{ row.consecutive_failures }}</span>
      </template>

      <template #cell-last_checked_at="{ row }">
        <span style="font-size: 12.5px" :data-testid="`health-last-check-${row.id}`">
          {{ formatTimestamp(row.last_checked_at) }}
        </span>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end">
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`health-history-btn-${row.id}`"
            @click="openHistoryDrawer(row)"
          >
            History
          </button>
          <button
            v-if="row.can_manage"
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="checkingIds.has(row.id)"
            :data-testid="`health-check-now-btn-${row.id}`"
            @click="onCheckNow(row)"
          >
            {{ checkingIds.has(row.id) ? 'Checking…' : 'Check Now' }}
          </button>
          <button
            v-if="row.can_manage"
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`health-maintenance-btn-${row.id}`"
            @click="openMaintenanceModal(row)"
          >
            {{ row.maintenance.enabled ? 'Clear Maintenance' : 'Maintenance' }}
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Maintenance Mode Modal -->
    <ModalDialog
      :open="Boolean(maintenanceTarget)"
      :title="
        maintenanceTarget
          ? maintenanceTarget.maintenance.enabled
            ? `Clear Maintenance: ${maintenanceTarget.name}`
            : `Maintenance Mode: ${maintenanceTarget.name}`
          : 'Maintenance Mode'
      "
      test-id="maintenance-mode-dialog"
      @close="maintenanceTarget = null"
    >
      <ErrorBanner
        v-if="maintenanceError"
        :error="maintenanceError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="maintenanceError = null"
      />
      <div v-if="maintenanceTarget">
        <p style="margin: 0 0 12px; font-size: 13.5px; color: var(--cr-ink-secondary)">
          <template v-if="maintenanceTarget.maintenance.enabled">
            This integration is currently in maintenance mode. Clearing maintenance mode resumes
            normal launch availability.
          </template>
          <template v-else>
            Enter an optional maintenance note explaining why new scenario launches onto this
            integration are temporarily paused.
          </template>
        </p>

        <div v-if="!maintenanceTarget.maintenance.enabled" class="cr-field">
          <label class="cr-field-label" :for="maintNoteId">Maintenance note</label>
          <input
            :id="maintNoteId"
            v-model="maintenanceNote"
            type="text"
            class="cr-input"
            placeholder="e.g. Scheduled vCenter certificate renewal window"
            data-testid="maintenance-note-input"
          />
        </div>
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="maintenanceBusy"
          @click="maintenanceTarget = null"
        >
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn"
          :class="maintenanceTarget?.maintenance.enabled ? 'cr-btn-primary' : 'cr-btn-danger'"
          :disabled="maintenanceBusy"
          data-testid="maintenance-submit-btn"
          @click="submitMaintenanceToggle"
        >
          {{
            maintenanceBusy
              ? 'Updating…'
              : maintenanceTarget?.maintenance.enabled
                ? 'Clear Maintenance Mode'
                : 'Enable Maintenance Mode'
          }}
        </button>
      </template>
    </ModalDialog>

    <!-- Probe History SlideDrawer -->
    <SlideDrawer
      :open="Boolean(historyTarget)"
      :title="historyTarget ? `Probe History: ${historyTarget.name}` : 'Probe History'"
      :subtitle="historyTarget ? `${historyTarget.id} · damped status: ${historyTarget.status}` : ''"
      test-id="health-history-drawer"
      @close="historyTarget = null"
    >
      <ErrorBanner v-if="historyError" :error="historyError" style="margin-bottom: 12px" />
      <div v-if="historyLoading" style="font-size: 13px; color: var(--cr-ink-muted)">
        Loading recent probe samples…
      </div>
      <div
        v-else-if="historySamples.length === 0"
        class="cr-card"
        style="font-size: 13px; color: var(--cr-ink-muted)"
      >
        No probe samples recorded yet. Click "Check Now" to record an immediate sample.
      </div>
      <div v-else style="display: flex; flex-direction: column; gap: 8px">
        <div
          v-for="sample in historySamples"
          :key="sample.seq"
          class="cr-card"
          style="padding: 10px 14px"
          :data-testid="`health-sample-${sample.seq}`"
        >
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px">
            <div style="display: flex; align-items: center; gap: 6px">
              <span class="cr-format-tag">#{{ sample.seq }}</span>
              <StatusBadge :status="sample.status" />
              <code>{{ sample.reason }}</code>
            </div>
            <span style="font-size: 12px; color: var(--cr-ink-secondary)">
              {{ sample.latency_ms }} ms
            </span>
          </div>
          <div style="margin-top: 6px; font-size: 12px; color: var(--cr-ink-muted)">
            Observed {{ sample.observed_status }} at {{ formatTimestamp(sample.observed_at) }}
          </div>
        </div>
      </div>
    </SlideDrawer>
  </section>
</template>

<style scoped>
.cr-inline-filter-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}

.cr-select-compact {
  width: auto;
  padding: 5px 8px;
  font-size: 12.5px;
}
:deep(.cr-table-footer label) {
  color: var(--cr-ink-secondary);
}

:deep(.cr-table-footer select) {
  background: var(--cr-surface);
  color: var(--cr-ink);
  border: 1px solid var(--cr-border-strong);
}
</style>
