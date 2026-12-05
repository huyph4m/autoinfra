<script setup lang="ts">
import { ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  DataTable,
  SlideDrawer,
  StatusBadge,
  type DataTableColumn,
} from '../../../shell'
import { formatCount, formatUtcTimestamp } from '../formatters'
import type { DashboardVpnSessionView, VpnSummaryView } from '../types'

const props = defineProps<{
  open: boolean
  vpn: VpnSummaryView
}>()

const emit = defineEmits<{
  close: []
}>()

const search = ref('')
const sort = ref('user')
const limit = ref(10)
const offset = ref(0)

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      search.value = ''
      offset.value = 0
    }
  },
)

const columns: DataTableColumn<DashboardVpnSessionView>[] = [
  { key: 'user', label: 'User', sortable: true },
  { key: 'instance_id', label: 'Instance', sortable: true },
  {
    key: 'connected',
    label: 'Connection',
    sortable: true,
    accessor: (r) => (r.connected ? 'connected' : 'disconnected'),
  },
  { key: 'connected_since', label: 'Connected Since', sortable: true },
  { key: 'last_seen', label: 'Last Seen', sortable: true },
  { key: 'expires_at', label: 'Expires At', sortable: true },
  { key: 'tenant', label: 'Tenant', sortable: true },
]
</script>

<template>
  <SlideDrawer
    :open="props.open"
    title="Active VPN Connections"
    :subtitle="`${formatCount(props.vpn.connected)} connected of ${formatCount(props.vpn.total)} total sessions`"
    test-id="vpn-sessions-drawer"
    @close="emit('close')"
  >
    <div
      v-if="!props.vpn.gateway_readable"
      class="cr-banner cr-banner-warning"
      style="margin-bottom: 14px"
      data-testid="vpn-gateway-stale-banner"
    >
      Gateway handshake telemetry is currently degraded; session state reflects last known check.
    </div>

    <DataTable
      :columns="columns"
      :items="props.vpn.items"
      :search="search"
      :sort="sort"
      :limit="limit"
      :offset="offset"
      client-side
      searchable
      search-placeholder="Filter VPN sessions by user, instance, or tenant…"
      empty-title="No active VPN sessions"
      empty-description="Provisioned access grants and live WireGuard handshakes appear here."
      caption="VPN sessions table"
      @update:search="search = $event"
      @update:sort="sort = $event"
      @update:limit="limit = $event"
      @update:offset="offset = $event"
    >
      <template #cell-instance_id="{ row }">
        <RouterLink
          :to="`/instances/${encodeURIComponent(row.instance_id)}`"
          class="cr-dash-mono-link"
          :data-testid="`vpn-row-instance-${row.id}`"
          @click="emit('close')"
        >
          {{ row.instance_id }}
        </RouterLink>
      </template>

      <template #cell-connected="{ row }">
        <StatusBadge
          :status="row.connected ? 'active' : 'neutral'"
          :tone="row.connected ? 'success' : 'neutral'"
          :label="row.connected ? 'Connected' : 'Idle'"
          :dot="true"
        />
      </template>

      <template #cell-connected_since="{ row }">
        <span class="cr-dash-ts">{{ formatUtcTimestamp(row.connected_since) }}</span>
      </template>

      <template #cell-last_seen="{ row }">
        <span class="cr-dash-ts">{{ formatUtcTimestamp(row.last_seen) }}</span>
      </template>

      <template #cell-expires_at="{ row }">
        <span class="cr-dash-ts">{{ formatUtcTimestamp(row.expires_at) }}</span>
      </template>
    </DataTable>

    <template #footer>
      <RouterLink to="/admin/vpn" class="cr-btn" @click="emit('close')">
        Open VPN Administration →
      </RouterLink>
      <button type="button" class="cr-btn cr-btn-primary" @click="emit('close')">
        Done
      </button>
    </template>
  </SlideDrawer>
</template>
