<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { ShellIcon, StatusBadge } from '../../../shell'
import {
  formatCompactCount,
  formatCount,
  formatMemoryMb,
  formatStorageGb,
  formatWindowSeconds,
} from '../formatters'
import type { DashboardSummaryView } from '../types'

const props = defineProps<{
  summary: DashboardSummaryView
}>()

const emit = defineEmits<{
  'open-vpn-drawer': []
  'open-users-drawer': []
}>()

const scenarioStatuses = computed(() => {
  const map = props.summary.scenarios.by_status ?? {}
  const ordered = ['approved', 'in_review', 'draft', 'archived']
  const extras = Object.keys(map)
    .filter((k) => !ordered.includes(k))
    .sort()
  return [...ordered, ...extras]
    .filter((k) => map[k] !== undefined)
    .map((status) => ({ status, count: map[status] ?? 0 }))
})

const totalHeldReservations = computed(() =>
  props.summary.capacity_and_quota.tenants.reduce((acc, t) => acc + t.held_reservations, 0),
)

const totalUsedVcpu = computed(() =>
  props.summary.capacity_and_quota.tenants.reduce((acc, t) => acc + t.used.vcpu, 0),
)

const totalUsedMemoryMb = computed(() =>
  props.summary.capacity_and_quota.tenants.reduce((acc, t) => acc + t.used.memory_mb, 0),
)

const totalUsedStorageGb = computed(() =>
  props.summary.capacity_and_quota.tenants.reduce((acc, t) => acc + t.used.storage_gb, 0),
)

const activeWindowLabel = computed(() =>
  formatWindowSeconds(props.summary.active_users.window_seconds),
)
</script>

<template>
  <section aria-label="Operational KPI summary" class="cr-dash-kpi-grid" data-testid="dashboard-kpi-grid">
    <!-- 1. Scenarios -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-scenarios">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="scenarios" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">Scenarios</h2>
          <span class="cr-dash-tile-sub">
            {{ formatCount(props.summary.scenarios.recently_changed_count) }} changed (24h)
          </span>
        </div>
        <RouterLink
          to="/scenarios"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-scenarios-link"
        >
          View all →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <RouterLink
          to="/scenarios"
          class="cr-dash-figure-link"
          :title="`${formatCount(props.summary.scenarios.total)} total scenarios`"
          :data-raw-value="props.summary.scenarios.total"
          data-testid="kpi-scenarios-total"
        >
          <span class="cr-dash-figure">{{ formatCount(props.summary.scenarios.total) }}</span>
          <span
            v-if="props.summary.scenarios.total >= 10000"
            class="cr-dash-compact-pill"
          >
            {{ formatCompactCount(props.summary.scenarios.total) }}
          </span>
        </RouterLink>
      </div>

      <div class="cr-dash-pill-row">
        <RouterLink
          v-for="row in scenarioStatuses"
          :key="row.status"
          :to="`/scenarios?status=${encodeURIComponent(row.status)}`"
          class="cr-dash-pill-link"
          :data-testid="`kpi-scenarios-status-${row.status}`"
        >
          <StatusBadge :status="row.status" :dot="false" />
          <span class="cr-dash-pill-num">{{ formatCount(row.count) }}</span>
        </RouterLink>
      </div>
    </article>

    <!-- 2. Instances -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-instances">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="instances" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">Running Instances</h2>
          <span class="cr-dash-tile-sub" data-testid="kpi-instances-live-total">
            {{ formatCount(props.summary.instances.total) }} live ·
            {{ formatCount(props.summary.instances.archived) }} archived
          </span>
        </div>
        <RouterLink
          to="/instances?state=active"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-instances-link"
        >
          Fleet →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <RouterLink
          to="/instances?state=active"
          class="cr-dash-figure-link"
          :title="`${formatCount(props.summary.instances.running)} running instances`"
          :data-raw-value="props.summary.instances.running"
          data-testid="kpi-instances-running"
        >
          <span class="cr-dash-figure">{{ formatCount(props.summary.instances.running) }}</span>
          <span
            v-if="props.summary.instances.running >= 10000"
            class="cr-dash-compact-pill"
          >
            {{ formatCompactCount(props.summary.instances.running) }}
          </span>
        </RouterLink>
      </div>

      <div class="cr-dash-pill-row">
        <RouterLink
          to="/instances?state=launching"
          class="cr-dash-pill-link"
          data-testid="kpi-instances-launching"
        >
          <StatusBadge status="launching" label="Launching" :dot="true" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.instances.launching) }}</span>
        </RouterLink>
        <RouterLink
          to="/instances?state=suspended"
          class="cr-dash-pill-link"
          data-testid="kpi-instances-suspended"
        >
          <StatusBadge status="suspended" label="Suspended" :dot="false" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.instances.suspended) }}</span>
        </RouterLink>
        <RouterLink
          to="/instances?state=failed"
          class="cr-dash-pill-link"
          data-testid="kpi-instances-failed"
        >
          <StatusBadge status="failed" label="Failed" :dot="true" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.instances.failed) }}</span>
        </RouterLink>
        <RouterLink
          to="/instances?expiring_within_minutes=1440"
          class="cr-dash-pill-link"
          data-testid="kpi-instances-expiring"
        >
          <StatusBadge
            :status="props.summary.instances.expiring_within_24h > 0 ? 'expiring' : 'neutral'"
            :tone="props.summary.instances.expiring_within_24h > 0 ? 'warning' : 'neutral'"
            label="Expiring ≤24h"
            :dot="false"
          />
          <span class="cr-dash-pill-num">
            {{ formatCount(props.summary.instances.expiring_within_24h) }}
          </span>
        </RouterLink>
      </div>
    </article>

    <!-- 3. Active VPN Connections -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-vpn">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="vpn" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">VPN Connections</h2>
          <span class="cr-dash-tile-sub">
            {{ formatCount(props.summary.vpn.connected) }} connected of
            {{ formatCount(props.summary.vpn.total) }} grants
          </span>
        </div>
        <RouterLink
          to="/admin/vpn"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-vpn-link"
        >
          Manage →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <button
          type="button"
          class="cr-dash-figure-btn"
          :aria-label="`${formatCount(props.summary.vpn.connected)} / ${formatCount(props.summary.vpn.total)} active VPN connections — open list`"
          data-testid="kpi-vpn-open-drawer"
          @click="emit('open-vpn-drawer')"
        >
          <span class="cr-dash-figure" data-testid="kpi-vpn-connected">
            {{ formatCount(props.summary.vpn.connected) }}
          </span>
          <span class="cr-dash-figure-denom">
            / {{ formatCount(props.summary.vpn.total) }}
          </span>
        </button>
      </div>

      <div class="cr-dash-pill-row">
        <StatusBadge
          :status="props.summary.vpn.gateway_readable ? 'healthy' : 'degraded'"
          :label="props.summary.vpn.gateway_readable ? 'Gateway telemetry live' : 'Gateway telemetry stale'"
        />
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-vpn-inspect-btn"
          @click="emit('open-vpn-drawer')"
        >
          Session list ({{ formatCount(props.summary.vpn.items.length) }})
        </button>
      </div>
    </article>

    <!-- 4. Active Users -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-active-users">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="users" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">Active Users</h2>
          <span class="cr-dash-tile-sub" data-testid="kpi-users-window">
            Seen in last {{ activeWindowLabel }}
          </span>
        </div>
        <RouterLink
          to="/admin/users"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-users-link"
        >
          Directory →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <button
          type="button"
          class="cr-dash-figure-btn"
          :aria-label="`${formatCount(props.summary.active_users.total)} active users — open list`"
          data-testid="kpi-users-open-drawer"
          @click="emit('open-users-drawer')"
        >
          <span class="cr-dash-figure" data-testid="kpi-users-total">
            {{ formatCount(props.summary.active_users.total) }}
          </span>
        </button>
      </div>

      <div class="cr-dash-pill-row">
        <StatusBadge status="active" :label="`Window: ${activeWindowLabel}`" />
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-users-inspect-btn"
          @click="emit('open-users-drawer')"
        >
          Active roster ({{ formatCount(props.summary.active_users.items.length) }})
        </button>
      </div>
    </article>

    <!-- 5. Integration Health Roll-up -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-integrations">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="integrations" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">Integration Health</h2>
          <span class="cr-dash-tile-sub">
            {{ formatCount(props.summary.integrations.total) }} monitored probes
          </span>
        </div>
        <RouterLink
          to="/admin/health"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-integrations-link"
        >
          Health board →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <RouterLink
          to="/admin/health"
          class="cr-dash-figure-link"
          data-testid="kpi-integrations-healthy"
        >
          <span class="cr-dash-figure">{{ formatCount(props.summary.integrations.healthy) }}</span>
          <span class="cr-dash-figure-denom">
            / {{ formatCount(props.summary.integrations.total) }} healthy
          </span>
        </RouterLink>
      </div>

      <div class="cr-dash-pill-row">
        <RouterLink
          to="/admin/health?status=healthy"
          class="cr-dash-pill-link"
          data-testid="kpi-integrations-pill-healthy"
        >
          <StatusBadge status="healthy" label="Healthy" :dot="true" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.integrations.healthy) }}</span>
        </RouterLink>
        <RouterLink
          to="/admin/health?status=degraded"
          class="cr-dash-pill-link"
          data-testid="kpi-integrations-pill-degraded"
        >
          <StatusBadge status="degraded" label="Degraded" :dot="true" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.integrations.degraded) }}</span>
        </RouterLink>
        <RouterLink
          to="/admin/health?status=down"
          class="cr-dash-pill-link"
          data-testid="kpi-integrations-pill-down"
        >
          <StatusBadge status="down" label="Down" :dot="true" />
          <span class="cr-dash-pill-num">{{ formatCount(props.summary.integrations.down) }}</span>
        </RouterLink>
        <RouterLink
          to="/admin/health?maintenance=true"
          class="cr-dash-pill-link"
          data-testid="kpi-integrations-pill-maintenance"
        >
          <StatusBadge status="neutral" tone="neutral" label="Maint." :dot="false" />
          <span class="cr-dash-pill-num">
            {{ formatCount(props.summary.integrations.in_maintenance) }}
          </span>
        </RouterLink>
      </div>
    </article>

    <!-- 6. Capacity & Quota -->
    <article class="cr-card cr-dash-tile" data-testid="kpi-capacity">
      <div class="cr-dash-tile-head">
        <div class="cr-module-icon" aria-hidden="true">
          <ShellIcon name="tenant" :size="19" />
        </div>
        <div class="cr-dash-tile-titles">
          <h2 class="cr-dash-tile-label">Capacity &amp; Quota</h2>
          <span class="cr-dash-tile-sub">
            {{ formatCount(props.summary.capacity_and_quota.tenants.length) }}
            {{ props.summary.capacity_and_quota.tenants.length === 1 ? 'tenant' : 'tenants' }}
          </span>
        </div>
        <RouterLink
          to="/instances"
          class="cr-btn cr-btn-sm"
          data-testid="kpi-capacity-link"
        >
          Reservations →
        </RouterLink>
      </div>

      <div class="cr-dash-tile-metric">
        <RouterLink
          to="/instances"
          class="cr-dash-figure-link"
          data-testid="kpi-capacity-reservations"
        >
          <span class="cr-dash-figure">{{ formatCount(totalHeldReservations) }}</span>
          <span class="cr-dash-figure-denom">held reservations</span>
        </RouterLink>
      </div>

      <div class="cr-dash-pill-row">
        <span class="cr-dash-stat-chip" data-testid="kpi-capacity-vcpu">
          {{ formatCount(totalUsedVcpu) }} vCPU
        </span>
        <span class="cr-dash-stat-chip" data-testid="kpi-capacity-memory">
          {{ formatMemoryMb(totalUsedMemoryMb) }}
        </span>
        <span class="cr-dash-stat-chip" data-testid="kpi-capacity-storage">
          {{ formatStorageGb(totalUsedStorageGb) }}
        </span>
      </div>
    </article>
  </section>
</template>
