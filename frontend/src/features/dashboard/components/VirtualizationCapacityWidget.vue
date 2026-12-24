<script setup lang="ts">
import { ref, useId } from 'vue'
import { RouterLink } from 'vue-router'
import {
  type BadgeTone,
  EmptyState,
  MeterBar,
  ShellIcon,
  StatusBadge,
} from '../../../shell'
import {
  buildVirtualizationPlatformHref,
  formatCount,
  formatCpuMhz,
  formatDurationSeconds,
  formatMemoryMb,
  formatPercentValue,
  formatPlatformKind,
  formatStorageBytes,
  formatStorageGb,
  formatUtcTimestamp,
} from '../formatters'
import type {
  VirtualizationCapacitySummaryView,
  VirtualizationWidgetStatus,
} from '../types'

defineProps<{
  capacity: VirtualizationCapacitySummaryView
}>()

const uid = useId()
const expandedPlatforms = ref<Record<string, boolean>>({})

function isHostsExpanded(platformId: string): boolean {
  return Boolean(expandedPlatforms.value[platformId])
}

function toggleHosts(platformId: string) {
  expandedPlatforms.value = {
    ...expandedPlatforms.value,
    [platformId]: !expandedPlatforms.value[platformId],
  }
}

function hostsPanelId(platformId: string): string {
  const safe = platformId.replace(/[^a-zA-Z0-9_-]/g, '_')
  return `cr-dash-virt-hosts-${uid}-${safe}`
}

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

function platformStatusMeta(status: string): {
  tone: BadgeTone
  label: string
} {
  const norm = status.trim().toLowerCase()
  if (norm === 'ok') return { tone: 'success', label: 'OK' }
  if (norm === 'stale') return { tone: 'warning', label: 'Stale' }
  if (norm === 'unreachable') return { tone: 'danger', label: 'Unreachable' }
  if (norm === 'auth_failed') return { tone: 'danger', label: 'Auth failed' }
  if (norm === 'disabled') return { tone: 'neutral', label: 'Disabled' }
  if (norm === 'not_opted_in') return { tone: 'warning', label: 'Not opted in' }
  if (norm === 'no_data') return { tone: 'neutral', label: 'No data' }
  return { tone: 'neutral', label: status }
}

function isDegradedPlatformStatus(status: string): boolean {
  const norm = status.trim().toLowerCase()
  return norm === 'stale' || norm === 'unreachable' || norm === 'auth_failed'
}

function hostStateTone(state: string): BadgeTone {
  const norm = state.trim().toLowerCase()
  if (norm === 'connected') return 'success'
  if (norm === 'maintenance') return 'warning'
  if (norm === 'disconnected' || norm === 'not_responding') return 'danger'
  return 'neutral'
}
</script>

<template>
  <section
    class="cr-card cr-dash-section"
    aria-labelledby="cr-dash-virt-capacity-heading"
    data-testid="virt-capacity-widget"
  >
    <div class="cr-dash-section-head">
      <div>
        <h2 id="cr-dash-virt-capacity-heading" class="cr-dash-section-title">
          Virtualization capacity
        </h2>
        <p class="cr-dash-section-desc">
          Observed CPU, memory, and storage usage across monitored virtualization platforms with active reservation markers.
        </p>
      </div>
      <div class="cr-dash-head-actions">
        <StatusBadge
          :status="capacity.status"
          :tone="widgetStatusMeta(capacity.status).tone"
          :label="widgetStatusMeta(capacity.status).label"
          data-testid="virt-capacity-status"
        />
        <RouterLink
          to="/virtualization"
          class="cr-btn cr-btn-sm"
          data-testid="virt-capacity-open-link"
        >
          Open virtualization →
        </RouterLink>
      </div>
    </div>

    <!-- Explicit monitoring_off state with link to /settings/monitoring-polling (T80 c6) -->
    <div
      v-if="capacity.status === 'monitoring_off' || !capacity.monitoring_enabled"
      class="cr-dash-virt-notice cr-dash-virt-notice-warning"
      data-testid="virt-capacity-monitoring-off"
    >
      <ShellIcon name="warning" :size="17" />
      <div class="cr-dash-virt-notice-body">
        <strong>
          {{
            !capacity.monitoring_enabled
              ? 'Virtualization monitoring is switched off'
              : 'All registered virtualization platforms are disabled'
          }}
        </strong>
        <span>
          Automatic background polling is paused.
          <RouterLink
            to="/settings/monitoring-polling"
            class="cr-dash-item-link"
            data-testid="virt-capacity-monitoring-settings-link"
          >
            Configure monitoring &amp; polling
          </RouterLink>
        </span>
      </div>
    </div>

    <!-- Explicit widget-level stale notice (T80 c6) -->
    <div
      v-if="capacity.status === 'stale'"
      class="cr-dash-virt-notice cr-dash-virt-notice-warning"
      data-testid="virt-capacity-stale-notice"
    >
      <ShellIcon name="warning" :size="17" />
      <div class="cr-dash-virt-notice-body">
        <strong>One or more virtualization platforms report stale or unreachable poll status</strong>
        <span>Displaying figures from each platform’s last successful poll snapshot.</span>
      </div>
    </div>

    <!-- Explicit no_platforms state: never show zeros as measurements (T80 c6) -->
    <div
      v-if="
        capacity.status === 'no_platforms' ||
        !capacity.has_platforms ||
        capacity.platforms.length === 0
      "
      data-testid="virt-capacity-no-platforms"
    >
      <EmptyState
        title="No virtualization platforms registered"
        description="Add a vCenter in Settings or configure an inventory site to observe hypervisor capacity."
        icon="virtualization"
      />
    </div>

    <template v-else>
      <!-- Explicit widget-level no_data notice before first poll -->
      <div
        v-if="capacity.status === 'no_data' && !capacity.has_data"
        class="cr-dash-virt-notice"
        data-testid="virt-capacity-no-data"
      >
        <ShellIcon name="info" :size="17" />
        <div class="cr-dash-virt-notice-body">
          <strong>No virtualization poll data collected yet</strong>
          <span>Run an initial poll on a virtualization platform to populate observed capacity measurements.</span>
        </div>
      </div>

      <div class="cr-dash-virt-platform-list">
        <article
          v-for="platform in capacity.platforms"
          :key="platform.platform_id"
          class="cr-dash-virt-platform-card"
          :data-testid="`virt-platform-card-${platform.platform_id}`"
        >
          <div class="cr-dash-virt-platform-head">
            <div class="cr-dash-virt-platform-meta">
              <ShellIcon name="virtualization" :size="17" />
              <h3 class="cr-dash-virt-platform-name">{{ platform.name }}</h3>
              <StatusBadge
                :status="platform.status"
                :tone="platformStatusMeta(platform.status).tone"
                :label="platformStatusMeta(platform.status).label"
                :data-testid="`virt-platform-status-${platform.platform_id}`"
              />
              <span
                class="cr-dash-stat-chip"
                :data-testid="`virt-platform-kind-${platform.platform_id}`"
              >
                {{ formatPlatformKind(platform.kind) }}
              </span>
              <StatusBadge
                v-if="platform.simulated"
                status="simulated"
                label="Simulated"
                :data-testid="`virt-platform-simulated-${platform.platform_id}`"
              />
              <span
                class="cr-dash-muted cr-dash-ts"
                :data-testid="`virt-platform-poll-${platform.platform_id}`"
              >
                <template v-if="isDegradedPlatformStatus(platform.status)">
                  Last good poll: {{ formatUtcTimestamp(platform.last_good_poll_at) }}
                </template>
                <template v-else-if="platform.last_poll_at || platform.last_good_poll_at">
                  Polled {{ formatUtcTimestamp(platform.last_poll_at ?? platform.last_good_poll_at) }}
                </template>
                <template v-else>
                  Not polled yet
                </template>
              </span>
              <code
                v-if="platform.last_error_code"
                class="cr-dash-code"
                :data-testid="`virt-platform-error-${platform.platform_id}`"
              >
                {{ platform.last_error_code }}
              </code>
            </div>

            <RouterLink
              :to="buildVirtualizationPlatformHref(platform.platform_id)"
              class="cr-btn cr-btn-sm"
              :data-testid="`virt-platform-link-${platform.platform_id}`"
            >
              Open platform<span class="cr-sr-only"> ({{ platform.name }})</span> →
            </RouterLink>
          </div>

          <!-- Per-platform explicit no-data state (zeros never presented as measurements) -->
          <p
            v-if="!platform.has_data"
            class="cr-dash-calm-note"
            :data-testid="`virt-platform-no-data-${platform.platform_id}`"
          >
            <template v-if="!platform.enabled || platform.status === 'disabled'">
              Monitoring is disabled for this virtualization platform — no capacity measurements collected.
            </template>
            <template v-else-if="platform.status === 'not_opted_in'">
              Real vCenter monitoring opt-in has not been confirmed — platform has not been polled.
            </template>
            <template v-else>
              No poll snapshot collected yet for this virtualization platform.
            </template>
          </p>

          <template v-else>
            <div class="cr-dash-virt-meters">
              <div
                v-if="platform.cpu_used_mhz !== null && platform.cpu_capacity_mhz !== null"
                class="cr-dash-virt-meter-cell"
                :data-testid="`virt-meter-cpu-${platform.platform_id}`"
              >
                <MeterBar
                  :simulated="platform.simulated"
                  label="CPU"
                  :used="platform.cpu_used_mhz"
                  :capacity="platform.cpu_capacity_mhz"
                  unit="MHz"
                  :marker="platform.reserved_cpu_mhz"
                  marker-label="Reserved"
                />
                <span class="cr-dash-muted">
                  {{ formatCpuMhz(platform.cpu_used_mhz) }} / {{ formatCpuMhz(platform.cpu_capacity_mhz) }}
                  <template v-if="platform.reserved_vcpu !== null">
                    · Reserved {{ formatCount(platform.reserved_vcpu) }} vCPU
                  </template>
                </span>
              </div>

              <div
                v-if="platform.memory_used_mb !== null && platform.memory_capacity_mb !== null"
                class="cr-dash-virt-meter-cell"
                :data-testid="`virt-meter-memory-${platform.platform_id}`"
              >
                <MeterBar
                  :simulated="platform.simulated"
                  label="Memory"
                  :used="platform.memory_used_mb"
                  :capacity="platform.memory_capacity_mb"
                  unit="MB"
                  :marker="platform.reserved_memory_mb"
                  marker-label="Reserved"
                />
                <span class="cr-dash-muted">
                  {{ formatMemoryMb(platform.memory_used_mb) }} / {{ formatMemoryMb(platform.memory_capacity_mb) }}
                  <template v-if="platform.reserved_memory_mb !== null">
                    · Reserved {{ formatMemoryMb(platform.reserved_memory_mb) }}
                  </template>
                </span>
              </div>

              <div
                v-if="
                  platform.storage_used_bytes !== null &&
                  platform.storage_capacity_bytes !== null
                "
                class="cr-dash-virt-meter-cell"
                :data-testid="`virt-meter-storage-${platform.platform_id}`"
              >
                <MeterBar
                  :simulated="platform.simulated"
                  label="Storage"
                  :used="platform.storage_used_bytes"
                  :capacity="platform.storage_capacity_bytes"
                  unit="B"
                  :marker="platform.reserved_storage_bytes"
                  marker-label="Reserved"
                />
                <span class="cr-dash-muted">
                  {{ formatStorageBytes(platform.storage_used_bytes) }} / {{ formatStorageBytes(platform.storage_capacity_bytes) }}
                  <template v-if="platform.reserved_storage_gb !== null">
                    · Reserved {{ formatStorageGb(platform.reserved_storage_gb) }}
                  </template>
                </span>
              </div>
            </div>

            <div
              class="cr-dash-virt-summary-row"
              :data-testid="`virt-platform-summary-${platform.platform_id}`"
            >
              <div class="cr-dash-virt-summary-stats">
                <span :data-testid="`virt-platform-hosts-count-${platform.platform_id}`">
                  Hosts <strong>{{ formatCount(platform.hosts_connected) }}</strong> of
                  <strong>{{ formatCount(platform.hosts_total) }}</strong> connected
                </span>
                <span v-if="platform.physical_cores !== null" class="cr-dash-muted">
                  · {{ formatCount(platform.physical_cores) }} physical cores
                </span>
                <span :data-testid="`virt-platform-vms-count-${platform.platform_id}`">
                  · VMs <strong>{{ formatCount(platform.vms_running) }}</strong> running of
                  <strong>{{ formatCount(platform.vms_total) }}</strong>
                </span>
              </div>

              <button
                type="button"
                class="cr-btn cr-btn-sm cr-dash-virt-hosts-toggle"
                :aria-expanded="isHostsExpanded(platform.platform_id)"
                :aria-controls="hostsPanelId(platform.platform_id)"
                :data-testid="`virt-hosts-toggle-${platform.platform_id}`"
                @click="toggleHosts(platform.platform_id)"
              >
                <ShellIcon
                  :name="isHostsExpanded(platform.platform_id) ? 'chevron-down' : 'chevron-right'"
                  :size="14"
                />
                <span>Hosts ({{ formatCount(platform.hosts.length) }})</span>
              </button>
            </div>

            <div
              v-if="isHostsExpanded(platform.platform_id)"
              :id="hostsPanelId(platform.platform_id)"
              class="cr-table-card cr-dash-virt-hosts-panel"
              :data-testid="`virt-hosts-panel-${platform.platform_id}`"
            >
              <p v-if="platform.hosts.length === 0" class="cr-dash-calm-note" style="margin: 12px">
                No ESXi hosts reported in the latest snapshot.
              </p>
              <div v-else class="cr-table-scroll">
                <table
                  class="cr-table"
                  :data-testid="`virt-hosts-table-${platform.platform_id}`"
                >
                  <caption>ESXi hosts on {{ platform.name }}</caption>
                  <thead>
                    <tr>
                      <th scope="col">Host</th>
                      <th scope="col">State</th>
                      <th scope="col" style="text-align: right">Cores</th>
                      <th scope="col" style="text-align: right">CPU %</th>
                      <th scope="col" style="text-align: right">Memory %</th>
                      <th scope="col" style="text-align: right">Running VMs</th>
                      <th scope="col" style="text-align: right">Uptime</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr
                      v-for="host in platform.hosts"
                      :key="host.name"
                      :data-testid="`virt-host-row-${platform.platform_id}-${host.name}`"
                    >
                      <td>
                        <div class="cr-dash-vm-cell">
                          <strong>{{ host.name }}</strong>
                          <span v-if="host.cluster" class="cr-dash-muted">
                            {{ host.cluster }}
                          </span>
                        </div>
                      </td>
                      <td>
                        <StatusBadge
                          :status="host.state"
                          :tone="hostStateTone(host.state)"
                        />
                      </td>
                      <td style="text-align: right">
                        <span class="cr-dash-num">{{ formatCount(host.physical_cores) }}</span>
                      </td>
                      <td style="text-align: right">
                        <span class="cr-dash-num">{{ formatPercentValue(host.cpu_usage_percent) }}</span>
                      </td>
                      <td style="text-align: right">
                        <span class="cr-dash-num">{{ formatPercentValue(host.memory_usage_percent) }}</span>
                      </td>
                      <td style="text-align: right">
                        <span class="cr-dash-num">{{ formatCount(host.running_vms) }}</span>
                      </td>
                      <td style="text-align: right">
                        <span class="cr-dash-num">{{ formatDurationSeconds(host.uptime_seconds) }}</span>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </template>
        </article>
      </div>
    </template>
  </section>
</template>
