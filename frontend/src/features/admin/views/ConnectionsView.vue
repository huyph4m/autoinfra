<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ModalDialog,
  SchemaForm,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  extractSchemaDefaults,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type {
  ConnectionProbeView,
  ConnectionTypeView,
  ConnectionUsageItem,
  ConnectionView,
} from '../types'
import {
  connectionSettingsToJsonSchema,
  extractConnectionRefusalUsages,
  findEndpointSetting,
  formatTimestamp,
  parseCommaList,
  validateSecretRefInput,
} from '../utils'

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const typeFilterId = `cr-conn-type-filter-${useId()}`
const statusFilterId = `cr-conn-status-filter-${useId()}`
const formNameId = `cr-conn-name-${useId()}`
const formTypeId = `cr-conn-type-${useId()}`
const formScopeId = `cr-conn-scope-${useId()}`
const formDescId = `cr-conn-desc-${useId()}`
const formEndpointId = `cr-conn-endpoint-${useId()}`
const formCredRefId = `cr-conn-credref-${useId()}`
const formTlsId = `cr-conn-tls-${useId()}`
const formCaRefId = `cr-conn-caref-${useId()}`
const formSharedId = `cr-conn-shared-${useId()}`
const rotateRefId = `cr-conn-rotateref-${useId()}`

const connectionTypes = ref<ConnectionTypeView[]>([])
const connections = ref<ConnectionView[]>([])
const total = ref(0)
const search = ref('')
const typeFilter = ref('')
const statusFilter = ref('')
const sort = ref('name')
const limit = ref(25)
const offset = ref(0)
const loading = ref(false)
const pageError = ref<ApiError | Error | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Refused delete usage breakdown
const deleteRefusal = ref<{
  connectionName: string
  items: ConnectionUsageItem[]
  totalCount: number
} | null>(null)

// Latest interactive Test Connection result
const latestTestResult = ref<{
  connectionId: string
  connectionName: string
  probe: ConnectionProbeView
} | null>(null)

// Create / Edit modal state
const formOpen = ref(false)
const editingConnection = ref<ConnectionView | null>(null)
const formName = ref('')
const formType = ref('')
const formScope = ref<'tenant' | 'platform'>('tenant')
const formDescription = ref('')
const formEndpoint = ref('')
const formSettings = ref<Record<string, unknown>>({})
const formSettingsValid = ref(true)
const formCredentialRef = ref('')
const formTlsVerify = ref(true)
const formCaRef = ref('')
const formSharedWithRaw = ref('')
const formBusy = ref(false)
const formError = ref<ApiError | { code: string; message: string } | null>(null)

// Rotate secret modal state
const rotateTarget = ref<ConnectionView | null>(null)
const rotateNewRef = ref('')
const rotateBusy = ref(false)
const rotateError = ref<ApiError | { code: string; message: string } | null>(null)

// Usage drawer state
const usageTarget = ref<ConnectionView | null>(null)
const usageItems = ref<ConnectionUsageItem[]>([])
const usageLoading = ref(false)
const usageError = ref<ApiError | Error | null>(null)

const columns: DataTableColumn<ConnectionView>[] = [
  { key: 'name', label: 'Name', sortable: true },
  { key: 'connection_type', label: 'Type', sortable: true },
  { key: 'endpoint', label: 'Endpoint' },
  { key: 'credential_ref', label: 'Credential Reference' },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'last_probe', label: 'Last Probe' },
]

const isPlatformAdmin = computed(() => auth.isPlatformAdmin.value)
const activeTenant = computed(() => auth.state.activeTenant)

const selectedTypeSpec = computed<ConnectionTypeView | null>(
  () => connectionTypes.value.find((t) => t.connection_type === formType.value) ?? null,
)

const endpointSettingSpec = computed(() =>
  selectedTypeSpec.value ? findEndpointSetting(selectedTypeSpec.value.settings) : null,
)

const settingsJsonSchema = computed(() =>
  selectedTypeSpec.value
    ? connectionSettingsToJsonSchema(selectedTypeSpec.value.settings)
    : { type: 'object' as const, properties: {}, additionalProperties: false },
)

const credentialRefError = computed(() => {
  if (editingConnection.value || !selectedTypeSpec.value?.requires_credential) {
    if (!editingConnection.value && formCredentialRef.value.trim()) {
      return validateSecretRefInput(formCredentialRef.value, false)
    }
    return null
  }
  return validateSecretRefInput(formCredentialRef.value, true)
})

const caRefError = computed(() => validateSecretRefInput(formCaRef.value, false))

const rotateRefError = computed(() => validateSecretRefInput(rotateNewRef.value, false))

async function loadTypesAndConnections() {
  loading.value = true
  pageError.value = null
  try {
    const [typesRes, listRes] = await Promise.all([
      connectionTypes.value.length > 0
        ? Promise.resolve({ types: connectionTypes.value })
        : adminApi.listConnectionTypes(),
      adminApi.listConnections({
        q: search.value || undefined,
        connection_type: typeFilter.value || undefined,
        status: statusFilter.value || undefined,
        sort: sort.value || undefined,
        limit: limit.value,
        offset: offset.value,
      }),
    ])
    connectionTypes.value = typesRes.types
    connections.value = listRes.items
    total.value = listRes.total
  } catch (err) {
    pageError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    loading.value = false
  }
}

watch(
  () => auth.state.activeTenant,
  () => {
    offset.value = 0
    deleteRefusal.value = null
    latestTestResult.value = null
    void loadTypesAndConnections()
  },
)

onMounted(() => {
  void loadTypesAndConnections()
})

function onTypeSelectionChange() {
  if (editingConnection.value) return
  formSettings.value = extractSchemaDefaults(settingsJsonSchema.value)
  formCredentialRef.value = ''
}

function openCreateModal() {
  editingConnection.value = null
  const initialType = connectionTypes.value[0]?.connection_type ?? 'simulated'
  formType.value = initialType
  formName.value = ''
  formScope.value = 'tenant'
  formDescription.value = ''
  formEndpoint.value = ''
  const spec = connectionTypes.value.find((t) => t.connection_type === initialType)
  formSettings.value = spec
    ? extractSchemaDefaults(connectionSettingsToJsonSchema(spec.settings))
    : {}
  formCredentialRef.value = ''
  formTlsVerify.value = true
  formCaRef.value = ''
  formSharedWithRaw.value = ''
  formError.value = null
  formOpen.value = true
}

function openEditModal(conn: ConnectionView) {
  editingConnection.value = conn
  formName.value = conn.name
  formType.value = conn.connection_type
  formScope.value = conn.scope === 'platform' ? 'platform' : 'tenant'
  formDescription.value = conn.description ?? ''
  formEndpoint.value = conn.endpoint ?? ''
  formSettings.value = { ...(conn.settings ?? {}) }
  formCredentialRef.value = ''
  formTlsVerify.value = conn.tls_verify ?? true
  formCaRef.value = conn.ca_ref ?? ''
  formSharedWithRaw.value = (conn.shared_with ?? []).join(', ')
  formError.value = null
  formOpen.value = true
}

async function submitConnectionForm() {
  const name = formName.value.trim()
  if (!name) {
    formError.value = { code: 'validation_error', message: 'Connection name is required.' }
    return
  }
  if (endpointSettingSpec.value?.required && !formEndpoint.value.trim()) {
    formError.value = { code: 'endpoint_required', message: 'Endpoint URL or address is required.' }
    return
  }
  if (!formSettingsValid.value) {
    formError.value = {
      code: 'invalid_settings',
      message: 'Fix schema validation errors in connection settings before saving.',
    }
    return
  }
  if (credentialRefError.value) {
    formError.value = { code: 'invalid_secret_ref', message: credentialRefError.value }
    return
  }
  if (caRefError.value) {
    formError.value = { code: 'invalid_ca_ref', message: caRefError.value }
    return
  }

  formBusy.value = true
  formError.value = null
  try {
    if (editingConnection.value) {
      const prevCa = editingConnection.value.ca_ref ?? ''
      const nextCa = formCaRef.value.trim()
      await adminApi.updateConnection(editingConnection.value.id, {
        revision: editingConnection.value.revision,
        name,
        description: formDescription.value.trim(),
        endpoint: formEndpoint.value.trim() || null,
        settings: formSettings.value,
        tls_verify: selectedTypeSpec.value?.supports_tls ? formTlsVerify.value : undefined,
        ca_ref: nextCa || undefined,
        clear_ca_ref: Boolean(prevCa && !nextCa),
        ...(editingConnection.value.scope === 'platform'
          ? { shared_with: parseCommaList(formSharedWithRaw.value) }
          : {}),
      })
      toasts.success(`Updated connection ${name}.`)
    } else {
      await adminApi.createConnection({
        name,
        connection_type: formType.value,
        scope: auth.isPlatformAdmin.value ? formScope.value : 'tenant',
        endpoint: formEndpoint.value.trim() || null,
        settings: formSettings.value,
        credential_ref:
          selectedTypeSpec.value?.requires_credential && formCredentialRef.value.trim()
            ? formCredentialRef.value.trim()
            : null,
        tls_verify: selectedTypeSpec.value?.supports_tls ? formTlsVerify.value : true,
        ca_ref: formCaRef.value.trim() || null,
        description: formDescription.value.trim(),
        shared_with:
          auth.isPlatformAdmin.value && formScope.value === 'platform'
            ? parseCommaList(formSharedWithRaw.value)
            : [],
      })
      toasts.success(`Created connection ${name}.`)
    }
    formOpen.value = false
    await loadTypesAndConnections()
  } catch (err) {
    formError.value =
      err instanceof ApiError
        ? err
        : { code: 'connection_save_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    formBusy.value = false
  }
}

async function onTestConnection(conn: ConnectionView) {
  actionError.value = null
  try {
    const probe = await adminApi.testConnection(conn.id)
    latestTestResult.value = {
      connectionId: conn.id,
      connectionName: conn.name,
      probe,
    }
    toasts.info(`Probe finished for ${conn.name}: ${probe.status} (${probe.reason}).`)
    await loadTypesAndConnections()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'probe_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

function openRotateModal(conn: ConnectionView) {
  rotateTarget.value = conn
  rotateNewRef.value = ''
  rotateError.value = null
}

async function submitRotateSecret() {
  const target = rotateTarget.value
  if (!target) return
  if (rotateRefError.value) {
    rotateError.value = { code: 'invalid_secret_ref', message: rotateRefError.value }
    return
  }

  const decision = await confirm({
    title: `Rotate credential version for "${target.name}"?`,
    message:
      'Rotating advances this connection to the next provisioned secret version in the secret store while in-flight operations complete with their pinned version.',
    confirmLabel: 'Rotate secret version',
    tone: 'primary',
  })
  if (!decision.confirmed) return

  rotateBusy.value = true
  rotateError.value = null
  try {
    const updated = await adminApi.rotateConnectionSecret(target.id, {
      revision: target.revision,
      credential_ref: rotateNewRef.value.trim() || null,
    })
    rotateTarget.value = null
    toasts.success(
      `Rotated ${updated.name} credential to version v${updated.secret_version ?? '?'}.`,
    )
    await loadTypesAndConnections()
  } catch (err) {
    rotateError.value =
      err instanceof ApiError
        ? err
        : { code: 'rotate_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    rotateBusy.value = false
  }
}

async function onToggleConnectionStatus(conn: ConnectionView) {
  actionError.value = null
  const isDisabling = conn.status !== 'disabled'
  const decision = await confirm({
    title: isDisabling ? `Disable connection "${conn.name}"?` : `Enable connection "${conn.name}"?`,
    message: isDisabling
      ? 'Disabling prevents any new scenario instance launches against this connection while allowing active instances to tear down cleanly.'
      : 'Enabling allows new scenario instance launches to select this connection again.',
    confirmLabel: isDisabling ? 'Disable connection' : 'Enable connection',
    tone: isDisabling ? 'danger' : 'primary',
  })
  if (!decision.confirmed) return

  try {
    if (isDisabling) {
      await adminApi.disableConnection(conn.id, conn.revision)
      toasts.success(`Disabled connection ${conn.name}.`)
    } else {
      await adminApi.enableConnection(conn.id, conn.revision)
      toasts.success(`Enabled connection ${conn.name}.`)
    }
    await loadTypesAndConnections()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'status_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function openUsageDrawer(conn: ConnectionView) {
  usageTarget.value = conn
  usageLoading.value = true
  usageError.value = null
  try {
    const res = await adminApi.getConnectionUsage(conn.id)
    usageItems.value = res.used_by
  } catch (err) {
    usageError.value = err instanceof Error ? err : new Error(String(err))
  } finally {
    usageLoading.value = false
  }
}

async function onDeleteConnection(conn: ConnectionView) {
  actionError.value = null
  deleteRefusal.value = null
  const decision = await confirm({
    title: `Delete connection "${conn.name}"?`,
    message: `Permanently delete saved connection "${conn.name}". Deletion is refused if any live instance, scenario, or definition still references it.`,
    confirmLabel: 'Delete connection',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  try {
    await adminApi.deleteConnection(conn.id)
    toasts.success(`Deleted connection ${conn.name}.`)
    await loadTypesAndConnections()
  } catch (err) {
    const refusal = extractConnectionRefusalUsages(err)
    if (refusal) {
      deleteRefusal.value = {
        connectionName: conn.name,
        items: refusal.items,
        totalCount: refusal.totalCount,
      }
    }
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'delete_failed', message: err instanceof Error ? err.message : String(err) }
  }
}
</script>

<template>
  <section data-testid="admin-connections-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>External Connections</h1>
        <p>
          Configure hypervisor, container, VPN gateway, and Git connections using schema-validated
          settings and write-only <code>secret://</code> references (Invariant 13).
        </p>
      </div>
      <button
        type="button"
        class="cr-btn cr-btn-primary"
        data-testid="connections-create-open-btn"
        @click="openCreateModal"
      >
        <ShellIcon name="plus" :size="15" />
        <span>New Connection</span>
      </button>
    </header>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      dismissible
      style="margin-bottom: 14px"
      @dismiss="actionError = null"
    />

    <!-- Dependent usage list when Delete is refused (Criterion 3) -->
    <div
      v-if="deleteRefusal"
      class="cr-card cr-refusal-card"
      style="margin-bottom: 16px"
      role="region"
      aria-label="Connection dependencies preventing deletion"
      data-testid="connection-delete-refused-usages"
    >
      <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 12px">
        <div>
          <h2 style="margin: 0 0 4px; font-size: 15px">
            Cannot delete "{{ deleteRefusal.connectionName }}" — referenced by
            {{ deleteRefusal.totalCount }} object(s)
          </h2>
          <p class="cr-field-desc">
            Tear down or update the following dependent objects before deleting this connection:
          </p>
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-sm cr-btn-ghost"
          aria-label="Dismiss dependency list"
          @click="deleteRefusal = null"
        >
          <ShellIcon name="close" :size="15" />
        </button>
      </div>
      <ul style="margin: 10px 0 0; padding-left: 18px; font-size: 13px">
        <li
          v-for="item in deleteRefusal.items"
          :key="`${item.kind}-${item.id}`"
          :data-testid="`refusal-usage-item-${item.id}`"
        >
          <strong>{{ item.kind }}</strong>: {{ item.name }} (<code>{{ item.id }}</code>)
        </li>
      </ul>
    </div>

    <!-- Latest interactive Test Connection probe banner -->
    <div
      v-if="latestTestResult"
      class="cr-card"
      style="margin-bottom: 16px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px"
      data-testid="connection-test-result-card"
    >
      <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 10px">
        <strong>Probe result for {{ latestTestResult.connectionName }}:</strong>
        <StatusBadge :status="latestTestResult.probe.status" />
        <code class="cr-format-tag" data-testid="connection-test-reason">
          {{ latestTestResult.probe.reason }}
        </code>
        <span style="font-size: 13px; color: var(--cr-ink-secondary)" data-testid="connection-test-latency">
          {{ latestTestResult.probe.latency_ms }} ms
        </span>
        <span style="font-size: 12px; color: var(--cr-ink-muted)">
          at {{ formatTimestamp(latestTestResult.probe.observed_at) }}
        </span>
      </div>
      <button
        type="button"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        aria-label="Dismiss probe result"
        @click="latestTestResult = null"
      >
        <ShellIcon name="close" :size="15" />
      </button>
    </div>

    <DataTable
      :columns="columns"
      :items="connections"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      :loading="loading"
      :error="pageError"
      search-placeholder="Search connection name or type…"
      caption="Saved external connections"
      empty-title="No saved connections"
      empty-description="Add an external connection using a schema-validated configuration and secret:// reference."
      @update:search="(q: string) => { search = q; offset = 0; loadTypesAndConnections() }"
      @update:sort="(s: string) => { sort = s; offset = 0; loadTypesAndConnections() }"
      @update:limit="(l: number) => { limit = l; offset = 0; loadTypesAndConnections() }"
      @update:offset="(o: number) => { offset = o; loadTypesAndConnections() }"
      @retry="loadTypesAndConnections"
    >
      <template #filters>
        <label :for="typeFilterId" class="cr-inline-filter-label">
          <span>Type</span>
          <select
            :id="typeFilterId"
            v-model="typeFilter"
            class="cr-select cr-select-compact"
            data-testid="connections-type-filter"
            @change="() => { offset = 0; loadTypesAndConnections() }"
          >
            <option value="">All types</option>
            <option v-for="t in connectionTypes" :key="t.connection_type" :value="t.connection_type">
              {{ t.label }} ({{ t.connection_type }})
            </option>
          </select>
        </label>

        <label :for="statusFilterId" class="cr-inline-filter-label">
          <span>Status</span>
          <select
            :id="statusFilterId"
            v-model="statusFilter"
            class="cr-select cr-select-compact"
            data-testid="connections-status-filter"
            @change="() => { offset = 0; loadTypesAndConnections() }"
          >
            <option value="">All statuses</option>
            <option value="enabled">Enabled</option>
            <option value="disabled">Disabled</option>
          </select>
        </label>
      </template>

      <template #cell-name="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <strong :data-testid="`connection-name-${row.id}`">{{ row.name }}</strong>
          <span style="font-size: 11.5px; color: var(--cr-ink-muted)">
            {{ row.scope ?? 'tenant' }}{{ row.tenant ? ` · ${row.tenant}` : '' }}
          </span>
        </div>
      </template>

      <template #cell-connection_type="{ row }">
        <code class="cr-format-tag">{{ row.connection_type }}</code>
      </template>

      <template #cell-endpoint="{ row }">
        <code v-if="row.endpoint" style="font-size: 12.5px">{{ row.endpoint }}</code>
        <span v-else>—</span>
      </template>

      <template #cell-credential_ref="{ row }">
        <div v-if="row.credential_ref" style="display: flex; align-items: center; gap: 6px">
          <code class="cr-format-tag" :data-testid="`connection-credref-${row.id}`">
            {{ row.credential_ref }}
          </code>
          <span
            v-if="row.secret_version !== null"
            class="cr-format-tag"
            :data-testid="`connection-secret-version-${row.id}`"
          >
            v{{ row.secret_version }}
          </span>
        </div>
        <span v-else style="font-size: 12px; color: var(--cr-ink-muted)">None required</span>
      </template>

      <template #cell-status="{ row }">
        <StatusBadge :status="row.status ?? 'enabled'" />
      </template>

      <template #cell-last_probe="{ row }">
        <div v-if="row.last_probe" style="display: flex; align-items: center; gap: 6px; font-size: 12px">
          <StatusBadge :status="row.last_probe.status" />
          <code>{{ row.last_probe.reason }}</code>
          <span style="color: var(--cr-ink-muted)">({{ row.last_probe.latency_ms }} ms)</span>
        </div>
        <span v-else style="font-size: 12px; color: var(--cr-ink-muted)">Not probed</span>
      </template>

      <template #row-actions="{ row }">
        <div v-if="row.can_manage" style="display: inline-flex; flex-wrap: wrap; gap: 6px; justify-content: flex-end">
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`connection-test-btn-${row.id}`"
            @click="onTestConnection(row)"
          >
            Test
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`connection-usage-btn-${row.id}`"
            @click="openUsageDrawer(row)"
          >
            Usage
          </button>
          <button
            v-if="row.credential_ref"
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`connection-rotate-btn-${row.id}`"
            @click="openRotateModal(row)"
          >
            Rotate Secret
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`connection-edit-btn-${row.id}`"
            @click="openEditModal(row)"
          >
            Edit
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :data-testid="`connection-toggle-btn-${row.id}`"
            @click="onToggleConnectionStatus(row)"
          >
            {{ row.status === 'disabled' ? 'Enable' : 'Disable' }}
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            :data-testid="`connection-delete-btn-${row.id}`"
            @click="onDeleteConnection(row)"
          >
            Delete
          </button>
        </div>
      </template>
    </DataTable>

    <!-- Create / Edit Connection Modal -->
    <ModalDialog
      :open="formOpen"
      :title="editingConnection ? `Edit Connection: ${editingConnection.name}` : 'New External Connection'"
      wide
      test-id="connection-form-dialog"
      @close="formOpen = false"
    >
      <ErrorBanner
        v-if="formError"
        :error="formError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="formError = null"
      />

      <form id="cr-connection-form" novalidate @submit.prevent="submitConnectionForm">
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
          <div class="cr-field">
            <label class="cr-field-label" :for="formNameId">
              Connection name <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="formNameId"
              v-model="formName"
              type="text"
              class="cr-input"
              placeholder="e.g. Lab vCenter Primary"
              required
              data-testid="connection-name-input"
            />
          </div>

          <div class="cr-field">
            <label class="cr-field-label" :for="formTypeId">
              Connection type <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <select
              :id="formTypeId"
              v-model="formType"
              class="cr-select"
              :disabled="Boolean(editingConnection)"
              data-testid="connection-type-select"
              @change="onTypeSelectionChange"
            >
              <option
                v-for="t in connectionTypes"
                :key="t.connection_type"
                :value="t.connection_type"
              >
                {{ t.label }} ({{ t.connection_type }})
              </option>
            </select>
          </div>
        </div>

        <div v-if="isPlatformAdmin && !editingConnection" class="cr-field">
          <label class="cr-field-label" :for="formScopeId">Scope</label>
          <select
            :id="formScopeId"
            v-model="formScope"
            class="cr-select"
            data-testid="connection-scope-select"
          >
            <option value="tenant">Tenant ({{ activeTenant }})</option>
            <option value="platform">Platform (shared across selected tenants)</option>
          </select>
        </div>

        <div
          v-if="isPlatformAdmin && (formScope === 'platform' || editingConnection?.scope === 'platform')"
          class="cr-field"
        >
          <label class="cr-field-label" :for="formSharedId">Shared with tenants (comma-separated)</label>
          <input
            :id="formSharedId"
            v-model="formSharedWithRaw"
            type="text"
            class="cr-input"
            placeholder="acme, globex"
            data-testid="connection-shared-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="formDescId">Description</label>
          <input
            :id="formDescId"
            v-model="formDescription"
            type="text"
            class="cr-input"
            placeholder="Optional operational description"
            data-testid="connection-description-input"
          />
        </div>

        <div v-if="endpointSettingSpec" class="cr-field">
          <label class="cr-field-label" :for="formEndpointId">
            Endpoint ({{ endpointSettingSpec.name }})
            <span v-if="endpointSettingSpec.required" class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="formEndpointId"
            v-model="formEndpoint"
            type="text"
            class="cr-input"
            placeholder="vcenter.range.internal:443"
            data-testid="connection-endpoint-input"
          />
          <p v-if="endpointSettingSpec.description" class="cr-field-desc">
            {{ endpointSettingSpec.description }}
          </p>
        </div>

        <!-- SchemaForm for type-specific non-secret settings -->
        <fieldset
          v-if="Object.keys(settingsJsonSchema.properties ?? {}).length > 0"
          class="cr-fieldset"
        >
          <legend>Adapter Settings ({{ selectedTypeSpec?.label }})</legend>
          <SchemaForm
            :schema="settingsJsonSchema"
            :model-value="formSettings"
            @update:model-value="(v) => (formSettings = v)"
            @update:valid="(ok) => (formSettingsValid = ok)"
          />
        </fieldset>

        <!-- Write-only secret:// credential reference (Invariant 13) -->
        <div v-if="selectedTypeSpec?.requires_credential" class="cr-field">
          <label class="cr-field-label" :for="formCredRefId">
            Credential reference (write-only <code>secret://</code>)
            <span v-if="!editingConnection" class="cr-required-star" aria-hidden="true">*</span>
          </label>

          <template v-if="editingConnection">
            <div class="cr-banner cr-banner-info" data-testid="connection-edit-credref-readonly">
              <ShellIcon name="lock" :size="16" />
              <span>
                Active reference:
                <code>{{ editingConnection.credential_ref }}</code>
                (v{{ editingConnection.secret_version ?? 1 }}). Stored secret values are never
                returned or displayed; use <strong>Rotate Secret</strong> to move to a new version.
              </span>
            </div>
          </template>
          <template v-else>
            <input
              :id="formCredRefId"
              v-model="formCredentialRef"
              type="text"
              class="cr-input"
              :class="{ invalid: Boolean(credentialRefError) }"
              placeholder="secret://tenants/acme/vcenter"
              autocomplete="off"
              data-testid="connection-credref-input"
            />
            <p class="cr-field-desc">
              Supply only the operator-provisioned <code>secret://</code> path — never enter a
              password, token, or private key.
            </p>
            <p
              v-if="credentialRefError"
              class="cr-field-error"
              role="alert"
              data-testid="connection-credref-error"
            >
              {{ credentialRefError }}
            </p>
          </template>
        </div>

        <div v-if="selectedTypeSpec?.supports_tls" class="cr-fieldset">
          <div class="cr-field" style="margin-bottom: 10px">
            <label class="cr-checkbox-row" :for="formTlsId">
              <input
                :id="formTlsId"
                v-model="formTlsVerify"
                type="checkbox"
                data-testid="connection-tls-checkbox"
              />
              <span>Verify peer TLS certificate</span>
            </label>
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="formCaRefId">Custom CA bundle reference (optional)</label>
            <input
              :id="formCaRefId"
              v-model="formCaRef"
              type="text"
              class="cr-input"
              placeholder="secret://tenants/acme/cabundle"
              autocomplete="off"
              data-testid="connection-caref-input"
            />
            <p v-if="caRefError" class="cr-field-error" role="alert">{{ caRefError }}</p>
          </div>
        </div>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="formBusy" @click="formOpen = false">
          Cancel
        </button>
        <button
          type="submit"
          form="cr-connection-form"
          class="cr-btn cr-btn-primary"
          :disabled="formBusy"
          data-testid="connection-save-btn"
        >
          {{ formBusy ? 'Saving…' : editingConnection ? 'Save Changes' : 'Create Connection' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Rotate Secret Modal -->
    <ModalDialog
      :open="Boolean(rotateTarget)"
      :title="rotateTarget ? `Rotate Credential: ${rotateTarget.name}` : 'Rotate Credential'"
      test-id="rotate-secret-dialog"
      @close="rotateTarget = null"
    >
      <ErrorBanner
        v-if="rotateError"
        :error="rotateError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="rotateError = null"
      />
      <div v-if="rotateTarget" style="display: flex; flex-direction: column; gap: 12px">
        <p style="margin: 0; font-size: 13.5px; color: var(--cr-ink-secondary)">
          Current reference: <code>{{ rotateTarget.credential_ref }}</code> at version
          <strong>v{{ rotateTarget.secret_version ?? 1 }}</strong>. Leave the field below blank to
          advance to <strong>v{{ (rotateTarget.secret_version ?? 1) + 1 }}</strong> of the same
          reference, or enter a replacement <code>secret://</code> reference.
        </p>

        <div class="cr-field" style="margin-bottom: 0">
          <label class="cr-field-label" :for="rotateRefId">
            Replacement <code>secret://</code> reference (optional)
          </label>
          <input
            :id="rotateRefId"
            v-model="rotateNewRef"
            type="text"
            class="cr-input"
            placeholder="Leave empty to advance current secret:// reference to next version"
            autocomplete="off"
            data-testid="rotate-credref-input"
          />
          <p v-if="rotateRefError" class="cr-field-error" role="alert">{{ rotateRefError }}</p>
        </div>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" :disabled="rotateBusy" @click="rotateTarget = null">
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="rotateBusy"
          data-testid="rotate-submit-btn"
          @click="submitRotateSecret"
        >
          {{ rotateBusy ? 'Rotating…' : 'Rotate to Next Version' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Connection Usage Drawer -->
    <SlideDrawer
      :open="Boolean(usageTarget)"
      :title="usageTarget ? `Usage: ${usageTarget.name}` : 'Connection Usage'"
      :subtitle="usageTarget ? `${usageTarget.connection_type} · ${usageTarget.id}` : ''"
      test-id="connection-usage-drawer"
      @close="usageTarget = null"
    >
      <ErrorBanner v-if="usageError" :error="usageError" style="margin-bottom: 12px" />
      <div v-if="usageLoading" style="font-size: 13px; color: var(--cr-ink-muted)">
        Checking dependent resources…
      </div>
      <div
        v-else-if="usageItems.length === 0"
        class="cr-card"
        style="font-size: 13px; color: var(--cr-ink-muted)"
      >
        No live instances, scenarios, or definitions currently reference this connection.
      </div>
      <div v-else style="display: flex; flex-direction: column; gap: 8px">
        <div
          v-for="item in usageItems"
          :key="`${item.kind}-${item.id}`"
          class="cr-card"
          style="padding: 10px 14px"
          :data-testid="`usage-drawer-item-${item.id}`"
        >
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
            <strong>{{ item.name }}</strong>
            <span class="cr-format-tag">{{ item.kind }}</span>
          </div>
          <code style="font-size: 12px; color: var(--cr-ink-muted)">{{ item.id }}</code>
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

.cr-refusal-card {
  border-color: var(--cr-danger-border);
  background: var(--cr-danger-bg);
  color: var(--cr-danger-ink);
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
