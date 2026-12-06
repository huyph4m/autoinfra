<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import YAML from 'yaml'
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
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type {
  DefinitionRecordView,
  PlatformTemplateEntry,
  ScreeningDiagnostic,
} from '../types'
import {
  canDeprecatePlatformTemplate,
  evaluateDefinitionApproval,
  evaluateDefinitionDeprecation,
  extractScreeningDiagnostic,
  formatBytes,
  formatTimestamp,
} from '../utils'

const MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 + 64 * 1024

const DEFAULT_SAMPLE_MANIFEST = `id: custom-sandbox-vm
version: 1.0.0
display_name: Custom Sandbox VM
category: compute
kind: vm
description: Hardened tenant Linux VM definition for range exercises.
ports:
  - id: eth0
    type: data
    description: Lab data NIC
  - id: mgmt
    type: management
    description: Management interface
parameter_schema:
  type: object
  properties:
    hostname:
      type: string
      format: hostname
      default: sandbox-01.range.internal
  additionalProperties: false
default_resources:
  vcpu: 2
  memory_mb: 2048
  storage_gb: 20
health_checks:
  - name: running
    kind: adapter
    interval_seconds: 30
    timeout_seconds: 5
engine:
  name: simulated
  entry_point: iac/main.sim.yaml
  inputs:
    - hostname
  outputs:
    - console_reference
    - management_address
`

const DEFAULT_SAMPLE_IAC = `engine: simulated
node_kind: vm
creates:
  - resource: custom-sandbox-vm
    ports:
      - mgmt
      - eth0
outputs:
  - console_reference
  - management_address
`

const DEFAULT_SAMPLE_README = `# Custom Sandbox VM

Tenant-defined simulated VM package for Cyber Range scenarios.
`

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const statusFilterId = `cr-def-status-${useId()}`
const tplIncludeDepId = `cr-tpl-incdep-${useId()}`
const uploadModeId = `cr-def-upmode-${useId()}`
const uploadVisId = `cr-def-upvis-${useId()}`
const uploadZipId = `cr-def-upzip-${useId()}`
const uploadManifestId = `cr-def-upmanifest-${useId()}`
const uploadIacPathId = `cr-def-upiacpath-${useId()}`
const uploadIacBodyId = `cr-def-upiacbody-${useId()}`
const uploadReadmeId = `cr-def-upreadme-${useId()}`

type ActiveTab = 'definitions' | 'templates'
const activeTab = ref<ActiveTab>('definitions')

const canManage = computed(() => auth.hasPermission('definition.manage'))
const canApprove = computed(() => auth.hasPermission('definition.approve'))
const canViewCatalog = computed(() => auth.hasPermission('catalog.view') || canManage.value)
const currentUserId = computed(() => auth.state.user?.id ?? null)

// Definitions list state
const definitions = ref<DefinitionRecordView[]>([])
const definitionsTotal = ref(0)
const defSearch = ref('')
const defStatusFilter = ref('')
const defSort = ref('')
const defLimit = ref(25)
const defOffset = ref(0)
const defLoading = ref(false)
const defError = ref<ApiError | Error | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Platform templates list state
const templates = ref<PlatformTemplateEntry[]>([])
const templatesTotal = ref(0)
const tplSearch = ref('')
const includeDeprecatedTemplates = ref(true)
const tplLoading = ref(false)
const tplError = ref<ApiError | Error | null>(null)

// Upload / Register package modal + Screening viewer
const uploadOpen = ref(false)
const uploadMode = ref<'manifest' | 'archive'>('manifest')
const uploadVisibility = ref<'private' | 'shared' | 'tenant'>('tenant')
const archiveFile = ref<File | null>(null)
const manifestText = ref(DEFAULT_SAMPLE_MANIFEST)
const iacPath = ref('iac/main.sim.yaml')
const iacContent = ref(DEFAULT_SAMPLE_IAC)
const readmeContent = ref(DEFAULT_SAMPLE_README)
const uploadBusy = ref(false)

const screeningOutcome = ref<
  | { status: 'passed'; record: DefinitionRecordView }
  | { status: 'rejected'; diagnostic: ScreeningDiagnostic }
  | null
>(null)

// Definition detail drawer
const inspectedDef = ref<DefinitionRecordView | null>(null)
const inspectedReadme = ref<string | null>(null)
const inspectLoading = ref(false)

const defColumns: DataTableColumn<DefinitionRecordView>[] = [
  { key: 'display_name', label: 'Definition', sortable: true },
  { key: 'version', label: 'Version', sortable: true },
  { key: 'category', label: 'Category / Kind', sortable: true },
  { key: 'scope', label: 'Scope' },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'package_digest', label: 'Package Digest' },
]

const tplColumns: DataTableColumn<PlatformTemplateEntry>[] = [
  { key: 'display_name', label: 'Starter Template', sortable: true },
  { key: 'category', label: 'Category', sortable: true },
  { key: 'version', label: 'Version', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'definitions', label: 'Node Definitions' },
]

async function loadDefinitions() {
  defLoading.value = true
  defError.value = null
  try {
    const res = await adminApi.listDefinitions({
      q: defSearch.value || undefined,
      status: defStatusFilter.value || undefined,
      sort: defSort.value || undefined,
      limit: defLimit.value,
      offset: defOffset.value,
    })
    definitions.value = res.items
    definitionsTotal.value = res.total
  } catch (err) {
    defError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    defLoading.value = false
  }
}

async function loadTemplates() {
  if (!canViewCatalog.value) return
  tplLoading.value = true
  tplError.value = null
  try {
    const res = await adminApi.listPlatformTemplates({
      q: tplSearch.value || undefined,
      include_deprecated: includeDeprecatedTemplates.value,
      limit: 50,
      offset: 0,
    })
    templates.value = res.items
    templatesTotal.value = res.total
  } catch (err) {
    tplError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    tplLoading.value = false
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    defOffset.value = 0
    void loadDefinitions()
    if (canViewCatalog.value) void loadTemplates()
  },
)

onMounted(() => {
  void loadDefinitions()
  if (canViewCatalog.value) void loadTemplates()
})

function openUploadModal() {
  uploadMode.value = 'manifest'
  uploadVisibility.value = 'tenant'
  archiveFile.value = null
  manifestText.value = DEFAULT_SAMPLE_MANIFEST
  iacPath.value = 'iac/main.sim.yaml'
  iacContent.value = DEFAULT_SAMPLE_IAC
  readmeContent.value = DEFAULT_SAMPLE_README
  screeningOutcome.value = null
  uploadOpen.value = true
}

function onArchiveSelected(event: Event) {
  const input = event.target as HTMLInputElement
  const chosen = input.files?.[0] ?? null
  screeningOutcome.value = null
  if (chosen && chosen.size > MAX_ARCHIVE_BYTES) {
    archiveFile.value = null
    screeningOutcome.value = {
      status: 'rejected',
      diagnostic: {
        code: 'package_too_large',
        message: `Archive exceeds maximum allowed size (${formatBytes(MAX_ARCHIVE_BYTES)}). Nothing was uploaded.`,
        limit: MAX_ARCHIVE_BYTES,
      },
    }
    return
  }
  archiveFile.value = chosen
}

async function submitPackageUpload() {
  screeningOutcome.value = null
  uploadBusy.value = true
  try {
    if (uploadMode.value === 'archive') {
      if (!archiveFile.value) {
        screeningOutcome.value = {
          status: 'rejected',
          diagnostic: {
            code: 'archive_required',
            message: 'Select a .zip node definition package archive to upload.',
          },
        }
        return
      }
      if (archiveFile.value.size > MAX_ARCHIVE_BYTES) {
        screeningOutcome.value = {
          status: 'rejected',
          diagnostic: {
            code: 'package_too_large',
            message: `Archive exceeds maximum allowed size (${formatBytes(MAX_ARCHIVE_BYTES)}).`,
            limit: MAX_ARCHIVE_BYTES,
          },
        }
        return
      }
      const bytes = await archiveFile.value.arrayBuffer()
      const created = await adminApi.importDefinitionArchive(bytes, uploadVisibility.value)
      screeningOutcome.value = { status: 'passed', record: created }
      toasts.success(`Imported & screened ${created.definition_id}@${created.version}.`)
      await loadDefinitions()
    } else {
      let parsedManifest: Record<string, unknown>
      try {
        const doc = YAML.parse(manifestText.value)
        if (!doc || typeof doc !== 'object' || Array.isArray(doc)) {
          throw new Error('Manifest must be a YAML or JSON mapping object.')
        }
        parsedManifest = doc as Record<string, unknown>
      } catch (parseErr) {
        screeningOutcome.value = {
          status: 'rejected',
          diagnostic: {
            code: 'manifest_parse_error',
            message: parseErr instanceof Error ? parseErr.message : 'Invalid YAML/JSON manifest.',
            path: 'manifest.yaml',
          },
        }
        return
      }

      const files: Record<string, string> = {}
      if (iacPath.value.trim()) {
        files[iacPath.value.trim()] = iacContent.value
      }
      if (readmeContent.value.trim()) {
        files['README.md'] = readmeContent.value
      }

      const created = await adminApi.registerDefinition({
        manifest: parsedManifest,
        files,
        visibility: uploadVisibility.value,
      })
      screeningOutcome.value = { status: 'passed', record: created }
      toasts.success(`Registered & screened ${created.definition_id}@${created.version}.`)
      await loadDefinitions()
    }
  } catch (err) {
    const diag = extractScreeningDiagnostic(err)
    screeningOutcome.value = {
      status: 'rejected',
      diagnostic: diag ?? {
        code: 'package_rejected',
        message: err instanceof Error ? err.message : 'Package failed screening.',
      },
    }
  } finally {
    uploadBusy.value = false
  }
}

async function onSubmitForReview(row: DefinitionRecordView) {
  actionError.value = null
  try {
    const updated = await adminApi.submitDefinition(row.id)
    toasts.success(`Submitted ${updated.definition_id}@${updated.version} for two-person review.`)
    await loadDefinitions()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'submit_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onApproveDefinition(row: DefinitionRecordView) {
  actionError.value = null
  const decision = await confirm({
    title: `Approve node definition ${row.definition_id}@${row.version}?`,
    message: `Approving ${row.display_name} (${row.package_digest.slice(0, 20)}…) marks its IaC package eligible for scenario validation and execution.`,
    confirmLabel: 'Approve version',
    tone: 'primary',
  })
  if (!decision.confirmed) return

  try {
    const updated = await adminApi.approveDefinition(row.id)
    toasts.success(`Approved ${updated.definition_id}@${updated.version}.`)
    await loadDefinitions()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'approve_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onDeprecateDefinition(row: DefinitionRecordView) {
  actionError.value = null
  const decision = await confirm({
    title: `Deprecate ${row.scope === 'platform' ? 'platform ' : ''}definition ${row.definition_id}@${row.version}?`,
    message:
      'Deprecating prevents new topologies from pinning this version while preserving audit and digest records for existing topologies.',
    confirmLabel: 'Deprecate version',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Deprecation reason',
    reasonPlaceholder: 'e.g. Superseded by hardened 2.0.0 image baseline',
  })
  if (!decision.confirmed) return

  try {
    const updated = await adminApi.deprecateDefinition(row.id, decision.reason)
    toasts.success(`Deprecated ${updated.definition_id}@${updated.version}.`)
    await loadDefinitions()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'deprecate_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function onRetirePlatformTemplate(tpl: PlatformTemplateEntry) {
  actionError.value = null
  const decision = await confirm({
    title: `Retire platform starter template "${tpl.display_name}"?`,
    message: `Retiring "${tpl.id}" removes it from the active template gallery and prevents creating new scenarios from it.`,
    confirmLabel: 'Retire template',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Retirement reason',
    reasonPlaceholder: 'e.g. Replaced by segmented-network v2',
  })
  if (!decision.confirmed) return

  try {
    await adminApi.deprecatePlatformTemplate(tpl.id, decision.reason)
    toasts.success(`Retired platform template ${tpl.id}.`)
    await loadTemplates()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : {
            code: 'template_deprecate_failed',
            message: err instanceof Error ? err.message : String(err),
          }
  }
}

async function openDefinitionDrawer(row: DefinitionRecordView) {
  inspectedDef.value = row
  inspectedReadme.value = null
  inspectLoading.value = true
  try {
    const detail = await adminApi.getDefinition(row.id)
    inspectedDef.value = detail
    try {
      inspectedReadme.value = await adminApi.getDefinitionReadme(row.id)
    } catch {
      inspectedReadme.value = null
    }
  } catch {
    /* keep summary row if detail fails */
  } finally {
    inspectLoading.value = false
  }
}

async function onExportArchive(row: DefinitionRecordView) {
  try {
    const blob = await adminApi.exportDefinitionArchive(row.id)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${row.definition_id}-${row.version}.zip`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
    toasts.info(`Exported ${row.definition_id}-${row.version}.zip.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'export_failed', message: err instanceof Error ? err.message : String(err) }
  }
}
</script>

<template>
  <section data-testid="admin-definitions-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Node Definitions &amp; Platform Templates</h1>
        <p>
          Upload and screen IaC node-definition packages, enforce two-person non-author approvals
          (Invariant 11), and retire deprecated definitions or platform starter templates.
        </p>
      </div>
      <button
        v-if="canManage"
        type="button"
        class="cr-btn cr-btn-primary"
        data-testid="definitions-upload-open-btn"
        @click="openUploadModal"
      >
        <ShellIcon name="plus" :size="15" />
        <span>Upload / Register Package</span>
      </button>
    </header>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      dismissible
      style="margin-bottom: 16px"
      @dismiss="actionError = null"
    />

    <!-- Sub-tabs: Node Definitions vs Platform Starter Templates -->
    <div v-if="canViewCatalog" role="tablist" aria-label="Catalog governance tabs" class="cr-section-tabs">
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'definitions'"
        class="cr-section-tab"
        :class="{ active: activeTab === 'definitions' }"
        data-testid="definitions-tab-definitions"
        @click="activeTab = 'definitions'"
      >
        Node Definitions ({{ definitionsTotal }})
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'templates'"
        class="cr-section-tab"
        :class="{ active: activeTab === 'templates' }"
        data-testid="definitions-tab-templates"
        @click="activeTab = 'templates'"
      >
        Platform Starter Templates ({{ templatesTotal }})
      </button>
    </div>

    <!-- Tab 1: Node Definitions -->
    <div v-if="activeTab === 'definitions'" data-testid="definitions-panel-list">
      <DataTable
        :columns="defColumns"
        :items="definitions"
        :total="definitionsTotal"
        :limit="defLimit"
        :offset="defOffset"
        :sort="defSort"
        :search="defSearch"
        :loading="defLoading"
        :error="defError"
        search-placeholder="Search definition ID, display name, or category…"
        caption="Node definition versions"
        empty-title="No node definitions match"
        empty-description="Upload a definition package or adjust the status filter."
        @update:search="(q) => { defSearch = q; defOffset = 0; loadDefinitions() }"
        @update:sort="(s) => { defSort = s; defOffset = 0; loadDefinitions() }"
        @update:limit="(l) => { defLimit = l; defOffset = 0; loadDefinitions() }"
        @update:offset="(o) => { defOffset = o; loadDefinitions() }"
        @retry="loadDefinitions"
      >
        <template #filters>
          <label :for="statusFilterId" class="cr-inline-filter-label">
            <span>Status</span>
            <select
              :id="statusFilterId"
              v-model="defStatusFilter"
              class="cr-select cr-select-compact"
              data-testid="definitions-status-filter"
              @change="() => { defOffset = 0; loadDefinitions() }"
            >
              <option value="">All statuses</option>
              <option value="draft">Draft</option>
              <option value="in_review">In Review</option>
              <option value="approved">Approved</option>
              <option value="deprecated">Deprecated</option>
            </select>
          </label>
        </template>

        <template #cell-display_name="{ row }">
          <div style="display: flex; flex-direction: column; gap: 2px">
            <strong :data-testid="`def-title-${row.definition_id}-${row.version}`">
              {{ row.display_name }}
            </strong>
            <code style="font-size: 11.5px; color: var(--cr-ink-muted)">
              {{ row.definition_id }} ({{ row.id }})
            </code>
          </div>
        </template>

        <template #cell-version="{ row }">
          <code class="cr-format-tag">{{ row.version }}</code>
        </template>

        <template #cell-category="{ row }">
          <span>{{ row.category }} · {{ row.kind }}</span>
        </template>

        <template #cell-scope="{ row }">
          <span class="cr-format-tag">{{ row.scope }}</span>
        </template>

        <template #cell-status="{ row }">
          <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 3px">
            <StatusBadge
              :status="row.status"
              :data-testid="`def-status-${row.definition_id}-${row.version}`"
            />
            <span
              v-if="row.status === 'deprecated' && row.deprecation_reason"
              style="font-size: 11.5px; color: var(--cr-ink-muted)"
            >
              {{ row.deprecation_reason }}
            </span>
          </div>
        </template>

        <template #cell-package_digest="{ row }">
          <code class="cr-format-tag" :title="row.package_digest">
            {{ row.package_digest.slice(0, 19) }}…
          </code>
        </template>

        <template #row-actions="{ row }">
          <div style="display: flex; flex-direction: column; align-items: flex-end; gap: 4px">
            <div style="display: inline-flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end">
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :data-testid="`def-inspect-btn-${row.definition_id}-${row.version}`"
                @click="openDefinitionDrawer(row)"
              >
                Inspect
              </button>

              <button
                v-if="row.status === 'draft' && row.scope === 'tenant' && canManage"
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :data-testid="`def-submit-btn-${row.definition_id}-${row.version}`"
                @click="onSubmitForReview(row)"
              >
                Submit for Review
              </button>

              <button
                v-if="evaluateDefinitionApproval(row, currentUserId, canApprove).canShow"
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :disabled="!evaluateDefinitionApproval(row, currentUserId, canApprove).enabled"
                :title="evaluateDefinitionApproval(row, currentUserId, canApprove).reason ?? undefined"
                :data-testid="`def-approve-btn-${row.definition_id}-${row.version}`"
                @click="onApproveDefinition(row)"
              >
                Approve
              </button>

              <button
                v-if="
                  evaluateDefinitionDeprecation(row, auth.isPlatformAdmin.value, canManage).canShow &&
                  evaluateDefinitionDeprecation(row, auth.isPlatformAdmin.value, canManage).enabled
                "
                type="button"
                class="cr-btn cr-btn-sm cr-btn-danger"
                :data-testid="`def-deprecate-btn-${row.definition_id}-${row.version}`"
                @click="onDeprecateDefinition(row)"
              >
                Deprecate
              </button>

              <button
                v-if="canManage"
                type="button"
                class="cr-btn cr-btn-sm"
                :data-testid="`def-export-btn-${row.definition_id}-${row.version}`"
                @click="onExportArchive(row)"
              >
                Export
              </button>
            </div>

            <span
              v-if="
                evaluateDefinitionApproval(row, currentUserId, canApprove).canShow &&
                evaluateDefinitionApproval(row, currentUserId, canApprove).reason
              "
              class="cr-inline-guard-note"
              :data-testid="`def-approve-reason-${row.definition_id}-${row.version}`"
            >
              {{ evaluateDefinitionApproval(row, currentUserId, canApprove).reason }}
            </span>
          </div>
        </template>
      </DataTable>
    </div>

    <!-- Tab 2: Platform Starter Templates (Carried T51 Retirement) -->
    <div v-else data-testid="definitions-panel-templates">
      <DataTable
        :columns="tplColumns"
        :items="templates"
        :total="templatesTotal"
        :limit="50"
        :offset="0"
        :search="tplSearch"
        :loading="tplLoading"
        :error="tplError"
        search-placeholder="Search template ID, display name, or category…"
        caption="Platform starter and evaluation templates"
        @update:search="(q) => { tplSearch = q; loadTemplates() }"
        @retry="loadTemplates"
      >
        <template #filters>
          <label class="cr-checkbox-row" :for="tplIncludeDepId" style="font-size: 12.5px">
            <input
              :id="tplIncludeDepId"
              v-model="includeDeprecatedTemplates"
              type="checkbox"
              data-testid="templates-include-deprecated"
              @change="loadTemplates"
            />
            <span>Include retired templates</span>
          </label>
        </template>

        <template #cell-display_name="{ row }">
          <div style="display: flex; flex-direction: column; gap: 2px">
            <strong :data-testid="`tpl-title-${row.id}`">{{ row.display_name }}</strong>
            <code style="font-size: 11.5px; color: var(--cr-ink-muted)">{{ row.id }}</code>
          </div>
        </template>

        <template #cell-version="{ row }">
          <span class="cr-format-tag">v{{ row.version }}</span>
        </template>

        <template #cell-status="{ row }">
          <div style="display: flex; flex-direction: column; align-items: flex-start; gap: 3px">
            <StatusBadge :status="row.status" :data-testid="`tpl-status-${row.id}`" />
            <span
              v-if="row.status === 'deprecated' && row.deprecation_reason"
              style="font-size: 11.5px; color: var(--cr-ink-muted)"
              :data-testid="`tpl-deprecation-reason-${row.id}`"
            >
              {{ row.deprecation_reason }}
            </span>
          </div>
        </template>

        <template #cell-definitions="{ row }">
          <div style="display: flex; flex-wrap: wrap; gap: 4px">
            <code v-for="d in row.definitions" :key="d" class="cr-format-tag">{{ d }}</code>
          </div>
        </template>

        <template #row-actions="{ row }">
          <button
            v-if="canDeprecatePlatformTemplate(row, auth.isPlatformAdmin.value, canManage)"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            :data-testid="`tpl-deprecate-btn-${row.id}`"
            @click="onRetirePlatformTemplate(row)"
          >
            Retire Template
          </button>
          <span
            v-else-if="row.status === 'approved' && !auth.isPlatformAdmin.value"
            style="font-size: 11.5px; color: var(--cr-ink-muted)"
          >
            Platform admin only
          </span>
        </template>
      </DataTable>
    </div>

    <!-- Upload / Register Package Modal with Screening Diagnostic Viewer -->
    <ModalDialog
      :open="uploadOpen"
      title="Upload &amp; Screen Node Definition Package"
      wide
      test-id="definition-upload-dialog"
      @close="uploadOpen = false"
    >
      <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
        <div class="cr-field">
          <label class="cr-field-label" :for="uploadModeId">Package source</label>
          <select
            :id="uploadModeId"
            v-model="uploadMode"
            class="cr-select"
            data-testid="def-upload-mode-select"
            @change="screeningOutcome = null"
          >
            <option value="manifest">Manifest YAML + IaC text files</option>
            <option value="archive">ZIP package archive (.zip)</option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="uploadVisId">Visibility</label>
          <select
            :id="uploadVisId"
            v-model="uploadVisibility"
            class="cr-select"
            data-testid="def-upload-visibility-select"
          >
            <option value="tenant">Tenant</option>
            <option value="private">Private (author &amp; approvers)</option>
            <option value="shared">Shared</option>
          </select>
        </div>
      </div>

      <template v-if="uploadMode === 'archive'">
        <div class="cr-field">
          <label class="cr-field-label" :for="uploadZipId">
            Package archive (.zip, max {{ formatBytes(MAX_ARCHIVE_BYTES) }})
          </label>
          <input
            :id="uploadZipId"
            type="file"
            accept=".zip,application/zip"
            class="cr-input"
            data-testid="def-upload-archive-input"
            @change="onArchiveSelected"
          />
        </div>
      </template>

      <template v-else>
        <div class="cr-field">
          <label class="cr-field-label" :for="uploadManifestId">
            <code>manifest.yaml</code> <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <textarea
            :id="uploadManifestId"
            v-model="manifestText"
            rows="8"
            class="cr-textarea cr-mono-area"
            data-testid="def-upload-manifest-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="uploadIacPathId">IaC entry file path</label>
          <input
            :id="uploadIacPathId"
            v-model="iacPath"
            type="text"
            class="cr-input"
            data-testid="def-upload-iac-path-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="uploadIacBodyId">IaC file content</label>
          <textarea
            :id="uploadIacBodyId"
            v-model="iacContent"
            rows="5"
            class="cr-textarea cr-mono-area"
            data-testid="def-upload-iac-content-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="uploadReadmeId"><code>README.md</code> (plain text)</label>
          <textarea
            :id="uploadReadmeId"
            v-model="readmeContent"
            rows="2"
            class="cr-textarea cr-mono-area"
            data-testid="def-upload-readme-input"
          />
        </div>
      </template>

      <!-- Screening Result Viewer -->
      <div
        v-if="screeningOutcome"
        class="cr-card"
        :class="
          screeningOutcome.status === 'passed' ? 'cr-screening-pass' : 'cr-screening-reject'
        "
        style="margin-top: 12px"
        role="status"
        data-testid="definition-screening-report"
      >
        <template v-if="screeningOutcome.status === 'passed'">
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
            <strong data-testid="screening-status-label">
              Screening Passed — Draft Registered
            </strong>
            <StatusBadge status="approved" label="Passed Screening" />
          </div>
          <div style="margin-top: 8px; font-size: 12.5px; display: grid; gap: 4px">
            <div>
              Definition:
              <strong>
                {{ screeningOutcome.record.definition_id }}@{{ screeningOutcome.record.version }}
              </strong>
              (<code>{{ screeningOutcome.record.id }}</code>)
            </div>
            <div>
              Package digest:
              <code data-testid="screening-package-digest">
                {{ screeningOutcome.record.package_digest }}
              </code>
            </div>
            <div v-if="screeningOutcome.record.files && screeningOutcome.record.files.length > 0">
              Screened files:
              <span
                v-for="f in screeningOutcome.record.files"
                :key="f.path"
                class="cr-format-tag"
                style="margin-right: 4px"
              >
                {{ f.path }} ({{ formatBytes(f.size) }})
              </span>
            </div>
          </div>
        </template>

        <template v-else>
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
            <strong data-testid="screening-status-label">Package Rejected by Screening</strong>
            <code class="cr-error-code" data-testid="screening-error-code">
              {{ screeningOutcome.diagnostic.code }}
            </code>
          </div>
          <p style="margin: 6px 0 0; font-size: 13px" data-testid="screening-error-message">
            {{ screeningOutcome.diagnostic.message }}
          </p>
          <div
            v-if="
              screeningOutcome.diagnostic.path ||
              screeningOutcome.diagnostic.line !== null ||
              screeningOutcome.diagnostic.limit !== null
            "
            style="margin-top: 6px; font-size: 12px; display: flex; flex-wrap: wrap; gap: 8px"
          >
            <span v-if="screeningOutcome.diagnostic.path" class="cr-format-tag">
              file: {{ screeningOutcome.diagnostic.path }}
            </span>
            <span
              v-if="
                screeningOutcome.diagnostic.line !== undefined &&
                screeningOutcome.diagnostic.line !== null
              "
              class="cr-format-tag"
            >
              line: {{ screeningOutcome.diagnostic.line }}
            </span>
            <span
              v-if="
                screeningOutcome.diagnostic.limit !== undefined &&
                screeningOutcome.diagnostic.limit !== null
              "
              class="cr-format-tag"
            >
              limit: {{ screeningOutcome.diagnostic.limit }}
            </span>
          </div>
          <ul
            v-if="screeningOutcome.diagnostic.findings"
            style="margin: 8px 0 0; padding-left: 18px; font-size: 12.5px"
          >
            <li v-for="(finding, idx) in screeningOutcome.diagnostic.findings" :key="idx">
              <code>{{ finding.code }}</code>: {{ finding.message }}
              <template v-if="finding.path"> ({{ finding.path }})</template>
            </li>
          </ul>
        </template>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="uploadBusy" @click="uploadOpen = false">
          Close
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="uploadBusy"
          data-testid="def-upload-submit-btn"
          @click="submitPackageUpload"
        >
          {{ uploadBusy ? 'Screening & Uploading…' : 'Screen & Register Package' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Definition Detail SlideDrawer -->
    <SlideDrawer
      :open="Boolean(inspectedDef)"
      :title="inspectedDef ? `${inspectedDef.display_name} (${inspectedDef.version})` : 'Definition'"
      :subtitle="inspectedDef ? `${inspectedDef.definition_id} · ${inspectedDef.status}` : ''"
      test-id="definition-detail-drawer"
      @close="inspectedDef = null"
    >
      <div v-if="inspectLoading" style="font-size: 13px; color: var(--cr-ink-muted)">
        Loading definition details…
      </div>
      <div v-else-if="inspectedDef" style="display: flex; flex-direction: column; gap: 14px">
        <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center">
          <StatusBadge :status="inspectedDef.status" />
          <span class="cr-format-tag">scope: {{ inspectedDef.scope }}</span>
          <span class="cr-format-tag">visibility: {{ inspectedDef.visibility }}</span>
        </div>

        <p style="margin: 0; font-size: 13.5px">{{ inspectedDef.description }}</p>

        <div class="cr-card" style="padding: 12px 14px; font-size: 12.5px; display: grid; gap: 4px">
          <div><strong>Record ID:</strong> <code>{{ inspectedDef.id }}</code></div>
          <div><strong>Manifest digest:</strong> <code style="word-break: break-all">{{ inspectedDef.digest }}</code></div>
          <div><strong>Package digest:</strong> <code style="word-break: break-all">{{ inspectedDef.package_digest }}</code></div>
          <div><strong>Author:</strong> {{ inspectedDef.author }}</div>
          <div v-if="inspectedDef.submitted_by"><strong>Submitted by:</strong> {{ inspectedDef.submitted_by }}</div>
          <div v-if="inspectedDef.approved_by"><strong>Approved by:</strong> {{ inspectedDef.approved_by }}</div>
          <div v-if="inspectedDef.deprecated_by">
            <strong>Deprecated by:</strong> {{ inspectedDef.deprecated_by }}
            <template v-if="inspectedDef.deprecation_reason"> ({{ inspectedDef.deprecation_reason }})</template>
          </div>
          <div><strong>Updated:</strong> {{ formatTimestamp(inspectedDef.updated_at) }}</div>
        </div>

        <div v-if="inspectedDef.files && inspectedDef.files.length > 0">
          <div class="cr-field-label">Package Files ({{ inspectedDef.files.length }})</div>
          <div style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
            <div
              v-for="f in inspectedDef.files"
              :key="f.path"
              class="cr-card"
              style="padding: 8px 12px; font-size: 12px"
            >
              <div style="display: flex; justify-content: space-between">
                <code>{{ f.path }}</code>
                <span>{{ formatBytes(f.size) }}</span>
              </div>
              <code style="font-size: 11px; color: var(--cr-ink-muted); word-break: break-all">
                {{ f.digest }}
              </code>
            </div>
          </div>
        </div>

        <div v-if="inspectedReadme">
          <div class="cr-field-label">README.md (plain text, sandboxed)</div>
          <pre class="cr-readme-box" data-testid="definition-readme-text">{{ inspectedReadme }}</pre>
        </div>
      </div>
    </SlideDrawer>
  </section>
</template>

<style scoped>
.cr-section-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}

.cr-section-tab {
  border: 1px solid var(--cr-border-strong);
  background: var(--cr-surface);
  color: var(--cr-ink-secondary);
  border-radius: 8px;
  padding: 7px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.cr-section-tab.active {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
  color: var(--cr-primary-ink);
}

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

.cr-inline-guard-note {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--cr-warning-ink);
  max-width: 360px;
  text-align: right;
}

.cr-mono-area {
  font-family: var(--cr-mono);
  font-size: 12px;
}

.cr-screening-pass {
  background: var(--cr-success-bg);
  border-color: var(--cr-success-border);
  color: var(--cr-success-ink);
}

.cr-screening-reject {
  background: var(--cr-danger-bg);
  border-color: var(--cr-danger-border);
  color: var(--cr-danger-ink);
}

.cr-readme-box {
  margin: 6px 0 0;
  padding: 10px 12px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-family: var(--cr-mono);
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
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
