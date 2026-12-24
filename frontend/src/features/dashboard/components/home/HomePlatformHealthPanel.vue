<script setup lang="ts">
import { RouterLink } from 'vue-router'
import { Icon, Panel, StatusBadge, formatClock } from '../../../../shell'
import type { DashboardIntegrationView, DashboardPlatformCapacityView } from '../../types'

// "Platform health" (export 04): one status per platform with its source and age (UX-005), and
// the per-object Simulated / Live infra disclosure (UX-006). Tenants see integrations instead.
const props = defineProps<{
  platforms: readonly DashboardPlatformCapacityView[] | null
  integrations: readonly DashboardIntegrationView[]
}>()

function statusOf(p: DashboardPlatformCapacityView): string {
  if (!p.enabled) return 'disabled'
  return p.status || 'unknown'
}

function sourceOf(p: DashboardPlatformCapacityView): string {
  const ok = p.status === 'ok'
  if (ok && p.last_poll_at) return `${p.simulated ? 'simulated' : 'collector'} poll · ${formatClock(p.last_poll_at)}`
  if (p.last_good_poll_at) return `last good poll · ${formatClock(p.last_good_poll_at)}`
  if (p.last_poll_at) return `last poll · ${formatClock(p.last_poll_at)}`
  return 'no poll yet'
}
</script>

<template>
  <Panel title="Platform health" flush test-id="home-platform-health-panel">
    <template v-if="props.platforms">
      <p v-if="props.platforms.length === 0" class="cr-home-empty">
        No virtualization platform is monitored yet.
        <RouterLink to="/settings/virtualization" class="cr-home-link">Add a platform</RouterLink>
      </p>
      <ul v-else class="cr-home-list">
        <li v-for="p in props.platforms.slice(0, 4)" :key="p.platform_id" class="cr-home-health">
          <div class="cr-home-health-top">
            <RouterLink to="/virtualization" class="cr-home-row-title cr-home-plain">{{ p.name }}</RouterLink>
            <StatusBadge v-if="p.simulated" status="simulated" label="Simulated" />
            <StatusBadge v-else status="live_infra" label="Live infra" />
          </div>
          <div class="cr-home-health-bottom">
            <StatusBadge :status="statusOf(p)" />
            <span class="cr-home-row-sub">{{ sourceOf(p) }}</span>
            <span v-if="p.last_error_code" class="cr-id">{{ p.last_error_code }}</span>
          </div>
        </li>
      </ul>
    </template>
    <template v-else>
      <p v-if="props.integrations.length === 0" class="cr-home-empty">No integrations reported.</p>
      <ul v-else class="cr-home-list">
        <li v-for="i in props.integrations.slice(0, 4)" :key="i.id" class="cr-home-health">
          <div class="cr-home-health-top">
            <span class="cr-home-row-title">{{ i.name }}</span>
            <Icon name="integrations" :size="16" />
          </div>
          <div class="cr-home-health-bottom">
            <StatusBadge :status="i.status" />
            <span class="cr-home-row-sub">probe · {{ formatClock(i.last_checked_at) }}</span>
          </div>
        </li>
      </ul>
    </template>
  </Panel>
</template>
