<script setup lang="ts">
import { computed, useId } from 'vue'
import { LineChart, ShellIcon, StatusBadge } from '../../../shell'
import { toChartSeries } from '../formatters'
import type { UtilizationRange, UtilizationView } from '../types'

const props = withDefaults(
  defineProps<{
    utilization: UtilizationView | null
    range: UtilizationRange
    simulated?: boolean
  }>(),
  {
    simulated: false,
  },
)

const headingId = `cr-virt-util-h-${useId()}`

const cpuSeries = computed(() =>
  props.utilization ? toChartSeries(props.utilization.cpu_series) : [],
)

const memorySeries = computed(() =>
  props.utilization ? toChartSeries(props.utilization.memory_series) : [],
)

const anySimulated = computed(() => {
  if (props.simulated) return true
  const u = props.utilization
  if (!u) return false
  return (
    u.cpu_series.some((s) => s.simulated) ||
    u.memory_series.some((s) => s.simulated)
  )
})

const granularityLabel = computed(() => {
  if (!props.utilization) return ''
  return props.utilization.granularity === 'hourly' ? 'Hourly averages' : 'Raw poll samples'
})

const subjectLabel = computed(() => {
  const sk = props.utilization?.subject_kind
  if (sk === 'host') return 'Top 5 busiest hosts'
  if (sk === 'cluster') return 'Top 5 busiest clusters'
  return 'Top 5 busiest subjects'
})
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-utilization-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="integrations" :size="16" />
        <h2 :id="headingId" class="cr-virt-panel-title">Utilization</h2>
        <StatusBadge
          v-if="anySimulated"
          status="info"
          tone="info"
          label="Simulated"
          :dot="false"
          data-testid="virt-utilization-simulated-badge"
        />
      </div>
      <span class="cr-virt-subtle-note" data-testid="virt-utilization-meta">
        Range {{ range }}
        <template v-if="granularityLabel"> · {{ granularityLabel }}</template>
        · {{ subjectLabel }}
      </span>
    </div>

    <div class="cr-virt-charts-stack">
      <div class="cr-virt-chart-box" data-testid="utilization-cpu-chart">
        <LineChart
          title="CPU % (top 5)"
          unit="%"
          :series="cpuSeries"
          :height="190"
        />
      </div>

      <div class="cr-virt-chart-box" data-testid="utilization-memory-chart">
        <LineChart
          title="Memory % (top 5)"
          unit="%"
          :series="memorySeries"
          :height="190"
        />
      </div>
    </div>
  </section>
</template>
