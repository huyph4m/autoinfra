<script setup lang="ts">
import { ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  DataTable,
  SlideDrawer,
  StatusBadge,
  type DataTableColumn,
} from '../../../shell'
import {
  formatCount,
  formatUtcTimestamp,
  formatWindowSeconds,
} from '../formatters'
import type { ActiveUserView, ActiveUsersSummaryView } from '../types'

const props = defineProps<{
  open: boolean
  activeUsers: ActiveUsersSummaryView
}>()

const emit = defineEmits<{
  close: []
}>()

const search = ref('')
const sort = ref('-last_activity_at')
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

const columns: DataTableColumn<ActiveUserView>[] = [
  { key: 'login', label: 'Login', sortable: true },
  { key: 'display_name', label: 'Display Name', sortable: true },
  {
    key: 'tenants',
    label: 'Tenants',
    sortable: true,
    accessor: (r) => r.tenants.join(', '),
  },
  { key: 'last_activity_at', label: 'Last Activity', sortable: true },
  { key: 'last_sign_in_at', label: 'Last Sign-In', sortable: true },
]
</script>

<template>
  <SlideDrawer
    :open="props.open"
    title="Active Users"
    :subtitle="`${formatCount(props.activeUsers.total)} active within the last ${formatWindowSeconds(props.activeUsers.window_seconds)}`"
    test-id="active-users-drawer"
    @close="emit('close')"
  >
    <DataTable
      :columns="columns"
      :items="props.activeUsers.items"
      :search="search"
      :sort="sort"
      :limit="limit"
      :offset="offset"
      client-side
      searchable
      search-placeholder="Filter active users by login, display name, or tenant…"
      empty-title="No active users in window"
      empty-description="Users who interact with the platform within the configured window appear here."
      caption="Active users table"
      @update:search="search = $event"
      @update:sort="sort = $event"
      @update:limit="limit = $event"
      @update:offset="offset = $event"
    >
      <template #cell-login="{ row }">
        <code class="cr-dash-code">{{ row.login }}</code>
      </template>

      <template #cell-tenants="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px">
          <StatusBadge
            v-for="ten in row.tenants"
            :key="ten"
            status="neutral"
            tone="neutral"
            :label="ten"
            :dot="false"
          />
        </div>
      </template>

      <template #cell-last_activity_at="{ row }">
        <span class="cr-dash-ts">{{ formatUtcTimestamp(row.last_activity_at) }}</span>
      </template>

      <template #cell-last_sign_in_at="{ row }">
        <span class="cr-dash-ts">{{ formatUtcTimestamp(row.last_sign_in_at) }}</span>
      </template>
    </DataTable>

    <template #footer>
      <RouterLink to="/admin/users" class="cr-btn" @click="emit('close')">
        Open User Administration →
      </RouterLink>
      <button type="button" class="cr-btn cr-btn-primary" @click="emit('close')">
        Done
      </button>
    </template>
  </SlideDrawer>
</template>
