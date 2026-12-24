<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { Icon, LiveIndicator, Panel, formatCountdown, truncateMiddle } from '../../../../shell'
import type { DashboardInstancePreview, InstancesSummaryView } from '../../types'

// "Ranges by state" (export 04): live ranges grouped into lifecycle families (§9.9).
const props = defineProps<{
  instances: InstancesSummaryView
  expiring: readonly DashboardInstancePreview[]
  nowMs: number
  liveLabel: string
  liveState: 'live' | 'reconnecting' | 'idle'
}>()

const PROGRESS = new Set([
  'launching',
  'validating',
  'provisioning',
  'configuring',
  'readiness_verification',
  'resetting',
  'teardown',
  'scheduled',
  'waiting_for_approval',
])
const STOPPED = new Set(['failed', 'invalid', 'stopped'])

const families = computed(() => {
  const counts = { active: 0, progress: 0, suspended: 0, degraded: 0, stopped: 0 }
  for (const [state, n] of Object.entries(props.instances.by_state ?? {})) {
    if (state === 'archived' || state === 'draft') continue
    if (state === 'active') counts.active += n
    else if (PROGRESS.has(state)) counts.progress += n
    else if (state === 'suspended') counts.suspended += n
    else if (state === 'degraded' || state === 'expiring') counts.degraded += n
    else if (STOPPED.has(state)) counts.stopped += n
    else counts.progress += n
  }
  return [
    { key: 'active', label: 'Active', count: counts.active, tone: 'success' },
    { key: 'progress', label: 'Provisioning', count: counts.progress, tone: 'info' },
    { key: 'suspended', label: 'Suspended', count: counts.suspended, tone: 'neutral' },
    { key: 'degraded', label: 'Degraded', count: counts.degraded, tone: 'warning' },
    { key: 'stopped', label: 'Stopped or failed', count: counts.stopped, tone: 'danger' },
  ]
})
const total = computed(() => families.value.reduce((a, f) => a + f.count, 0))
const shownFamilies = computed(() => families.value.filter((f) => f.count > 0 || ['active', 'progress', 'suspended', 'stopped'].includes(f.key)))
</script>

<template>
  <Panel title="Ranges by state" test-id="home-ranges-panel">
    <template #actions>
      <LiveIndicator :state="props.liveState" :label="props.liveLabel" />
    </template>
    <div class="cr-home-ranges-head">
      <span class="cr-home-big cr-num" data-testid="home-ranges-total">{{ total }} {{ total === 1 ? 'range' : 'ranges' }}</span>
      <span v-if="props.instances.expiring_within_24h > 0" class="cr-home-warn">
        {{ props.instances.expiring_within_24h }} expire within 24 h
      </span>
    </div>
    <div class="cr-home-stack" role="img" :aria-label="families.map((f) => `${f.label} ${f.count}`).join(', ')">
      <span
        v-for="f in families.filter((x) => x.count > 0)"
        :key="f.key"
        class="cr-home-stack-seg"
        :class="`is-${f.tone}`"
        :style="{ flexGrow: f.count }"
      />
      <span v-if="total === 0" class="cr-home-stack-seg is-empty" />
    </div>
    <ul class="cr-home-legend">
      <li v-for="f in shownFamilies" :key="f.key">
        <span class="cr-home-swatch" :class="`is-${f.tone}`" aria-hidden="true" />
        <RouterLink :to="`/instances`" class="cr-home-legend-label">{{ f.label }}</RouterLink>
        <span class="cr-num">{{ f.count }}</span>
      </li>
    </ul>
    <ul v-if="props.expiring.length" class="cr-home-expiring">
      <li v-for="inst in props.expiring.slice(0, 3)" :key="inst.id">
        <RouterLink :to="`/instances/${encodeURIComponent(inst.id)}`" class="cr-home-link">{{ inst.title || inst.id }}</RouterLink>
        <span class="cr-id" :title="inst.id">{{ truncateMiddle(inst.id, 14) }}</span>
        <span v-if="formatCountdown(inst.expires_at, props.nowMs)" class="cr-status-badge cr-tone-warning is-subtle">
          <Icon name="clock" :size="12" />
          Expires in {{ formatCountdown(inst.expires_at, props.nowMs) }}
        </span>
      </li>
    </ul>
  </Panel>
</template>
