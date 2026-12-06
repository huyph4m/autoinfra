<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  useAuth,
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type { AuditRecordView } from '../types'
import { filterAuditByOutcome, formatAuditJsonl, formatTimestamp } from '../utils'

const auth = useAuth()
const toasts = useToasts()

const actorId = `cr-audit-actor-${useId()}`
const actionId = `cr-audit-action-${useId()}`
const subjectTypeId = `cr-audit-subtype-${useId()}`
const subjectIdInputId = `cr-audit-subid-${useId()}`
const outcomeId = `cr-audit-outcome-${useId()}`
const startId = `cr-audit-start-${useId()}`
const endId = `cr-audit-end-${useId()}`

const search = ref('')
const actorFilter = ref('')
const actionFilter = ref('')
const subjectTypeFilter = ref('')
const subjectIdFilter = ref('')
const outcomeFilter = ref('')
const startFilter = ref('')
const endFilter = ref('')
const sort = ref('-sequence')
const limit = ref(25)
const offset = ref(0)

const rawRecords = ref<AuditRecordView[]>([])
const serverTotal = ref(0)
const loading = ref(false)
const pageError = ref<ApiError | Error | null>(null)
const exportBusy = ref(false)
const lastExportJsonl = ref<string | null>(null)
const inspectedRecord = ref<AuditRecordView | null>(null)

const displayedRecords = computed(() => filterAuditByOutcome(rawRecords.value, outcomeFilter.value))
const effectiveTotal = computed(() =>
  outcomeFilter.value ? displayedRecords.value.length : serverTotal.value,
)

const columns: DataTableColumn<AuditRecordView>[] = [
  { key: 'sequence', label: 'Seq', sortable: true, width: '80px' },
  { key: 'at', label: 'Timestamp', sortable: true },
  { key: 'actor', label: 'Actor' },
  { key: 'action', label: 'Action' },
  { key: 'subject', label: 'Subject' },
  { key: 'outcome', label: 'Outcome' },
]

function toIsoOrUndefined(localVal: string): string | undefined {
  const trimmed = localVal.trim()
  if (!trimmed) return undefined
  const parsed = new Date(trimmed)
  if (Number.isNaN(parsed.getTime())) return undefined
  return parsed.toISOString()
}

function buildAuditParams(overrideLimit?: number, overrideOffset?: number) {
  return {
    q: search.value || undefined,
    actor: actorFilter.value.trim() || undefined,
    action: actionFilter.value.trim() || undefined,
    subject_type: subjectTypeFilter.value.trim() || undefined,
    subject_id: subjectIdFilter.value.trim() || undefined,
    start: toIsoOrUndefined(startFilter.value),
    end: toIsoOrUndefined(endFilter.value),
    sort: sort.value || undefined,
    limit: overrideLimit ?? limit.value,
    offset: overrideOffset ?? offset.value,
  }
}

async function loadAudit() {
  loading.value = true
  pageError.value = null
  try {
    const res = await adminApi.queryAudit(buildAuditParams())
    rawRecords.value = res.items
    serverTotal.value = res.total
  } catch (err) {
    pageError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    loading.value = false
  }
}

function applyFilters() {
  offset.value = 0
  void loadAudit()
}

function resetFilters() {
  search.value = ''
  actorFilter.value = ''
  actionFilter.value = ''
  subjectTypeFilter.value = ''
  subjectIdFilter.value = ''
  outcomeFilter.value = ''
  startFilter.value = ''
  endFilter.value = ''
  offset.value = 0
  lastExportJsonl.value = null
  void loadAudit()
}

async function exportJsonl() {
  exportBusy.value = true
  pageError.value = null
  try {
    const res = await adminApi.queryAudit(buildAuditParams(200, 0))
    const filtered = filterAuditByOutcome(res.items, outcomeFilter.value)
    const jsonl = formatAuditJsonl(filtered)
    lastExportJsonl.value = jsonl

    if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
      const blob = new Blob([jsonl], { type: 'application/x-ndjson' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `audit-${auth.state.activeTenant ?? 'tenant'}.jsonl`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    }
    toasts.success(`Exported ${filtered.length} hash-chained audit record(s) as JSONL.`)
  } catch (err) {
    pageError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    exportBusy.value = false
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    offset.value = 0
    lastExportJsonl.value = null
    void loadAudit()
  },
)

onMounted(() => {
  void loadAudit()
})
</script>

<template>
  <section data-testid="admin-audit-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Audit Log Viewer</h1>
        <p>
          Query and export the append-only, hash-chained audit trail for active tenant
          <strong>{{ auth.state.activeTenant ?? 'current' }}</strong> (Invariant 16).
        </p>
      </div>
      <div style="display: flex; gap: 8px">
        <button
          type="button"
          class="cr-btn"
          data-testid="audit-reset-filters-btn"
          @click="resetFilters"
        >
          Clear Filters
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="exportBusy"
          data-testid="audit-export-jsonl-btn"
          @click="exportJsonl"
        >
          <ShellIcon name="audit" :size="15" />
          <span>{{ exportBusy ? 'Exporting…' : 'Export JSONL' }}</span>
        </button>
      </div>
    </header>

    <!-- Structured Audit Filter Panel -->
    <form class="cr-card cr-audit-filters" novalidate @submit.prevent="applyFilters">
      <div class="cr-audit-filter-grid">
        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="actorId">Actor</label>
          <input
            :id="actorId"
            v-model="actorFilter"
            type="text"
            class="cr-input"
            placeholder="usr_... or system"
            data-testid="audit-filter-actor"
          />
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="actionId">Action</label>
          <input
            :id="actionId"
            v-model="actionFilter"
            type="text"
            class="cr-input"
            placeholder="e.g. rbac.role_create"
            data-testid="audit-filter-action"
          />
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="subjectTypeId">Subject type</label>
          <input
            :id="subjectTypeId"
            v-model="subjectTypeFilter"
            type="text"
            class="cr-input"
            placeholder="e.g. user, role, connection"
            data-testid="audit-filter-subject-type"
          />
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="subjectIdInputId">Subject ID</label>
          <input
            :id="subjectIdInputId"
            v-model="subjectIdFilter"
            type="text"
            class="cr-input"
            placeholder="Entity ID"
            data-testid="audit-filter-subject-id"
          />
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="outcomeId">Outcome</label>
          <select
            :id="outcomeId"
            v-model="outcomeFilter"
            class="cr-select"
            data-testid="audit-filter-outcome"
            @change="applyFilters"
          >
            <option value="">All outcomes</option>
            <option value="success">Success</option>
            <option value="denied">Denied</option>
            <option value="failure">Failure</option>
          </select>
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="startId">Start time</label>
          <input
            :id="startId"
            v-model="startFilter"
            type="datetime-local"
            class="cr-input"
            data-testid="audit-filter-start"
          />
        </div>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="endId">End time</label>
          <input
            :id="endId"
            v-model="endFilter"
            type="datetime-local"
            class="cr-input"
            data-testid="audit-filter-end"
          />
        </div>

        <div style="display: flex; align-items: flex-end">
          <button
            type="submit"
            class="cr-btn cr-btn-primary"
            style="width: 100%"
            data-testid="audit-apply-filters-btn"
          >
            <ShellIcon name="filter" :size="15" />
            <span>Apply Filters</span>
          </button>
        </div>
      </div>
    </form>

    <ErrorBanner v-if="pageError" :error="pageError" style="margin-bottom: 14px" />

    <DataTable
      :columns="columns"
      :items="displayedRecords"
      :total="effectiveTotal"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      :loading="loading"
      row-key="sequence"
      clickable-rows
      search-placeholder="Search action, actor, or subject…"
      caption="Tenant audit log records"
      empty-title="No matching audit events"
      empty-description="Adjust your actor, action, subject, outcome, or time range filters."
      @update:search="(q) => { search = q; offset = 0; loadAudit() }"
      @update:sort="(s) => { sort = s; offset = 0; loadAudit() }"
      @update:limit="(l) => { limit = l; offset = 0; loadAudit() }"
      @update:offset="(o) => { offset = o; loadAudit() }"
      @row-click="(r) => (inspectedRecord = r)"
      @retry="loadAudit"
    >
      <template #cell-sequence="{ row }">
        <code class="cr-format-tag" :data-testid="`audit-seq-${row.sequence}`">
          #{{ row.sequence }}
        </code>
      </template>

      <template #cell-at="{ row }">
        <span style="font-size: 12.5px">{{ formatTimestamp(row.event.timestamp) }}</span>
      </template>

      <template #cell-actor="{ row }">
        <code style="font-size: 12.5px">{{ row.event.actor }}</code>
      </template>

      <template #cell-action="{ row }">
        <strong :data-testid="`audit-action-${row.sequence}`">{{ row.event.action }}</strong>
      </template>

      <template #cell-subject="{ row }">
        <span style="font-size: 12.5px">
          {{ row.event.subject_type }}: <code>{{ row.event.subject_id }}</code>
        </span>
      </template>

      <template #cell-outcome="{ row }">
        <StatusBadge
          :status="
            row.event.outcome === 'success'
              ? 'approved'
              : row.event.outcome === 'denied'
                ? 'danger'
                : 'warning'
          "
          :label="row.event.outcome"
        />
      </template>

      <template #row-actions="{ row }">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :data-testid="`audit-inspect-btn-${row.sequence}`"
          @click="inspectedRecord = row"
        >
          Inspect
        </button>
      </template>
    </DataTable>

    <!-- Audit Record Hash-Chain Drawer -->
    <SlideDrawer
      :open="Boolean(inspectedRecord)"
      :title="inspectedRecord ? `Audit Record #${inspectedRecord.sequence}` : 'Audit Record'"
      :subtitle="inspectedRecord ? `${inspectedRecord.event.action} · ${inspectedRecord.event.outcome}` : ''"
      test-id="audit-detail-drawer"
      @close="inspectedRecord = null"
    >
      <div v-if="inspectedRecord" style="display: flex; flex-direction: column; gap: 12px; font-size: 13px">
        <div class="cr-card" style="padding: 12px 14px; display: grid; gap: 5px">
          <div><strong>Event ID:</strong> <code>{{ inspectedRecord.event.id }}</code></div>
          <div><strong>Timestamp:</strong> {{ formatTimestamp(inspectedRecord.event.timestamp) }}</div>
          <div><strong>Actor:</strong> <code>{{ inspectedRecord.event.actor }}</code></div>
          <div><strong>Tenant:</strong> <code>{{ inspectedRecord.event.tenant ?? 'platform' }}</code></div>
          <div>
            <strong>Subject:</strong> {{ inspectedRecord.event.subject_type }} /
            <code>{{ inspectedRecord.event.subject_id }}</code>
          </div>
          <div><strong>Correlation ID:</strong> <code>{{ inspectedRecord.event.correlation_id }}</code></div>
          <div>
            <strong>Record Hash:</strong>
            <code style="word-break: break-all">{{ inspectedRecord.record_hash }}</code>
          </div>
          <div>
            <strong>Previous Hash:</strong>
            <code style="word-break: break-all">{{ inspectedRecord.previous_hash }}</code>
          </div>
        </div>

        <div>
          <div class="cr-field-label">Sanitised Event Details</div>
          <pre class="cr-audit-json">{{ JSON.stringify(inspectedRecord.event.details, null, 2) }}</pre>
        </div>
      </div>
    </SlideDrawer>
  </section>
</template>

<style scoped>
.cr-audit-filters {
  margin-bottom: 16px;
  padding: 14px 16px;
}

.cr-audit-filter-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(195px, 1fr));
  gap: 12px;
}

.cr-audit-json {
  margin: 6px 0 0;
  padding: 10px 12px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-family: var(--cr-mono);
  font-size: 12px;
  overflow-x: auto;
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
