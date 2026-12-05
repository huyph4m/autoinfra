<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import {
  ApiError,
  DataTable,
   type DataTableColumn,
  ErrorBanner,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { scenariosApi } from '../api'
import ScenariosSubnav from '../components/ScenariosSubnav.vue'
import type {
  ExportView,
  ScenarioAudience,
  ScenarioRight,
  ScenarioSummary,
} from '../types'
import {
  MAX_PACKAGE_BYTES,
  canCreateOrImportScenario,
  canManageScenarioLifecycle,
  downloadTextFile,
  formatTimestamp,
  parseTagsInput,
} from '../utils'

const auth = useAuth()
const router = useRouter()
const { confirm } = useConfirm()
const toasts = useToasts()

const uid = useId()
const statusFilterId = `cr-scn-status-${uid}`
const tagFilterId = `cr-scn-tag-${uid}`
const ownerFilterId = `cr-scn-owner-${uid}`

const createTitleId = `cr-scn-new-title-${uid}`
const createSummaryId = `cr-scn-new-summary-${uid}`
const createTagsId = `cr-scn-new-tags-${uid}`
const createAudienceId = `cr-scn-new-aud-${uid}`
const createRightId = `cr-scn-new-right-${uid}`

const importTitleId = `cr-scn-imp-title-${uid}`
const importFileId = `cr-scn-imp-file-${uid}`
const importYamlId = `cr-scn-imp-yaml-${uid}`
const exportYamlId = `cr-scn-exp-yaml-${uid}`

const items = ref<ScenarioSummary[]>([])
const total = ref(0)
const limit = ref(25)
const offset = ref(0)
const sort = ref('-updated_at')
const search = ref('')
const statusFilter = ref<string>('')
const tagFilter = ref('')
const ownerScope = ref<'all' | 'mine'>('all')

const loading = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Create Blank Scenario Modal
const createOpen = ref(false)
const createTitle = ref('')
const createSummary = ref('')
const createTagsRaw = ref('')
const createAudience = ref<ScenarioAudience>('tenant')
const createRight = ref<ScenarioRight>('use')
const createBusy = ref(false)
const createError = ref<ApiError | { code: string; message: string } | null>(null)

// Import Package Modal
const importOpen = ref(false)
const importTitle = ref('')
const importPackageText = ref('')
const importBusy = ref(false)
const importError = ref<ApiError | { code: string; message: string } | null>(null)

// Export Package Modal
const exportOpen = ref(false)
const exportedPackage = ref<ExportView | null>(null)

const canCreate = computed(() => canCreateOrImportScenario(auth))

const columns: DataTableColumn<ScenarioSummary>[] = [
  { key: 'title', label: 'Scenario', sortable: true },
  { key: 'status', label: 'Status', sortable: true, width: '130px' },
  { key: 'version', label: 'Version', sortable: true, width: '95px' },
  { key: 'owner', label: 'Owner & Access', sortable: true, width: '180px' },
  { key: 'updated_at', label: 'Updated', sortable: true, width: '175px' },
]

async function fetchScenarios() {
  loading.value = true
  pageError.value = null
  try {
    const res = await scenariosApi.listScenarios({
      q: search.value.trim() || undefined,
      status: statusFilter.value || undefined,
      tag: tagFilter.value.trim() || undefined,
      owner: ownerScope.value === 'mine' ? (auth.state.user?.id ?? undefined) : undefined,
      sort: sort.value || undefined,
      limit: limit.value,
      offset: offset.value,
    })
    items.value = res.items
    total.value = res.total
  } catch (err) {
    if (err instanceof ApiError) pageError.value = err
    else if (err instanceof Error) pageError.value = { code: 'scenarios_load_failed', message: err.message }
  } finally {
    loading.value = false
  }
}

function onFilterChange() {
  offset.value = 0
  void fetchScenarios()
}

function selectTagFilter(tag: string) {
  tagFilter.value = tag
  offset.value = 0
  void fetchScenarios()
}

function clearFilters() {
  search.value = ''
  statusFilter.value = ''
  tagFilter.value = ''
  ownerScope.value = 'all'
  offset.value = 0
  void fetchScenarios()
}

function openCreateModal() {
  createTitle.value = ''
  createSummary.value = ''
  createTagsRaw.value = ''
  createAudience.value = 'tenant'
  createRight.value = 'use'
  createError.value = null
  createOpen.value = true
}

async function onSubmitCreate() {
  const title = createTitle.value.trim()
  if (!title) {
    createError.value = { code: 'title_required', message: 'Enter a scenario title.' }
    return
  }
  createBusy.value = true
  createError.value = null
  try {
    const created = await scenariosApi.createBlankScenario({
      title,
      summary: createSummary.value.trim(),
      tags: parseTagsInput(createTagsRaw.value),
      sharing: {
        audience: createAudience.value,
        right: createAudience.value === 'private' ? 'view' : createRight.value,
        users: [],
      },
    })
    createOpen.value = false
    toasts.success(`Created blank scenario "${created.title}".`)
    await router.push(`/scenarios/${created.id}`)
  } catch (err) {
    if (err instanceof ApiError) createError.value = err
    else if (err instanceof Error) createError.value = { code: 'create_failed', message: err.message }
  } finally {
    createBusy.value = false
  }
}

function openImportModal() {
  importTitle.value = ''
  importPackageText.value = ''
  importError.value = null
  importOpen.value = true
}

async function onImportFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  importError.value = null
  if (file.size > MAX_PACKAGE_BYTES) {
    importError.value = {
      code: 'package_too_large',
      message: `Package exceeds the 1 MiB maximum (${(file.size / 1024).toFixed(1)} KiB).`,
    }
    input.value = ''
    return
  }
  const text = await file.text()
  if (new TextEncoder().encode(text).byteLength > MAX_PACKAGE_BYTES) {
    importError.value = {
      code: 'package_too_large',
      message: 'Scenario package exceeds the 1 MiB size limit.',
    }
    return
  }
  importPackageText.value = text
}

async function onSubmitImport() {
  const pkg = importPackageText.value
  if (!pkg.trim()) {
    importError.value = { code: 'package_empty', message: 'Provide or upload a YAML scenario package.' }
    return
  }
  if (new TextEncoder().encode(pkg).byteLength > MAX_PACKAGE_BYTES) {
    importError.value = {
      code: 'package_too_large',
      message: 'Scenario package exceeds the 1 MiB size limit.',
    }
    return
  }
  importBusy.value = true
  importError.value = null
  try {
    const imported = await scenariosApi.importScenarioPackage({
      package: pkg,
      title: importTitle.value.trim() || null,
    })
    importOpen.value = false
    toasts.success(`Imported scenario "${imported.title}".`)
    await router.push(`/scenarios/${imported.id}`)
  } catch (err) {
    if (err instanceof ApiError) importError.value = err
    else if (err instanceof Error) importError.value = { code: 'import_failed', message: err.message }
  } finally {
    importBusy.value = false
  }
}

async function onDuplicate(row: ScenarioSummary) {
  actionError.value = null
  try {
    const copy = await scenariosApi.duplicateScenario(row.id, `${row.title} (Copy)`)
    toasts.success(`Duplicated "${row.title}" as "${copy.title}".`)
    await fetchScenarios()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not duplicate scenario.')
  }
}

async function onExport(row: ScenarioSummary) {
  actionError.value = null
  try {
    const exported = await scenariosApi.exportScenarioPackage(row.id)
    exportedPackage.value = exported
    exportOpen.value = true
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not export scenario package.')
  }
}

async function copyExportedPackage() {
  if (!exportedPackage.value) return
  try {
    await navigator.clipboard.writeText(exportedPackage.value.package)
    toasts.success('Copied scenario YAML package to clipboard.')
  } catch {
    toasts.info('Clipboard unavailable; use Download YAML instead.')
  }
}

function downloadExportedPackage() {
  if (!exportedPackage.value) return
  downloadTextFile(exportedPackage.value.filename, exportedPackage.value.package)
  toasts.success(`Downloaded ${exportedPackage.value.filename}.`)
}

async function onArchive(row: ScenarioSummary) {
  const decision = await confirm({
    title: `Archive scenario "${row.title}"?`,
    message:
      'Archived scenarios are hidden from default lists while keeping immutable revisions and audit history intact.',
    confirmLabel: 'Archive scenario',
    tone: 'danger',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    await scenariosApi.archiveScenario(row.id)
    toasts.success(`Archived "${row.title}".`)
    await fetchScenarios()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not archive scenario.')
  }
}

async function onRestore(row: ScenarioSummary) {
  const decision = await confirm({
    title: `Restore scenario "${row.title}"?`,
    message: 'Restoring returns the scenario to active workspace lists under its prior lifecycle status.',
    confirmLabel: 'Restore scenario',
    tone: 'primary',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    await scenariosApi.restoreScenario(row.id)
    toasts.success(`Restored "${row.title}".`)
    await fetchScenarios()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not restore scenario.')
  }
}

async function onDelete(row: ScenarioSummary) {
  const decision = await confirm({
    title: `Permanently delete scenario "${row.title}"?`,
    message:
      'Deleting permanently removes this scenario if no unarchived instances exist. Type or confirm carefully.',
    confirmLabel: 'Delete scenario',
    tone: 'danger',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    await scenariosApi.deleteScenario(row.id)
    toasts.success(`Deleted "${row.title}".`)
    await fetchScenarios()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not delete scenario.')
  }
}

onMounted(() => {
  void fetchScenarios()
})
</script>

<template>
  <div data-testid="scenarios-list-view">
    <ScenariosSubnav />

    <div class="cr-page-header">
      <div>
        <h1>Scenarios</h1>
        <p>
          Versioned cyber range topologies, approval lifecycles, and portable YAML scenario packages.
        </p>
      </div>
      <div style="display: flex; flex-wrap: wrap; gap: 8px">
        <RouterLink
          to="/scenarios/templates"
          class="cr-btn"
          data-testid="scenarios-open-templates-btn"
        >
          <ShellIcon name="definitions" :size="16" />
          <span>Create from Template</span>
        </RouterLink>
        <button
          v-if="canCreate"
          type="button"
          class="cr-btn"
          data-testid="scenarios-import-btn"
          @click="openImportModal"
        >
          <ShellIcon name="plus" :size="16" />
          <span>Import Package</span>
        </button>
        <button
          v-if="canCreate"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="scenarios-create-blank-btn"
          @click="openCreateModal"
        >
          <ShellIcon name="plus" :size="16" />
          <span>New Blank Scenario</span>
        </button>
      </div>
    </div>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      style="margin-bottom: 16px"
      dismissible
      @dismiss="actionError = null"
    />

    <DataTable
      :columns="columns"
      :items="items"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      search-placeholder="Search scenarios by title, summary, or tag…"
      :loading="loading"
      :error="pageError"
      empty-title="No scenarios match the current filters"
      empty-description="Create a blank scenario, instantiate a starter template from the gallery, or clear filters."
      caption="Scenarios catalogue table"
      @update:search="(v) => (search = v)"
      @update:sort="(v) => (sort = v)"
      @update:limit="(v) => (limit = v)"
      @update:offset="(v) => (offset = v)"
      @query-change="fetchScenarios"
      @retry="fetchScenarios"
    >
      <template #filters>
        <div class="cr-inline-filter">
          <label :for="statusFilterId" class="cr-sr-only">Filter by status</label>
          <select
            :id="statusFilterId"
            v-model="statusFilter"
            class="cr-select cr-select-compact"
            aria-label="Filter by status"
            data-testid="scenarios-status-filter"
            @change="onFilterChange"
          >
            <option value="">Active statuses</option>
            <option value="draft">Draft</option>
            <option value="in_review">In Review</option>
            <option value="approved">Approved</option>
            <option value="archived">Archived only</option>
            <option value="all">All (incl. archived)</option>
          </select>
        </div>

        <div class="cr-inline-filter">
          <label :for="ownerFilterId" class="cr-sr-only">Filter by owner</label>
          <select
            :id="ownerFilterId"
            v-model="ownerScope"
            class="cr-select cr-select-compact"
            aria-label="Filter by owner"
            data-testid="scenarios-owner-filter"
            @change="onFilterChange"
          >
            <option value="all">All visible owners</option>
            <option value="mine">Owned by me</option>
          </select>
        </div>

        <div class="cr-inline-filter">
          <label :for="tagFilterId" class="cr-sr-only">Filter by tag</label>
          <input
            :id="tagFilterId"
            v-model="tagFilter"
            type="search"
            class="cr-input cr-input-compact"
            placeholder="Filter by exact tag…"
            aria-label="Filter by tag"
            data-testid="scenarios-tag-filter"
            @input="onFilterChange"
          />
        </div>

        <button
          v-if="search || statusFilter || tagFilter || ownerScope !== 'all'"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-ghost"
          data-testid="scenarios-clear-filters"
          @click="clearFilters"
        >
          Clear filters
        </button>
      </template>

      <template #cell-title="{ row }">
        <div style="display: flex; flex-direction: column; gap: 4px">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <RouterLink
              :to="`/scenarios/${row.id}`"
              class="cr-scenario-link"
              :data-testid="`scenario-link-${row.id}`"
            >
              {{ row.title }}
            </RouterLink>
            <span
              v-if="row.origin"
              class="cr-meta-pill"
              :data-testid="`scenario-origin-${row.id}`"
            >
              {{ row.origin.kind }}{{ row.origin.id ? `: ${row.origin.id}` : '' }}
            </span>
          </div>
          <p v-if="row.summary" class="cr-row-summary">{{ row.summary }}</p>
          <div v-if="row.tags.length > 0" style="display: flex; flex-wrap: wrap; gap: 5px">
            <button
              v-for="tag in row.tags"
              :key="tag"
              type="button"
              class="cr-tag-chip"
              :aria-label="`Filter by tag ${tag}`"
              :data-testid="`scenario-tag-${row.id}-${tag}`"
              @click="selectTagFilter(tag)"
            >
              #{{ tag }}
            </button>
          </div>
        </div>
      </template>

      <template #cell-status="{ row }">
        <StatusBadge :status="row.status" />
      </template>

      <template #cell-version="{ row }">
        <span style="font-family: var(--cr-mono); font-size: 12.5px">v{{ row.version }}</span>
      </template>

      <template #cell-owner="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <span style="font-family: var(--cr-mono); font-size: 12px">{{ row.owner }}</span>
          <span style="font-size: 11.5px; color: var(--cr-ink-muted)">
            Right: {{ row.right }} · {{ row.sharing.audience }}
          </span>
        </div>
      </template>

      <template #cell-updated_at="{ row }">
        <span style="font-size: 12.5px; color: var(--cr-ink-secondary)">
          {{ formatTimestamp(row.updated_at) }}
        </span>
      </template>

      <template #row-actions="{ row }">
        <div style="display: inline-flex; align-items: center; gap: 4px; flex-wrap: wrap; justify-content: flex-end">
          <RouterLink
            :to="`/designer/${row.id}`"
            class="cr-btn cr-btn-sm"
            :aria-label="`Open ${row.title} in Designer`"
            :data-testid="`scenario-open-designer-${row.id}`"
          >
            Designer
          </RouterLink>
          <button
            v-if="canCreate"
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="`Duplicate ${row.title}`"
            :data-testid="`scenario-duplicate-${row.id}`"
            @click="onDuplicate(row)"
          >
            Duplicate
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="`Export ${row.title}`"
            :data-testid="`scenario-export-${row.id}`"
            @click="onExport(row)"
          >
            Export
          </button>
          <button
            v-if="canManageScenarioLifecycle(auth, row) && row.status !== 'archived'"
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="`Archive ${row.title}`"
            :data-testid="`scenario-archive-${row.id}`"
            @click="onArchive(row)"
          >
            Archive
          </button>
          <button
            v-if="canManageScenarioLifecycle(auth, row) && row.status === 'archived'"
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="`Restore ${row.title}`"
            :data-testid="`scenario-restore-${row.id}`"
            @click="onRestore(row)"
          >
            Restore
          </button>
          <button
            v-if="canManageScenarioLifecycle(auth, row)"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            :aria-label="`Delete ${row.title}`"
            :data-testid="`scenario-delete-${row.id}`"
            @click="onDelete(row)"
          >
            Delete
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Create Blank Scenario Modal -->
    <ModalDialog
      :open="createOpen"
      title="Create Blank Scenario"
      test-id="create-scenario-dialog"
      @close="createOpen = false"
    >
      <ErrorBanner
        v-if="createError"
        :error="createError"
        style="margin-bottom: 12px"
        dismissible
        @dismiss="createError = null"
      />
      <form id="cr-create-scenario-form" novalidate @submit.prevent="onSubmitCreate">
        <div class="cr-field">
          <label class="cr-field-label" :for="createTitleId">
            Title <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="createTitleId"
            v-model="createTitle"
            type="text"
            class="cr-input"
            maxlength="200"
            placeholder="e.g. Segmented SOC Detection Lab"
            required
            data-testid="create-scenario-title"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="createSummaryId">Summary</label>
          <textarea
            :id="createSummaryId"
            v-model="createSummary"
            class="cr-textarea"
            rows="3"
            maxlength="2000"
            placeholder="Purpose, network segments, and training objectives…"
            data-testid="create-scenario-summary"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="createTagsId">Tags (comma-separated)</label>
          <input
            :id="createTagsId"
            v-model="createTagsRaw"
            type="text"
            class="cr-input"
            placeholder="e.g. waf, blue-team, training"
            data-testid="create-scenario-tags"
          />
        </div>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="createAudienceId">Visibility audience</label>
            <select
              :id="createAudienceId"
              v-model="createAudience"
              class="cr-select"
              data-testid="create-scenario-audience"
            >
              <option value="private">Private (owner &amp; admins)</option>
              <option value="tenant">Tenant members</option>
              <option value="platform">Platform-wide</option>
            </select>
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="createRightId">Shared right</label>
            <select
              :id="createRightId"
              v-model="createRight"
              class="cr-select"
              :disabled="createAudience === 'private'"
              data-testid="create-scenario-right"
            >
              <option value="view">View</option>
              <option value="use">Use (launch / copy)</option>
              <option value="edit">Edit</option>
            </select>
          </div>
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" :disabled="createBusy" @click="createOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-create-scenario-form"
          class="cr-btn cr-btn-primary"
          :disabled="createBusy"
          data-testid="create-scenario-submit"
        >
          {{ createBusy ? 'Creating…' : 'Create Scenario' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Import Scenario Package Modal -->
    <ModalDialog
      :open="importOpen"
      title="Import Scenario Package"
      wide
      test-id="import-scenario-dialog"
      @close="importOpen = false"
    >
      <ErrorBanner
        v-if="importError"
        :error="importError"
        style="margin-bottom: 12px"
        dismissible
        @dismiss="importError = null"
      />
      <form id="cr-import-scenario-form" novalidate @submit.prevent="onSubmitImport">
        <div class="cr-field">
          <label class="cr-field-label" :for="importTitleId">Title override (optional)</label>
          <input
            :id="importTitleId"
            v-model="importTitle"
            type="text"
            class="cr-input"
            maxlength="200"
            placeholder="Leave empty to keep package metadata title"
            data-testid="import-scenario-title"
          />
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="importFileId">Load from YAML file (max 1 MiB)</label>
          <input
            :id="importFileId"
            type="file"
            accept=".yaml,.yml,text/yaml,application/x-yaml"
            class="cr-input"
            data-testid="import-scenario-file"
            @change="onImportFileChange"
          />
        </div>
        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="importYamlId">
            Scenario package YAML <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <textarea
            :id="importYamlId"
            v-model="importPackageText"
            class="cr-textarea"
            style="font-family: var(--cr-mono); font-size: 12px"
            rows="9"
            placeholder="Paste exported scenario YAML package here…"
            required
            data-testid="import-scenario-yaml"
          />
        </div>
      </form>
      <template #footer>
        <button type="button" class="cr-btn" :disabled="importBusy" @click="importOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-import-scenario-form"
          class="cr-btn cr-btn-primary"
          :disabled="importBusy"
          data-testid="import-scenario-submit"
        >
          {{ importBusy ? 'Importing…' : 'Import Package' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Export Scenario Package Modal -->
    <ModalDialog
      :open="exportOpen"
      title="Export Scenario Package"
      wide
      test-id="export-scenario-dialog"
      @close="exportOpen = false"
    >
      <div v-if="exportedPackage" style="display: flex; flex-direction: column; gap: 10px">
        <div style="display: flex; flex-wrap: wrap; gap: 10px; font-size: 12.5px; color: var(--cr-ink-secondary)">
          <span>File: <code>{{ exportedPackage.filename }}</code></span>
          <span>Topology hash: <code data-testid="export-content-hash">{{ exportedPackage.content_hash }}</code></span>
        </div>
        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="exportYamlId">Package YAML</label>
          <textarea
            :id="exportYamlId"
            :value="exportedPackage.package"
            readonly
            class="cr-textarea"
            style="font-family: var(--cr-mono); font-size: 12px"
            rows="10"
            data-testid="export-scenario-yaml"
          />
        </div>
      </div>
      <template #footer>
        <button type="button" class="cr-btn" data-testid="export-copy-btn" @click="copyExportedPackage">
          Copy YAML
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="export-download-btn"
          @click="downloadExportedPackage"
        >
          Download YAML
        </button>
      </template>
    </ModalDialog>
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
.cr-select-compact,
.cr-input-compact {
  padding: 6px 9px;
  font-size: 12.5px;
  width: auto;
  min-width: 155px;
}
.cr-scenario-link {
  font-weight: 650;
  color: var(--cr-ink);
  text-decoration: none;
}
.cr-scenario-link:hover {
  color: var(--cr-primary);
  text-decoration: underline;
}
.cr-row-summary {
  margin: 0;
  font-size: 12.5px;
  color: var(--cr-ink-secondary);
}
.cr-tag-chip {
  border: 1px solid var(--cr-border-strong);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink-secondary);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 11.5px;
  font-weight: 550;
  cursor: pointer;
}
.cr-tag-chip:hover {
  border-color: var(--cr-primary);
  color: var(--cr-primary);
}
.cr-meta-pill {
  font-family: var(--cr-mono);
  font-size: 11px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
:deep(.cr-table-footer label) {
  color: var(--cr-ink-secondary);
}
</style>
