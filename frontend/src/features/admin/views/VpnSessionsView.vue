<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  usePolling,
  useToasts,
} from '../../../shell'
import { adminApi } from '../api'
import AdminSubnav from '../components/AdminSubnav.vue'
import type { VpnSessionView } from '../types'
import { formatBytes, formatTimestamp } from '../utils'

const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const connectedFilterId = `cr-vpn-conn-${useId()}`
const instanceFilterId = `cr-vpn-inst-${useId()}`

const search = ref('')
const connectedFilter = ref('')
const instanceFilter = ref('')
const sort = ref('user')
const limit = ref(25)
const offset = ref(0)

const sessions = ref<VpnSessionView[]>([])
const total = ref(0)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)
const liveEnabled = ref(true)

const canRevoke = computed(() => auth.hasPermission('vpn.session.revoke'))

const gatewayUnreadable = computed(
  () => sessions.value.length > 0 && sessions.value.some((s) => !s.gateway_readable),
)

const columns: DataTableColumn<VpnSessionView>[] = [
  { key: 'user', label: 'User', sortable: true },
  { key: 'instance_id', label: 'Instance / Reservation', sortable: true },
  { key: 'connected', label: 'Peer Status', sortable: true },
  { key: 'connected_since', label: 'Connected Since', sortable: true },
  { key: 'last_seen', label: 'Last Seen', sortable: true },
  { key: 'rx_bytes', label: 'Traffic (RX / TX)' },
  { key: 'expires_at', label: 'Grant Expires', sortable: true },
]

async function fetchSessions() {
  const connParam =
    connectedFilter.value === 'true'
      ? true
      : connectedFilter.value === 'false'
        ? false
        : undefined
  const res = await adminApi.listVpnSessions({
    q: search.value || undefined,
    instance_id: instanceFilter.value.trim() || undefined,
    connected: connParam,
    sort: sort.value || undefined,
    limit: limit.value,
    offset: offset.value,
  })
  sessions.value = res.items
  total.value = res.total
  return res
}

const poller = usePolling({
  fetcher: fetchSessions,
  intervalMs: 4000,
  immediate: false,
})

function toggleLive() {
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

async function onRevokeSession(session: VpnSessionView) {
  actionError.value = null
  const decision = await confirm({
    title: `Revoke VPN session for "${session.user}"?`,
    message: `Revoking session ${session.id} on ${session.instance_id} removes the WireGuard peer at the gateway before revoking the access grant and credentials (Invariant 7).`,
    confirmLabel: 'Revoke VPN session',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Revocation reason',
    reasonPlaceholder: 'e.g. Lab exercise completed or operator disconnect',
  })
  if (!decision.confirmed) return

  try {
    await adminApi.revokeVpnSession(session.id, decision.reason)
    sessions.value = sessions.value.filter((s) => s.id !== session.id)
    total.value = Math.max(0, total.value - 1)
    toasts.success(`Revoked VPN session ${session.id} for ${session.user}.`)
    await poller.refresh()
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'vpn_revoke_failed', message: err instanceof Error ? err.message : String(err) }
  }
}
</script>

<template>
  <section data-testid="admin-vpn-view">
    <AdminSubnav />

    <header class="cr-page-header">
      <div>
        <h1>Live VPN Sessions</h1>
        <p>
          Tenant-wide WireGuard / VPN peer handshakes across active scenario instances, with
          single-session peer-first revocation.
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 8px">
        <StatusBadge
          :status="liveEnabled ? 'healthy' : 'neutral'"
          :label="liveEnabled ? 'Live polling (4s)' : 'Polling paused'"
        />
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="vpn-toggle-live-btn"
          @click="toggleLive"
        >
          {{ liveEnabled ? 'Pause Live' : 'Resume Live' }}
        </button>
        <button
          type="button"
          class="cr-btn"
          :disabled="poller.loading.value"
          data-testid="vpn-refresh-btn"
          @click="poller.refresh()"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>
    </header>

    <div
      v-if="gatewayUnreadable"
      class="cr-banner cr-banner-warning"
      style="margin-bottom: 14px"
      role="status"
      data-testid="vpn-gateway-unreadable-banner"
    >
      <ShellIcon name="warning" :size="18" />
      <span>
        VPN gateway telemetry could not be read on the latest check; peer connection status is
        shown fail-closed as disconnected until telemetry resumes.
      </span>
    </div>

    <ErrorBanner
      v-if="actionError"
      :error="actionError"
      dismissible
      style="margin-bottom: 14px"
      @dismiss="actionError = null"
    />

    <DataTable
      :columns="columns"
      :items="sessions"
      :total="total"
      :limit="limit"
      :offset="offset"
      :sort="sort"
      :search="search"
      :loading="poller.loading.value"
      :error="poller.error.value"
      search-placeholder="Search user or instance ID…"
      caption="Tenant VPN sessions"
      empty-title="No active VPN sessions"
      empty-description="No VPN access grants are currently active across this tenant's instances."
      @update:search="(q) => { search = q; offset = 0; poller.refresh() }"
      @update:sort="(s) => { sort = s; offset = 0; poller.refresh() }"
      @update:limit="(l) => { limit = l; offset = 0; poller.refresh() }"
      @update:offset="(o) => { offset = o; poller.refresh() }"
      @retry="poller.refresh()"
    >
      <template #filters>
        <label :for="connectedFilterId" class="cr-inline-filter-label">
          <span>Handshake</span>
          <select
            :id="connectedFilterId"
            v-model="connectedFilter"
            class="cr-select cr-select-compact"
            data-testid="vpn-connected-filter"
            @change="() => { offset = 0; poller.refresh() }"
          >
            <option value="">All sessions</option>
            <option value="true">Connected</option>
            <option value="false">Idle / Not connected</option>
          </select>
        </label>

        <label :for="instanceFilterId" class="cr-inline-filter-label">
          <span>Instance</span>
          <input
            :id="instanceFilterId"
            v-model="instanceFilter"
            type="text"
            class="cr-input cr-select-compact"
            style="width: 150px"
            placeholder="ins_ / res_"
            data-testid="vpn-instance-filter"
            @change="() => { offset = 0; poller.refresh() }"
          />
        </label>
      </template>

      <template #cell-user="{ row }">
        <div style="display: flex; flex-direction: column; gap: 2px">
          <strong :data-testid="`vpn-user-${row.id}`">{{ row.user }}</strong>
          <span v-if="row.remote_endpoint" style="font-size: 11.5px; color: var(--cr-ink-muted)">
            Endpoint: {{ row.remote_endpoint }}
          </span>
        </div>
      </template>

      <template #cell-instance_id="{ row }">
        <code class="cr-format-tag" :data-testid="`vpn-instance-${row.id}`">
          {{ row.instance_id }}
        </code>
      </template>

      <template #cell-connected="{ row }">
        <StatusBadge
          :status="row.connected ? 'connected' : 'neutral'"
          :label="row.connected ? 'Connected' : 'Idle'"
          :data-testid="`vpn-status-${row.id}`"
        />
      </template>

      <template #cell-connected_since="{ row }">
        <span style="font-size: 12.5px">{{ formatTimestamp(row.connected_since) }}</span>
      </template>

      <template #cell-last_seen="{ row }">
        <span style="font-size: 12.5px">{{ formatTimestamp(row.last_seen) }}</span>
      </template>

      <template #cell-rx_bytes="{ row }">
        <span style="font-size: 12px; color: var(--cr-ink-secondary)">
          {{ formatBytes(row.rx_bytes) }} / {{ formatBytes(row.tx_bytes) }}
        </span>
      </template>

      <template #cell-expires_at="{ row }">
        <span style="font-size: 12.5px">{{ formatTimestamp(row.expires_at) }}</span>
      </template>

      <template #row-actions="{ row }">
        <button
          v-if="canRevoke"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          :data-testid="`vpn-revoke-btn-${row.id}`"
          @click="onRevokeSession(row)"
        >
          Revoke
        </button>
      </template>
    </DataTable>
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
