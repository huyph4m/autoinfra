<script setup lang="ts">
import { computed } from 'vue'
import { LiveIndicator, Panel } from '../../../../shell'
import type { SiteCapacityView } from '../../types'

// "Capacity · site" (export 04, §9.8): used vs capacity with threshold tones
// (< 70 % neutral, 70–85 % warning, > 85 % danger), numbers always in text.
const props = defineProps<{
  sites: readonly SiteCapacityView[]
  liveLabel: string
  liveState: 'live' | 'reconnecting' | 'idle'
}>()

const site = computed(() => props.sites[0] ?? null)

function pct(used: number, cap: number): number {
  if (!cap || cap <= 0) return 0
  return Math.min(100, Math.round((used / cap) * 100))
}

function tone(p: number): string {
  if (p > 85) return 'danger'
  if (p >= 70) return 'warning'
  return 'neutral'
}

function memory(mb: number): string {
  if (mb >= 1024 * 1024) return `${(mb / (1024 * 1024)).toFixed(1)} TiB`
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GiB`
  return `${mb} MiB`
}

function storage(gb: number): string {
  if (gb >= 1024) return `${(gb / 1024).toFixed(1)} TiB`
  return `${gb} GiB`
}

const meters = computed(() => {
  const s = site.value
  if (!s) return []
  return [
    { key: 'vcpu', label: 'vCPU allocated', used: `${s.used_vcpu}`, cap: `${s.capacity_vcpu}`, p: pct(s.used_vcpu, s.capacity_vcpu) },
    {
      key: 'memory',
      label: 'Memory',
      used: memory(s.used_memory_mb).split(' ')[0],
      cap: memory(s.capacity_memory_mb),
      p: pct(s.used_memory_mb, s.capacity_memory_mb),
    },
    {
      key: 'storage',
      label: 'Storage',
      used: storage(s.used_storage_gb).split(' ')[0],
      cap: storage(s.capacity_storage_gb),
      p: pct(s.used_storage_gb, s.capacity_storage_gb),
    },
  ]
})
</script>

<template>
  <Panel :title="site ? `Capacity · ${site.site}` : 'Capacity'" test-id="home-capacity-panel">
    <template #actions>
      <LiveIndicator :state="props.liveState" :label="props.liveLabel" />
    </template>
    <p v-if="!site" class="cr-home-empty is-inset">No site capacity is reported for your scope.</p>
    <ul v-else class="cr-home-meters">
      <li v-for="m in meters" :key="m.key">
        <div class="cr-home-meter-head">
          <span>{{ m.label }}</span>
          <span class="cr-num">{{ m.used }} / {{ m.cap }} · {{ m.p }} %</span>
        </div>
        <div
          class="cr-home-meter"
          role="meter"
          :aria-label="m.label"
          aria-valuemin="0"
          aria-valuemax="100"
          :aria-valuenow="m.p"
          :aria-valuetext="`${m.used} of ${m.cap}, ${m.p} percent`"
        >
          <span class="cr-home-meter-fill" :class="`is-${tone(m.p)}`" :style="{ width: `${m.p}%` }" />
        </div>
      </li>
    </ul>
    <p v-if="props.sites.length > 1" class="cr-home-row-sub">
      {{ props.sites.length - 1 }} more {{ props.sites.length === 2 ? 'site' : 'sites' }} in Capacity &amp; quota below.
    </p>
  </Panel>
</template>
