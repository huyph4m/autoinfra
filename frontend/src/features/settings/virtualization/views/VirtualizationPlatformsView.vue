<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  FormField,
  LoadingState,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  TagInput,
  pushToast,
  useAuth,
} from '../../../../shell'
import { fetchParsedInventorySites, fetchSettingItem, fetchSettingsStatus } from '../../api'
import SettingsBreadcrumb from '../../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../../components/SettingsRestartBanner.vue'
import type { SettingsStatusView } from '../../types'
import {
  deleteVirtualizationPlatform,
  disableVirtualizationPlatform,
  enableVirtualizationPlatform,
  fetchPlatforms,
  pollVirtualizationPlatform,
  updateVirtualizationPlatform,
} from '../api'
import type { PlatformStatus, PlatformView, PlatformVisibility } from '../types'
import {
  DEFAULT_POLL_INTERVAL_SECONDS,
  MAX_POLL_INTERVAL_SECONDS,
  MIN_POLL_INTERVAL_SECONDS,
  platformKindLabel,
  platformStatusLabel,
  platformStatusTone,
  validatePlatformName,
  validatePollingInterval,
  validateVisibilityTenants,
} from '../validation'

const auth = useAuth()

const loading = ref(true)
const loadError = ref<{ message: string; code?: string } | null>(null)
const actionError = ref<{ message: string; code?: string } | null>(null)
const actionBanner = ref<string | null>(null)

const status = ref<SettingsStatusView | null>(null)
const platforms = ref<PlatformView[]>([])
const inventorySites = ref<string[]>([])
const knownTenants = ref<string[]>([])
const defaultPollSeconds = ref<number>(DEFAULT_POLL_INTERVAL_SECONDS)

const searchQuery = ref('')
const statusFilter = ref<PlatformStatus | ''>('')
const rowBusyId = ref<string | null>(null)

// Edit modal state
const editingPlatform = ref<PlatformView | null>(null)
const editName = ref('')
const editLinkedSite = ref('')
const editUseDefaultInterval = ref(false)
const editIntervalInput = ref<string | number>(String(DEFAULT_POLL_INTERVAL_SECONDS))
const editMetricVms = ref(true)
const editMetricUtilization = ref(true)
const editMetricAlarms = ref(true)
const editVisibility = ref<PlatformVisibility>('platform_admins')
const editSharedTenants = ref<string[]>([])
const editSaving = ref(false)
const editError = ref<{ message: string; code?: string } | null>(null)

// Delete confirmation modal state
const deletingPlatform = ref<PlatformView | null>(null)
const deleteSaving = ref(false)
const deleteError = ref<{ message: string; code?: string } | null>(null)

const filteredPlatforms = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return platforms.value.filter((p) => {
    if (statusFilter.value && p.status !== statusFilter.value) {
      return false
    }
    if (!q) return true
    const haystack = [
      p.name,
      p.endpoint,
      p.kind,
      p.linked_site ?? '',
      p.status,
      p.last_error_code ?? '',
    ]
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
})

const editNameIssue = computed(() => validatePlatformName(editName.value))
const editIntervalIssue = computed(() =>
  editUseDefaultInterval.value ? null : validatePollingInterval(editIntervalInput.value),
)
const editVisibilityIssue = computed(() =>
  validateVisibilityTenants(editVisibility.value, editSharedTenants.value),
)
const canSaveEdit = computed(
  () =>
    !editSaving.value &&
    editNameIssue.value === null &&
    editIntervalIssue.value === null &&
    editVisibilityIssue.value === null,
)

function formatPollTime(iso: string | null): string {
  if (!iso) return 'Never polled'
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return iso
  return dt.toISOString().replace('T', ' ').slice(0, 19) + 'Z'
}

function replacePlatformInList(updated: PlatformView) {
  const idx = platforms.value.findIndex((p) => p.id === updated.id)
  if (idx >= 0) {
    const copy = [...platforms.value]
    copy[idx] = updated
    platforms.value = copy
  } else {
    platforms.value = [...platforms.value, updated]
  }
}

async function loadPage() {
  loading.value = true
  loadError.value = null
  try {
    const [listRes, statusRes, sitesRes, pollSettingRes, quotaSettingRes] = await Promise.all([
      fetchPlatforms(),
      fetchSettingsStatus().catch(() => null),
      fetchParsedInventorySites().catch(() => null),
      fetchSettingItem('virtualization_poll_seconds').catch(() => null),
      fetchSettingItem('tenant_quotas').catch(() => null),
    ])
    platforms.value = listRes.items
    status.value = statusRes

    const rawPoll = pollSettingRes?.effective_value
    if (
      typeof rawPoll === 'number' &&
      Number.isInteger(rawPoll) &&
      rawPoll >= MIN_POLL_INTERVAL_SECONDS &&
      rawPoll <= MAX_POLL_INTERVAL_SECONDS
    ) {
      defaultPollSeconds.value = rawPoll
    }

    const siteSet = new Set<string>()
    for (const p of listRes.items) {
      if (p.source === 'inventory_site' && p.linked_site) {
        siteSet.add(p.linked_site)
      }
    }
    for (const s of sitesRes ?? []) {
      if (s.site) siteSet.add(s.site)
    }
    inventorySites.value = Array.from(siteSet).sort()

    const tenantSet = new Set<string>()
    for (const t of auth.state.user?.tenants ?? []) {
      if (t) tenantSet.add(t)
    }
    const quotaVal = quotaSettingRes?.effective_value
    if (quotaVal && typeof quotaVal === 'object' && !Array.isArray(quotaVal)) {
      for (const k of Object.keys(quotaVal as Record<string, unknown>)) {
        if (k) tenantSet.add(k)
      }
    }
    knownTenants.value = Array.from(tenantSet).sort()
  } catch (err) {
    if (err instanceof ApiError) {
      loadError.value = { message: err.message, code: err.code }
    } else {
      loadError.value = { message: 'Failed to load registered virtualization platforms.' }
    }
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadPage()
})

async function onPollNow(platform: PlatformView) {
  if (rowBusyId.value) return
  rowBusyId.value = platform.id
  actionError.value = null
  actionBanner.value = null
  try {
    const outcome = await pollVirtualizationPlatform(platform.id)
    replacePlatformInList(outcome.platform)
    if (outcome.succeeded) {
      const msg = `Polled ${outcome.platform.name}: ${outcome.cluster_count} cluster(s), ${outcome.host_count} ESXi host(s), ${outcome.datastore_count} datastore(s), ${outcome.vm_count} VM(s) (${outcome.duration_ms} ms).`
      actionBanner.value = msg
      pushToast(msg, { tone: 'success' })
    } else {
      actionError.value = {
        message: `Poll of ${outcome.platform.name} failed.`,
        code: outcome.error_code ?? 'poll_failed',
      }
    }
  } catch (err) {
    if (err instanceof ApiError) {
      actionError.value = { message: err.message, code: err.code }
    } else {
      actionError.value = { message: `Failed to poll ${platform.name}.`, code: 'poll_failed' }
    }
  } finally {
    rowBusyId.value = null
  }
}

async function onToggleEnable(platform: PlatformView) {
  if (rowBusyId.value) return
  rowBusyId.value = platform.id
  actionError.value = null
  actionBanner.value = null
  try {
    const updated = platform.enabled
      ? await disableVirtualizationPlatform(platform.id, platform.revision)
      : await enableVirtualizationPlatform(platform.id, platform.revision)
    replacePlatformInList(updated)
    const verb = updated.enabled ? 'Enabled' : 'Disabled'
    actionBanner.value = `${verb} periodic monitoring for ${updated.name}.`
    pushToast(
      `${verb} ${updated.name} — monitoring status is now ${platformStatusLabel(updated.status)}.`,
      { tone: 'success' },
    )
  } catch (err) {
    if (err instanceof ApiError) {
      actionError.value = { message: err.message, code: err.code }
    } else {
      actionError.value = {
        message: `Failed to change enabled state for ${platform.name}.`,
        code: 'state_change_failed',
      }
    }
    // Refresh in case probe failure updated last_error_code on the server
    const refreshed = await fetchPlatforms().catch(() => null)
    if (refreshed) platforms.value = refreshed.items
  } finally {
    rowBusyId.value = null
  }
}

function openEditModal(platform: PlatformView) {
  editingPlatform.value = platform
  editName.value = platform.name
  editLinkedSite.value = platform.linked_site ?? ''
  editUseDefaultInterval.value = platform.uses_default_interval
  editIntervalInput.value = String(platform.polling_interval_seconds)
  editMetricVms.value = platform.metric_groups.vm_inventory
  editMetricUtilization.value = platform.metric_groups.utilization_history
  editMetricAlarms.value = platform.metric_groups.alarms_and_events
  editVisibility.value = platform.visibility
  editSharedTenants.value = [...platform.shared_with]
  editError.value = null
}

function closeEditModal() {
  if (editSaving.value) return
  editingPlatform.value = null
  editError.value = null
}

async function saveEdit() {
  const current = editingPlatform.value
  if (!current || !canSaveEdit.value) return
  editSaving.value = true
  editError.value = null
  actionError.value = null
  try {
    const payload: Parameters<typeof updateVirtualizationPlatform>[1] = {
      revision: current.revision,
      name: editName.value.trim(),
      visibility: editVisibility.value,
      shared_with: editVisibility.value === 'shared' ? [...editSharedTenants.value] : [],
      metric_groups: {
        capacity: true,
        vm_inventory: editMetricVms.value,
        utilization_history: editMetricUtilization.value,
        alarms_and_events: editMetricAlarms.value,
      },
    }

    if (editUseDefaultInterval.value) {
      payload.use_default_polling_interval = true
    } else {
      payload.polling_interval_seconds = Number.parseInt(
        String(editIntervalInput.value).trim(),
        10,
      )
    }

    if (current.source === 'connection') {
      const nextSite = editLinkedSite.value.trim()
      if (!nextSite && current.linked_site) {
        payload.clear_linked_site = true
      } else if (nextSite !== (current.linked_site ?? '')) {
        payload.linked_site = nextSite
      }
    }

    const updated = await updateVirtualizationPlatform(current.id, payload)
    replacePlatformInList(updated)
    editingPlatform.value = null
    actionBanner.value = `Updated configuration for ${updated.name}.`
    pushToast(`Saved monitoring settings for ${updated.name}.`, { tone: 'success' })
  } catch (err) {
    if (err instanceof ApiError) {
      editError.value = { message: err.message, code: err.code }
    } else {
      editError.value = {
        message: 'Failed to save virtualization platform changes.',
        code: 'update_failed',
      }
    }
  } finally {
    editSaving.value = false
  }
}

function openDeleteModal(platform: PlatformView) {
  if (!platform.deletable) return
  deletingPlatform.value = platform
  deleteError.value = null
}

function closeDeleteModal() {
  if (deleteSaving.value) return
  deletingPlatform.value = null
  deleteError.value = null
}

async function confirmDeletePlatform() {
  const target = deletingPlatform.value
  if (!target || deleteSaving.value) return
  deleteSaving.value = true
  deleteError.value = null
  actionError.value = null
  try {
    await deleteVirtualizationPlatform(target.id)
    platforms.value = platforms.value.filter((p) => p.id !== target.id)
    deletingPlatform.value = null
    actionBanner.value = `Removed monitoring records for ${target.name} (${target.endpoint}). The vCenter was not touched.`
    pushToast(
      `Removed ${target.name}: only local monitoring records and history were deleted; the vCenter was not touched.`,
      { tone: 'success' },
    )
  } catch (err) {
    if (err instanceof ApiError) {
      deleteError.value = { message: err.message, code: err.code }
    } else {
      deleteError.value = {
        message: 'Failed to delete virtualization platform.',
        code: 'delete_failed',
      }
    }
  } finally {
    deleteSaving.value = false
  }
}
</script>

<template>
  <div class="cr-virt-platforms-view" data-testid="settings-virtualization-list-view">
    <SettingsBreadcrumb
      section="VIRTUALIZATION & INFRASTRUCTURE"
      current="Virtualization platforms"
    />

    <div class="cr-page-header">
      <div>
        <h1>Virtualization platforms</h1>
        <p>
          Read-only monitored virtualization platforms (vCenter clusters, ESXi hosts, datastores,
          and VMs). Monitoring never modifies a vCenter.
        </p>
      </div>
      <div class="cr-virt-header-actions">
        <router-link
          to="/settings/monitoring-polling"
          class="cr-btn"
          data-testid="virt-monitoring-settings-link"
        >
          Monitoring &amp; polling
        </router-link>
        <router-link
          to="/settings/virtualization/new"
          class="cr-btn cr-btn-primary"
          data-testid="virt-add-platform-btn"
        >
          <ShellIcon name="plus" :size="16" />
          <span>Add a virtualization platform</span>
        </router-link>
      </div>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner
      v-if="loadError"
      :message="loadError.message"
      :code="loadError.code"
      retry-label="Retry"
      @retry="loadPage"
    />

    <ErrorBanner
      v-if="actionError"
      :message="actionError.message"
      :code="actionError.code"
      style="margin-bottom: 14px"
    />

    <div
      v-if="actionBanner"
      class="cr-banner cr-virt-action-banner"
      role="status"
      data-testid="virt-action-banner"
    >
      <ShellIcon name="check" :size="16" />
      <span>{{ actionBanner }}</span>
    </div>

    <div v-if="loading" class="cr-card">
      <LoadingState label="Loading virtualization platforms…" />
    </div>

    <div v-else-if="platforms.length === 0" class="cr-card">
      <EmptyState
        title="No virtualization platforms registered"
        description="Add a vCenter virtualization platform in read-only mode to monitor clusters, ESXi hosts, datastores, and provisioned VMs."
        icon="virtualization"
      >
        <router-link
          to="/settings/virtualization/new"
          class="cr-btn cr-btn-primary"
          data-testid="virt-empty-add-btn"
        >
          Add a virtualization platform
        </router-link>
      </EmptyState>
    </div>

    <div v-else class="cr-table-card" data-testid="virt-platforms-card">
      <div class="cr-table-toolbar">
        <div class="cr-table-search">
          <span class="cr-table-search-icon" aria-hidden="true">
            <ShellIcon name="search" :size="15" />
          </span>
          <label for="cr-virt-search-input" class="cr-sr-only">
            Search virtualization platforms
          </label>
          <input
            id="cr-virt-search-input"
            v-model="searchQuery"
            type="search"
            placeholder="Filter by name, endpoint, or site…"
            data-testid="virt-search-input"
          />
        </div>

        <div class="cr-virt-filter-group">
          <label for="cr-virt-status-filter" class="cr-virt-filter-label">Status</label>
          <select
            id="cr-virt-status-filter"
            v-model="statusFilter"
            class="cr-select cr-virt-status-select"
            data-testid="virt-status-filter"
          >
            <option value="">All statuses</option>
            <option value="ok">OK</option>
            <option value="stale">Stale</option>
            <option value="unreachable">Unreachable</option>
            <option value="auth_failed">Auth failed</option>
            <option value="not_opted_in">Not opted in</option>
            <option value="disabled">Disabled</option>
            <option value="no_data">No data</option>
          </select>
        </div>

        <span class="cr-kit-spacer" />

        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="virt-refresh-btn"
          @click="loadPage"
        >
          <ShellIcon name="refresh" :size="14" />
          <span>Refresh</span>
        </button>
      </div>

      <div class="cr-table-scroll">
        <table class="cr-table" data-testid="virt-platforms-table">
          <caption>Registered virtualization platforms</caption>
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Type</th>
              <th scope="col">Endpoint</th>
              <th scope="col">Status</th>
              <th scope="col">Last poll</th>
              <th scope="col">Hosts</th>
              <th scope="col">VMs</th>
              <th scope="col">Polling interval</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="filteredPlatforms.length === 0">
              <td colspan="9" style="text-align: center; padding: 24px">
                No virtualization platforms match the current filter.
              </td>
            </tr>
            <tr
              v-for="p in filteredPlatforms"
              :key="p.id"
              :data-testid="`virt-row-${p.id}`"
              :data-platform-name="p.name"
            >
              <td>
                <div class="cr-virt-name-cell">
                  <div class="cr-virt-name-line">
                    <strong :data-testid="`virt-row-name-${p.id}`">{{ p.name }}</strong>
                    <span
                      v-if="p.simulated"
                      class="cr-status-badge cr-tone-info"
                      :data-testid="`virt-simulated-badge-${p.id}`"
                    >
                      Simulated
                    </span>
                  </div>
                  <span class="cr-virt-sub">
                    <template v-if="p.source === 'inventory_site'">
                      Inventory site: {{ p.linked_site }}
                    </template>
                    <template v-else-if="p.linked_site">
                      Linked site: {{ p.linked_site }}
                    </template>
                    <template v-else>Monitor-only</template>
                  </span>
                </div>
              </td>

              <td :data-testid="`virt-row-type-${p.id}`">
                {{ platformKindLabel(p.kind) }}
              </td>

              <td>
                <div class="cr-virt-name-cell">
                  <code class="cr-virt-mono" :data-testid="`virt-row-endpoint-${p.id}`">{{
                    p.endpoint
                  }}</code>
                  <span v-if="p.product_version" class="cr-virt-sub">
                    v{{ p.product_version }}
                  </span>
                </div>
              </td>

              <td :data-testid="`virt-row-status-${p.id}`">
                <div class="cr-virt-status-cell">
                  <StatusBadge
                    :status="p.status"
                    :tone="platformStatusTone(p.status)"
                    :label="platformStatusLabel(p.status)"
                  />
                  <code
                    v-if="p.last_error_code"
                    class="cr-kit-code"
                    :data-testid="`virt-row-error-${p.id}`"
                  >
                    {{ p.last_error_code }}
                  </code>
                </div>
              </td>

              <td :data-testid="`virt-row-last-poll-${p.id}`">
                <div class="cr-virt-name-cell">
                  <span>{{ formatPollTime(p.last_poll_at) }}</span>
                  <span v-if="p.last_poll_duration_ms !== null" class="cr-virt-sub">
                    {{ p.last_poll_duration_ms }} ms
                  </span>
                </div>
              </td>

              <td :data-testid="`virt-row-hosts-${p.id}`">
                <div class="cr-virt-name-cell">
                  <span>{{
                    p.has_data ? `${p.connected_host_count} / ${p.host_count}` : '—'
                  }}</span>
                  <span v-if="p.has_data" class="cr-virt-sub">
                    {{ p.cluster_count }} cluster{{ p.cluster_count === 1 ? '' : 's' }}
                  </span>
                </div>
              </td>

              <td :data-testid="`virt-row-vms-${p.id}`">
                <div class="cr-virt-name-cell">
                  <span>{{
                    p.has_data ? `${p.running_vm_count} running / ${p.vm_count}` : '—'
                  }}</span>
                  <span v-if="p.has_data" class="cr-virt-sub">
                    {{ p.datastore_count }} datastore{{ p.datastore_count === 1 ? '' : 's' }}
                  </span>
                </div>
              </td>

              <td :data-testid="`virt-row-interval-${p.id}`">
                <span>{{ p.polling_interval_seconds }} s</span>
                <span v-if="p.uses_default_interval" class="cr-virt-sub"> (default)</span>
              </td>

              <td>
                <div class="cr-virt-actions-cell">
                  <div class="cr-virt-action-buttons">
                    <button
                      type="button"
                      class="cr-btn cr-btn-sm"
                      :disabled="!p.enabled || rowBusyId === p.id"
                      :aria-label="`Poll now for ${p.name}`"
                      :data-testid="`virt-poll-${p.id}`"
                      @click="onPollNow(p)"
                    >
                      Poll now
                    </button>

                    <button
                      type="button"
                      class="cr-btn cr-btn-sm"
                      :disabled="rowBusyId === p.id"
                      :aria-label="`Edit ${p.name}`"
                      :data-testid="`virt-edit-${p.id}`"
                      @click="openEditModal(p)"
                    >
                      Edit
                    </button>

                    <button
                      type="button"
                      class="cr-btn cr-btn-sm"
                      :disabled="rowBusyId === p.id"
                      :aria-label="p.enabled ? `Disable ${p.name}` : `Enable ${p.name}`"
                      :data-testid="`virt-toggle-enable-${p.id}`"
                      @click="onToggleEnable(p)"
                    >
                      {{ p.enabled ? 'Disable' : 'Enable' }}
                    </button>

                    <button
                      v-if="p.deletable"
                      type="button"
                      class="cr-btn cr-btn-sm cr-btn-danger"
                      :disabled="rowBusyId === p.id"
                      :aria-label="`Delete ${p.name}`"
                      :data-testid="`virt-delete-${p.id}`"
                      @click="openDeleteModal(p)"
                    >
                      Delete
                    </button>

                    <button
                      v-else
                      type="button"
                      class="cr-btn cr-btn-sm"
                      disabled
                      :aria-describedby="`virt-undeletable-${p.id}`"
                      :aria-label="`Delete ${p.name} (unavailable for inventory-site platform)`"
                      :data-testid="`virt-delete-${p.id}`"
                    >
                      Delete
                    </button>
                  </div>

                  <span
                    v-if="!p.deletable"
                    :id="`virt-undeletable-${p.id}`"
                    class="cr-virt-undeletable-note"
                    :data-testid="`virt-undeletable-reason-${p.id}`"
                  >
                    Surfaced from inventory site ({{ p.linked_site }}) — disable instead of deleting.
                  </span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Edit platform modal -->
    <ModalDialog
      :open="editingPlatform !== null"
      title="Edit virtualization platform"
      test-id="virt-edit-modal"
      wide
      :close-on-backdrop="!editSaving"
      @close="closeEditModal"
    >
      <form v-if="editingPlatform" class="cr-virt-edit-form" @submit.prevent="saveEdit">
        <FormField
          v-slot="field"
          label="Name"
          required
          :error="editNameIssue?.message ?? ''"
          :code="editNameIssue?.code ?? ''"
        >
          <input
            :id="field.id"
            v-model="editName"
            type="text"
            class="cr-input"
            :class="{ invalid: field.invalid }"
            maxlength="100"
            :aria-describedby="field.describedby"
            :aria-invalid="field.invalid || undefined"
            data-testid="virt-edit-name"
          />
        </FormField>

        <FormField
          v-slot="field"
          label="Linked inventory site"
          :help="
            editingPlatform.source === 'inventory_site'
              ? 'Inventory-site platforms are permanently bound to their configured site.'
              : 'Optional link to an existing site in the inventory file.'
          "
        >
          <select
            :id="field.id"
            v-model="editLinkedSite"
            class="cr-select"
            :disabled="editingPlatform.source === 'inventory_site'"
            :aria-describedby="field.describedby"
            data-testid="virt-edit-linked-site"
          >
            <option value="">None (monitor-only)</option>
            <option v-for="site in inventorySites" :key="site" :value="site">
              {{ site }}
            </option>
          </select>
        </FormField>

        <div style="margin-bottom: 10px">
          <label class="cr-checkbox-row" for="cr-virt-edit-default-interval">
            <input
              id="cr-virt-edit-default-interval"
              v-model="editUseDefaultInterval"
              type="checkbox"
              data-testid="virt-edit-use-default-interval"
            />
            <span>Use default polling interval from Settings ({{ defaultPollSeconds }} s)</span>
          </label>
        </div>

        <FormField
          v-slot="field"
          label="Polling interval (seconds)"
          required
          :help="`Between ${MIN_POLL_INTERVAL_SECONDS} and ${MAX_POLL_INTERVAL_SECONDS} seconds.`"
          :error="editIntervalIssue?.message ?? ''"
          :code="editIntervalIssue?.code ?? ''"
        >
          <input
            :id="field.id"
            v-model="editIntervalInput"
            type="number"
            class="cr-input"
            :class="{ invalid: field.invalid }"
            :disabled="editUseDefaultInterval"
            :min="MIN_POLL_INTERVAL_SECONDS"
            :max="MAX_POLL_INTERVAL_SECONDS"
            step="1"
            :aria-describedby="field.describedby"
            :aria-invalid="field.invalid || undefined"
            data-testid="virt-edit-interval"
          />
        </FormField>

        <fieldset class="cr-fieldset">
          <legend>Telemetry groups collected</legend>
          <div class="cr-virt-edit-metrics">
            <label class="cr-checkbox-row" for="cr-virt-edit-cap">
              <input
                id="cr-virt-edit-cap"
                type="checkbox"
                checked
                disabled
                data-testid="virt-edit-metric-capacity"
              />
              <span>Capacity (clusters, ESXi hosts, datastores — always on)</span>
            </label>

            <label class="cr-checkbox-row" for="cr-virt-edit-vms">
              <input
                id="cr-virt-edit-vms"
                v-model="editMetricVms"
                type="checkbox"
                data-testid="virt-edit-metric-vms"
              />
              <span>VM inventory</span>
            </label>

            <label class="cr-checkbox-row" for="cr-virt-edit-util">
              <input
                id="cr-virt-edit-util"
                v-model="editMetricUtilization"
                type="checkbox"
                data-testid="virt-edit-metric-utilization"
              />
              <span>Utilization history</span>
            </label>

            <label class="cr-checkbox-row" for="cr-virt-edit-alarms">
              <input
                id="cr-virt-edit-alarms"
                v-model="editMetricAlarms"
                type="checkbox"
                data-testid="virt-edit-metric-alarms"
              />
              <span>vCenter alarms and events</span>
            </label>
          </div>
        </fieldset>

        <FormField
          v-slot="field"
          label="Visibility"
          required
          help="Platform, cluster, host, datastore, and unmanaged-VM figures remain restricted to platform administrators."
        >
          <select
            :id="field.id"
            v-model="editVisibility"
            class="cr-select"
            :aria-describedby="field.describedby"
            data-testid="virt-edit-visibility"
          >
            <option value="platform_admins">Platform administrators only</option>
            <option value="shared">Shared with named tenants</option>
            <option value="all_tenants">All tenants (own provisioned VMs only)</option>
          </select>
        </FormField>

        <FormField
          v-if="editVisibility === 'shared'"
          v-slot="field"
          label="Shared tenants"
          required
          help="Organisation tenants permitted to view their own provisioned VMs on this platform."
          :error="editVisibilityIssue?.message ?? ''"
          :code="editVisibilityIssue?.code ?? ''"
        >
          <TagInput
            v-model="editSharedTenants"
            :suggestions="knownTenants"
            label="Shared tenants"
            :input-id="field.id"
            placeholder="Add tenant and press Enter…"
          />
        </FormField>

        <ErrorBanner
          v-if="editError"
          :message="editError.message"
          :code="editError.code"
        />
      </form>

      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="editSaving"
          data-testid="virt-edit-cancel"
          @click="closeEditModal"
        >
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="!canSaveEdit"
          data-testid="virt-edit-save"
          @click="saveEdit"
        >
          {{ editSaving ? 'Saving…' : 'Save changes' }}
        </button>
      </template>
    </ModalDialog>

    <!-- Delete confirmation modal (A4.3, T78 c6) -->
    <ModalDialog
      :open="deletingPlatform !== null"
      title="Delete virtualization platform"
      role-type="alertdialog"
      test-id="virt-delete-modal"
      :close-on-backdrop="!deleteSaving"
      @close="closeDeleteModal"
    >
      <div v-if="deletingPlatform" class="cr-virt-delete-body">
        <p style="margin: 0">
          Remove
          <strong>{{ deletingPlatform.name }}</strong>
          (<code class="cr-virt-mono">{{ deletingPlatform.endpoint }}</code>) from virtualization
          monitoring?
        </p>

        <p class="cr-virt-delete-guarantee" data-testid="virt-delete-readonly-statement">
          Only this virtualization platform's own monitoring records, snapshots, and utilization
          history are removed from the cyber range. The vCenter is not touched.
        </p>

        <ErrorBanner
          v-if="deleteError"
          :message="deleteError.message"
          :code="deleteError.code"
        />
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="deleteSaving"
          data-testid="virt-delete-cancel"
          @click="closeDeleteModal"
        >
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-danger"
          :disabled="deleteSaving"
          data-testid="virt-delete-confirm"
          @click="confirmDeletePlatform"
        >
          {{ deleteSaving ? 'Deleting…' : 'Delete platform' }}
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-virt-header-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.cr-virt-action-banner {
  margin-bottom: 16px;
  background: var(--cr-success-bg);
  color: var(--cr-success-ink);
  border-color: var(--cr-success-border);
  align-items: center;
}
.cr-virt-filter-group {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.cr-virt-filter-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}
.cr-virt-status-select {
  width: auto;
  min-width: 155px;
  padding: 6px 10px;
  font-size: 13px;
}
.cr-virt-name-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.cr-virt-name-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.cr-virt-sub {
  font-size: 12px;
  color: var(--cr-ink-muted);
}
.cr-virt-mono {
  font-family: var(--cr-mono);
  font-size: 12px;
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}
.cr-virt-status-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.cr-virt-actions-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-virt-action-buttons {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.cr-virt-undeletable-note {
  font-size: 11.5px;
  color: var(--cr-ink-muted);
  max-width: 280px;
  line-height: 1.35;
}
.cr-virt-edit-metrics {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-bottom: 8px;
}
.cr-virt-delete-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.cr-virt-delete-guarantee {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-info-border);
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  font-weight: 600;
  font-size: 13px;
  line-height: 1.45;
}
</style>
