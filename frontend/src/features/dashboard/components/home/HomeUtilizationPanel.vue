<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { type ChartSeries, LineChart, Panel, apiClient } from '../../../../shell'
import type { UtilizationRange, UtilizationView } from '../../../virtualization/types'

// "Cluster vCPU" (export 04): CPU utilisation series for the selected time range, with the
// kit chart's "View data as table" alternative. Simulated series are labelled per series.
const props = defineProps<{ range: UtilizationRange }>()

const data = ref<UtilizationView | null>(null)
const failed = ref<string | null>(null)
let seq = 0

async function load() {
  const mine = ++seq
  try {
    const res = await apiClient.get<UtilizationView>('/virtualization/utilization', { range: props.range })
    if (mine === seq) {
      data.value = res
      failed.value = null
    }
  } catch (err) {
    if (mine === seq) {
      data.value = null
      failed.value = err instanceof Error ? err.message : 'Utilisation is unavailable.'
    }
  }
}

onMounted(() => void load())
watch(() => props.range, () => void load())

const series = computed<ChartSeries[]>(() =>
  (data.value?.cpu_series ?? []).slice(0, 6).map((s) => ({
    id: s.id,
    label: s.simulated ? `${s.label} · Simulated` : s.label,
    unit: s.unit === 'percent' ? '%' : s.unit,
    points: s.points
      .map((p) => ({ t: Date.parse(p.at), v: p.value }))
      .filter((p) => Number.isFinite(p.t)),
  })),
)

const RANGE_LABEL: Record<UtilizationRange, string> = { '1h': '1 h', '24h': '24 h', '7d': '7 d', '30d': '30 d' }
const title = computed(() => `Cluster vCPU · ${RANGE_LABEL[props.range]}`)
</script>

<template>
  <Panel :title="title" test-id="home-utilization-panel" class="cr-home-chart">
    <p v-if="failed" class="cr-home-empty is-inset">Utilisation is unavailable right now.</p>
    <LineChart v-else :series="series" :title="`${title}, percent of capacity`" :height="190" :width="560" unit="%" />
  </Panel>
</template>
