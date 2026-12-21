<script setup lang="ts">
import { computed, useId } from 'vue'
import { RouterLink } from 'vue-router'
import {
  EmptyState,
  LoadingState,
  ShellIcon,
  StatusBadge,
  ariaSortFor,
  nextSortToken,
  parseSortToken,
  type BadgeTone,
} from '../../../shell'
import {
  formatCount,
  formatMemoryMb,
  formatPowerStateLabel,
  formatRunningTime,
  formatStorageBytes,
} from '../formatters'
import type {
  ManagedFilter,
  ProvisionedVmsRollupView,
  VmPowerState,
  VmView,
} from '../types'

const props = withDefaults(
  defineProps<{
    rollup: ProvisionedVmsRollupView | null
    items: readonly VmView[]
    total: number
    limit?: number
    offset?: number
    sort?: string
    search?: string
    includeInactive?: boolean
    powerState?: VmPowerState | ''
    managedFilter?: ManagedFilter
    selectedPlatformId?: string
    platforms?: readonly { id: string; name: string; simulated?: boolean }[]
    isPlatformAdmin?: boolean
    simulated?: boolean
    loading?: boolean
    exportingCsv?: boolean
    mode?: 'full' | 'compact'
    viewAllTo?: string
  }>(),
  {
    limit: 25,
    offset: 0,
    sort: '-running_seconds',
    search: '',
    includeInactive: false,
    powerState: '',
    managedFilter: 'all',
    selectedPlatformId: '',
    platforms: () => [],
    isPlatformAdmin: false,
    simulated: false,
    loading: false,
    exportingCsv: false,
    mode: 'full',
    viewAllTo: '/virtualization',
  },
)

const emit = defineEmits<{
  'update:search': [q: string]
  'update:includeInactive': [val: boolean]
  'update:powerState': [val: VmPowerState | '']
  'update:managedFilter': [val: ManagedFilter]
  'update:selectedPlatformId': [val: string]
  'update:sort': [sort: string]
  page: [offset: number, limit: number]
  'export-csv': []
}>()

const headingId = `cr-virt-vms-h-${useId()}`
const searchId = `cr-virt-vms-q-${useId()}`
const powerId = `cr-virt-vms-pow-${useId()}`
const platformSelectId = `cr-virt-vms-plat-${useId()}`
const managedId = `cr-virt-vms-mgd-${useId()}`
const pageSizeId = `cr-virt-vms-ps-${useId()}`

const anySimulated = computed(
  () => props.simulated || props.items.some((v) => v.simulated),
)

const hasPrev = computed(() => props.offset > 0)
const hasNext = computed(() => props.offset + props.limit < props.total)

function powerTone(state: string): BadgeTone {
  if (state === 'powered_on') return 'success'
  if (state === 'suspended') return 'warning'
  if (state === 'unknown') return 'danger'
  return 'neutral'
}

function sortIconFor(key: string): string {
  const parsed = parseSortToken(props.sort)
  if (!parsed || parsed.key !== key) return 'sort'
  return parsed.direction === 'asc' ? 'sort-asc' : 'sort-desc'
}

function toggleSort(field: string) {
  emit('update:sort', nextSortToken(props.sort, field))
}
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-vms-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="vm" :size="17" />
        <h2 :id="headingId" class="cr-virt-panel-title">Provisioned VMs</h2>
        <StatusBadge
          v-if="anySimulated"
          status="info"
          tone="info"
          label="Simulated"
          :dot="false"
          data-testid="virt-vms-simulated-badge"
        />
      </div>

      <div class="cr-virt-head-actions">
        <button
          type="button"
          role="switch"
          class="cr-virt-switch-btn"
          :aria-checked="includeInactive"
          data-testid="vms-include-inactive-toggle"
          @click="emit('update:includeInactive', !includeInactive)"
        >
          <span class="cr-virt-switch-track" :class="{ 'is-on': includeInactive }" aria-hidden="true">
            <span class="cr-virt-switch-thumb" />
          </span>
          <span>Include powered-off &amp; suspended</span>
        </button>

        <RouterLink
          v-if="mode === 'compact'"
          :to="viewAllTo"
          class="cr-btn cr-btn-sm"
          data-testid="vms-view-all-link"
        >
          View all →
        </RouterLink>

        <button
          v-if="mode === 'full'"
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="exportingCsv || total === 0"
          data-testid="vms-export-csv-btn"
          @click="emit('export-csv')"
        >
          <span>{{ exportingCsv ? 'Exporting…' : 'Export CSV' }}</span>
        </button>
      </div>
    </div>

    <!-- Header line totaling running VMs, vCPUs, memory, and storage (A4.5) -->
    <div v-if="rollup" class="cr-virt-vms-rollup" data-testid="vms-rollup-header">
      <span data-testid="vms-rollup-running">
        <strong>{{ formatCount(rollup.running_vm_count) }}</strong> running provisioned
        {{ rollup.running_vm_count === 1 ? 'VM' : 'VMs' }}
        <template v-if="rollup.powered_off_vm_count > 0 || rollup.suspended_vm_count > 0">
          ({{ formatCount(rollup.powered_off_vm_count) }} off ·
          {{ formatCount(rollup.suspended_vm_count) }} suspended)
        </template>
      </span>
      <span data-testid="vms-rollup-vcpu">
        <strong>{{ formatCount(rollup.running_vcpu) }}</strong> vCPU
      </span>
      <span data-testid="vms-rollup-memory">
        <strong>{{ formatMemoryMb(rollup.running_memory_mb) }}</strong> RAM
      </span>
      <span data-testid="vms-rollup-storage">
        <strong>{{ formatStorageBytes(rollup.running_storage_used_bytes) }}</strong> used /
        {{ formatStorageBytes(rollup.running_storage_provisioned_bytes) }} provisioned
      </span>
    </div>

    <!-- Full table search & filter toolbar (c4) -->
    <div v-if="mode === 'full'" class="cr-virt-vms-toolbar">
      <div class="cr-virt-search-wrap" style="min-width: 240px; flex: 1; max-width: 340px">
        <label :for="searchId" class="cr-sr-only">Search virtual machines</label>
        <span class="cr-virt-search-icon" aria-hidden="true">
          <ShellIcon name="search" :size="14" />
        </span>
        <input
          :id="searchId"
          type="search"
          class="cr-input cr-virt-search-input"
          :value="search"
          placeholder="Search VM, folder, host, cluster, instance…"
          data-testid="vms-search-input"
          @input="emit('update:search', ($event.target as HTMLInputElement).value)"
        />
      </div>

      <div class="cr-virt-inline-field">
        <label :for="powerId">Power state</label>
        <select
          :id="powerId"
          class="cr-select cr-virt-select"
          :value="powerState"
          data-testid="vms-power-filter"
          @change="
            emit(
              'update:powerState',
              ($event.target as HTMLSelectElement).value as VmPowerState | '',
            )
          "
        >
          <option value="">{{ includeInactive ? 'All power states' : 'Running only' }}</option>
          <option value="powered_on">Running</option>
          <option value="powered_off">Powered off</option>
          <option value="suspended">Suspended</option>
        </select>
      </div>

      <div v-if="isPlatformAdmin && platforms.length > 0" class="cr-virt-inline-field">
        <label :for="platformSelectId">Platform</label>
        <select
          :id="platformSelectId"
          class="cr-select cr-virt-select"
          :value="selectedPlatformId"
          data-testid="vms-platform-filter"
          @change="emit('update:selectedPlatformId', ($event.target as HTMLSelectElement).value)"
        >
          <option value="">All platforms</option>
          <option v-for="p in platforms" :key="p.id" :value="p.id">
            {{ p.name }}{{ p.simulated ? ' (Simulated)' : '' }}
          </option>
        </select>
      </div>

      <div v-if="isPlatformAdmin" class="cr-virt-inline-field">
        <label :for="managedId">Ownership</label>
        <select
          :id="managedId"
          class="cr-select cr-virt-select"
          :value="managedFilter"
          data-testid="vms-managed-filter"
          @change="
            emit(
              'update:managedFilter',
              ($event.target as HTMLSelectElement).value as ManagedFilter,
            )
          "
        >
          <option value="all">Provisioned &amp; unmanaged</option>
          <option value="managed">Provisioned only</option>
          <option value="unmanaged">Unmanaged only</option>
        </select>
      </div>
    </div>

    <LoadingState v-if="loading && items.length === 0" label="Loading virtual machines…" />

    <EmptyState
      v-else-if="items.length === 0"
      title="No virtual machines match the current filter"
      :description="
        includeInactive
          ? 'Adjust your search, power state, or platform filter to inspect matching virtual machines.'
          : 'Only running VMs are displayed by default. Enable “Include powered-off & suspended” to inspect inactive VMs.'
      "
      icon="vm"
    />

    <div
      v-else
      class="cr-table-scroll"
      tabindex="0"
      role="region"
      aria-label="Provisioned virtual machines table"
    >
      <table class="cr-table" data-testid="vms-table">
        <caption>Virtual machines on monitored platforms</caption>
        <thead>
          <tr>
            <th scope="col" :aria-sort="ariaSortFor(sort, 'name', mode === 'full')">
              <button
                v-if="mode === 'full'"
                type="button"
                class="cr-sort-btn"
                data-testid="vms-sort-name"
                @click="toggleSort('name')"
              >
                <span>VM</span>
                <ShellIcon :name="sortIconFor('name')" :size="13" />
              </button>
              <span v-else>VM</span>
            </th>
            <th scope="col">Instance</th>
            <th v-if="isPlatformAdmin" scope="col">Tenant</th>
            <th scope="col">Platform</th>
            <th scope="col">Folder</th>
            <th v-if="mode === 'full'" scope="col">Host</th>
            <th v-if="mode === 'full'" scope="col">Cluster</th>
            <th
              scope="col"
              style="text-align: right"
              :aria-sort="ariaSortFor(sort, 'vcpu', mode === 'full')"
            >
              <button
                v-if="mode === 'full'"
                type="button"
                class="cr-sort-btn"
                data-testid="vms-sort-vcpu"
                @click="toggleSort('vcpu')"
              >
                <span>vCPU</span>
                <ShellIcon :name="sortIconFor('vcpu')" :size="13" />
              </button>
              <span v-else>vCPU</span>
            </th>
            <th
              scope="col"
              style="text-align: right"
              :aria-sort="ariaSortFor(sort, 'memory_mb', mode === 'full')"
            >
              <button
                v-if="mode === 'full'"
                type="button"
                class="cr-sort-btn"
                data-testid="vms-sort-memory_mb"
                @click="toggleSort('memory_mb')"
              >
                <span>RAM</span>
                <ShellIcon :name="sortIconFor('memory_mb')" :size="13" />
              </button>
              <span v-else>RAM</span>
            </th>
            <th
              scope="col"
              style="text-align: right"
              :aria-sort="ariaSortFor(sort, 'storage_used_bytes', mode === 'full')"
            >
              <button
                v-if="mode === 'full'"
                type="button"
                class="cr-sort-btn"
                data-testid="vms-sort-storage_used_bytes"
                @click="toggleSort('storage_used_bytes')"
              >
                <span>Storage</span>
                <ShellIcon :name="sortIconFor('storage_used_bytes')" :size="13" />
              </button>
              <span v-else>Storage</span>
            </th>
            <th
              scope="col"
              style="text-align: right"
              :aria-sort="ariaSortFor(sort, 'running_seconds', mode === 'full')"
            >
              <button
                v-if="mode === 'full'"
                type="button"
                class="cr-sort-btn"
                data-testid="vms-sort-running_seconds"
                @click="toggleSort('running_seconds')"
              >
                <span>Running time</span>
                <ShellIcon :name="sortIconFor('running_seconds')" :size="13" />
              </button>
              <span v-else>Running time</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in items"
            :key="`${row.platform_id}:${row.moid}`"
            :class="{ 'cr-virt-unmanaged-row': !row.managed }"
            :data-testid="`vm-row-${row.name}`"
          >
            <td>
              <div class="cr-virt-vm-cell">
                <strong>{{ row.name }}</strong>
                <div class="cr-virt-vm-badges">
                  <StatusBadge
                    :status="row.power_state"
                    :tone="powerTone(row.power_state)"
                    :label="formatPowerStateLabel(row.power_state)"
                  />
                  <StatusBadge
                    v-if="isPlatformAdmin && !row.managed"
                    status="warning"
                    tone="warning"
                    label="Unmanaged"
                    :dot="false"
                    :data-testid="`vm-unmanaged-badge-${row.name}`"
                  />
                </div>
              </div>
            </td>
            <td>
              <RouterLink
                v-if="row.managed && row.instance_id"
                :to="`/instances/${encodeURIComponent(row.instance_id)}`"
                class="cr-virt-link"
                :data-testid="`vm-instance-link-${row.name}`"
              >
                {{ row.instance_title || row.instance_id }}
              </RouterLink>
              <span v-else class="cr-virt-subtle-note" title="Read-only unmanaged VM">
                Unmanaged (read-only)
              </span>
            </td>
            <td v-if="isPlatformAdmin" :data-testid="`vm-tenant-${row.name}`">
              {{ row.tenant || '—' }}
            </td>
            <td>
              <div class="cr-virt-vm-badges">
                <span>{{ row.platform_name }}</span>
                <StatusBadge
                  v-if="row.simulated"
                  status="info"
                  tone="info"
                  label="Simulated"
                  :dot="false"
                />
              </div>
            </td>
            <td>
              <code class="cr-virt-folder">{{ row.folder_path }}</code>
            </td>
            <td v-if="mode === 'full'">
              <span class="cr-virt-mono">{{ row.host || '—' }}</span>
            </td>
            <td v-if="mode === 'full'">
              {{ row.cluster || 'Standalone' }}
            </td>
            <td style="text-align: right">{{ formatCount(row.vcpu) }}</td>
            <td style="text-align: right">{{ formatMemoryMb(row.memory_mb) }}</td>
            <td style="text-align: right; white-space: nowrap">
              {{ formatStorageBytes(row.storage_used_bytes) }} /
              {{ formatStorageBytes(row.storage_provisioned_bytes) }}
            </td>
            <td style="text-align: right; white-space: nowrap">
              {{ formatRunningTime(row.running_seconds, row.power_state) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="mode === 'full'" class="cr-virt-table-footer" data-testid="vms-pagination">
      <span data-testid="vms-showing-summary">
        <template v-if="total === 0 || items.length === 0">Showing 0 of 0 VMs</template>
        <template v-else>
          Showing {{ formatCount(offset + 1) }}–{{
            formatCount(Math.min(total, offset + items.length))
          }}
          of {{ formatCount(total) }} VMs
        </template>
      </span>
      <div class="cr-pagination-controls">
        <label :for="pageSizeId" class="cr-virt-pagesize-label">
          <span>Rows</span>
          <select
            :id="pageSizeId"
            class="cr-select cr-virt-select"
            :value="limit"
            data-testid="vms-page-size"
            @change="emit('page', 0, Number(($event.target as HTMLSelectElement).value) || 25)"
          >
            <option :value="10">10</option>
            <option :value="25">25</option>
            <option :value="50">50</option>
            <option :value="100">100</option>
          </select>
        </label>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="!hasPrev"
          data-testid="vms-prev-page"
          @click="emit('page', Math.max(0, offset - limit), limit)"
        >
          <ShellIcon name="chevron-left" :size="14" />
          <span>Previous</span>
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="!hasNext"
          data-testid="vms-next-page"
          @click="emit('page', offset + limit, limit)"
        >
          <span>Next</span>
          <ShellIcon name="chevron-right" :size="14" />
        </button>
      </div>
    </div>
  </section>
</template>
