<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { RouterLink } from 'vue-router'
import {
  type BadgeTone,
  EmptyState,
  ShellIcon,
  StatusBadge,
} from '../../../shell'
import {
  buildVirtualizationViewAllHref,
  formatCount,
  formatDurationSeconds,
  formatMemoryMb,
  formatStorageBytes,
  sortAndFilterProvisionedVms,
} from '../formatters'
import type {
  ProvisionedVmsSummaryView,
  VirtualizationWidgetStatus,
} from '../types'

const props = withDefaults(
  defineProps<{
    vms: ProvisionedVmsSummaryView
    isPlatformAdmin: boolean
    selectedTenant?: string
  }>(),
  {
    selectedTenant: '',
  },
)

const switchLabelId = `cr-dash-prov-vms-switch-${useId()}`
const includeInactive = ref(false)

const visibleRows = computed(() =>
  sortAndFilterProvisionedVms(props.vms.items, includeInactive.value),
)

const inactiveCount = computed(
  () => (props.vms.powered_off ?? 0) + (props.vms.suspended ?? 0),
)

const viewAllHref = computed(() =>
  buildVirtualizationViewAllHref({
    tenantFilter: props.isPlatformAdmin ? props.selectedTenant : undefined,
    includeInactive: includeInactive.value,
  }),
)

function widgetStatusMeta(status: VirtualizationWidgetStatus): {
  tone: BadgeTone
  label: string
} {
  switch (status) {
    case 'ok':
      return { tone: 'success', label: 'OK' }
    case 'stale':
      return { tone: 'warning', label: 'Stale' }
    case 'monitoring_off':
      return { tone: 'warning', label: 'Monitoring off' }
    case 'no_platforms':
      return { tone: 'neutral', label: 'No platforms' }
    case 'no_data':
    default:
      return { tone: 'neutral', label: 'No data' }
  }
}

function powerStateMeta(powerState: string): {
  tone: BadgeTone
  label: string
} {
  const norm = powerState.trim().toLowerCase()
  if (norm === 'powered_on') return { tone: 'success', label: 'Running' }
  if (norm === 'suspended') return { tone: 'warning', label: 'Suspended' }
  if (norm === 'powered_off') return { tone: 'neutral', label: 'Powered off' }
  return { tone: 'neutral', label: powerState }
}
</script>

<template>
  <section
    v-if="vms.may_view"
    class="cr-card cr-dash-section"
    aria-labelledby="cr-dash-prov-vms-heading"
    data-testid="provisioned-vms-widget"
  >
    <div class="cr-dash-section-head">
      <div>
        <div class="cr-dash-virt-title-group">
          <h2 id="cr-dash-prov-vms-heading" class="cr-dash-section-title">
            Provisioned VMs
          </h2>
          <StatusBadge
            v-if="vms.status !== 'ok'"
            :status="vms.status"
            :tone="widgetStatusMeta(vms.status).tone"
            :label="widgetStatusMeta(vms.status).label"
            data-testid="prov-vms-status"
          />
        </div>

        <!-- Live totals for running VMs in view (only when has_data=true; never zeros before poll) -->
        <div
          v-if="vms.has_data"
          class="cr-dash-prov-totals"
          data-testid="prov-vms-totals"
        >
          <span class="cr-dash-stat-chip" data-testid="prov-vms-running-count">
            {{ formatCount(vms.running) }} running
          </span>
          <span class="cr-dash-stat-chip" data-testid="prov-vms-running-vcpu">
            {{ formatCount(vms.running_vcpu) }} vCPU
          </span>
          <span class="cr-dash-stat-chip" data-testid="prov-vms-running-ram">
            {{ formatMemoryMb(vms.running_memory_mb) }} RAM
          </span>
          <span class="cr-dash-stat-chip" data-testid="prov-vms-running-storage">
            {{ formatStorageBytes(vms.running_storage_used_bytes) }} /
            {{ formatStorageBytes(vms.running_storage_provisioned_bytes) }} storage
          </span>
        </div>
        <p v-else class="cr-dash-section-desc">
          Reservation-tagged cyber range virtual machines across monitored platforms.
        </p>
      </div>

      <div class="cr-dash-head-actions">
        <div class="cr-dash-switch-wrap">
          <span :id="switchLabelId" class="cr-dash-switch-label">
            Include powered-off / suspended VMs
          </span>
          <button
            type="button"
            role="switch"
            class="cr-dash-switch"
            :class="{ 'is-on': includeInactive }"
            :aria-checked="includeInactive"
            :aria-labelledby="switchLabelId"
            data-testid="prov-vms-include-inactive-switch"
            @click="includeInactive = !includeInactive"
          >
            <span class="cr-dash-switch-track" aria-hidden="true">
              <span class="cr-dash-switch-thumb" />
            </span>
          </button>
        </div>

        <RouterLink
          :to="viewAllHref"
          class="cr-btn cr-btn-sm"
          data-testid="prov-vms-view-all"
        >
          View all →
        </RouterLink>
      </div>
    </div>

    <!-- Explicit monitoring_off state with link to /settings/monitoring-polling (T80 c6) -->
    <div
      v-if="vms.status === 'monitoring_off' || !vms.monitoring_enabled"
      class="cr-dash-virt-notice cr-dash-virt-notice-warning"
      data-testid="prov-vms-monitoring-off"
    >
      <ShellIcon name="warning" :size="17" />
      <div class="cr-dash-virt-notice-body">
        <strong>
          {{
            !vms.monitoring_enabled
              ? 'Virtualization monitoring is switched off'
              : 'All visible virtualization platforms are disabled'
          }}
        </strong>
        <span>
          Automatic background polling is paused.
          <RouterLink
            to="/settings/monitoring-polling"
            class="cr-dash-item-link"
            data-testid="prov-vms-monitoring-settings-link"
          >
            Configure monitoring &amp; polling
          </RouterLink>
        </span>
      </div>
    </div>

    <!-- Explicit stale notice (T80 c6) -->
    <div
      v-if="vms.status === 'stale'"
      class="cr-dash-virt-notice cr-dash-virt-notice-warning"
      data-testid="prov-vms-stale-notice"
    >
      <ShellIcon name="warning" :size="17" />
      <div class="cr-dash-virt-notice-body">
        <strong>Showing provisioned VMs from the last successful poll</strong>
        <span>One or more monitored virtualization platforms report stale or unreachable status.</span>
      </div>
    </div>

    <!-- Explicit no_platforms state: never show zeros as measurements (T80 c6) -->
    <div
      v-if="vms.status === 'no_platforms' || !vms.has_platforms"
      data-testid="prov-vms-no-platforms"
    >
      <EmptyState
        title="No virtualization platforms registered"
        description="Provisioned virtual machines appear here once a virtualization platform is registered and polled."
        icon="vm"
      />
    </div>

    <!-- Explicit no_data state before first poll: never show zeros as measurements (T80 c6) -->
    <div
      v-else-if="vms.status === 'no_data' || !vms.has_data"
      data-testid="prov-vms-no-data"
    >
      <EmptyState
        title="No virtualization poll data collected yet"
        description="Provisioned virtual machine figures appear after the first platform poll completes."
        icon="vm"
      />
    </div>

    <!-- Poll data present: empty running list vs A4.5 VM table -->
    <p
      v-else-if="visibleRows.length === 0"
      class="cr-dash-calm-note"
      data-testid="prov-vms-empty"
    >
      <template v-if="!includeInactive && inactiveCount > 0">
        No running provisioned VMs right now ({{ formatCount(inactiveCount) }} powered-off or
        suspended — turn on “Include powered-off / suspended VMs” to view them).
      </template>
      <template v-else>
        No provisioned VMs active in this scope.
      </template>
    </p>

    <div v-else class="cr-table-card" data-testid="prov-vms-table-wrap">
      <div class="cr-table-scroll">
        <table class="cr-table" data-testid="prov-vms-table">
          <caption>Provisioned virtual machines sorted by running time</caption>
          <thead>
            <tr>
              <th scope="col">VM</th>
              <th scope="col">Instance</th>
              <th
                v-if="isPlatformAdmin"
                scope="col"
                data-testid="prov-vms-col-tenant"
              >
                Tenant
              </th>
              <th scope="col">Platform</th>
              <th scope="col">Folder</th>
              <th scope="col" style="text-align: right">vCPU</th>
              <th scope="col" style="text-align: right">RAM</th>
              <th scope="col" style="text-align: right">Storage</th>
              <th scope="col" style="text-align: right">Running time</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in visibleRows"
              :key="`${row.platform_id}:${row.moid}`"
              :data-testid="`prov-vm-row-${row.moid}`"
            >
              <td>
                <div class="cr-dash-vm-cell">
                  <strong class="cr-dash-vm-name">{{ row.name }}</strong>
                  <StatusBadge
                    :status="row.power_state"
                    :tone="powerStateMeta(row.power_state).tone"
                    :label="powerStateMeta(row.power_state).label"
                    :data-testid="`prov-vm-power-${row.moid}`"
                  />
                </div>
              </td>
              <td>
                <RouterLink
                  :to="`/instances/${encodeURIComponent(row.instance_id)}`"
                  class="cr-dash-item-link"
                  :data-testid="`prov-vm-instance-link-${row.moid}`"
                >
                  {{ row.instance_title }}
                </RouterLink>
              </td>
              <td v-if="isPlatformAdmin" :data-testid="`prov-vm-tenant-${row.moid}`">
                {{ row.tenant ?? '—' }}
              </td>
              <td>
                <div class="cr-dash-vm-cell">
                  <span>{{ row.platform_name }}</span>
                  <StatusBadge
                    v-if="row.simulated"
                    status="info"
                    tone="info"
                    label="Simulated"
                    :dot="false"
                    :data-testid="`prov-vm-simulated-${row.moid}`"
                  />
                </div>
              </td>
              <td>
                <code class="cr-dash-code">{{ row.folder_path }}</code>
              </td>
              <td style="text-align: right">
                <span class="cr-dash-num">{{ formatCount(row.vcpu) }}</span>
              </td>
              <td style="text-align: right">
                <span class="cr-dash-num">{{ formatMemoryMb(row.memory_mb) }}</span>
              </td>
              <td style="text-align: right">
                <span class="cr-dash-num">
                  {{ formatStorageBytes(row.storage_used_bytes) }} /
                  {{ formatStorageBytes(row.storage_provisioned_bytes) }}
                </span>
              </td>
              <td style="text-align: right">
                <span class="cr-dash-num" :data-testid="`prov-vm-runtime-${row.moid}`">
                  {{ formatDurationSeconds(row.running_seconds) }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>
</template>
