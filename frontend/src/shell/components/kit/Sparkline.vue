<script setup lang="ts">
import { computed } from 'vue'
import { type ChartPoint, buildScale, formatTime, formatValue, latestPoint, linePath } from './kitLogic'

const props = withDefaults(
  defineProps<{ points: ChartPoint[]; label: string; width?: number; height?: number; unit?: string }>(),
  { width: 120, height: 28, unit: '' },
)
const PAD = { l: 3, r: 3, t: 3, b: 3 }
const series = computed(() => [{ id: 's', label: props.label, points: props.points }])
const scale = computed(() => buildScale(series.value, props.width, props.height, PAD))
const d = computed(() => linePath(props.points, scale.value))
const last = computed(() => latestPoint(props.points))
const summary = computed(() =>
  last.value ? `${props.label}: latest ${formatValue(last.value.v, props.unit)}, ${props.points.length} points` : `${props.label}: no data`,
)
const sorted = computed(() => [...props.points].sort((a, b) => a.t - b.t))
</script>

<template>
  <span class="cr-kit-spark" data-testid="sparkline">
    <svg :width="width" :height="height" :viewBox="`0 0 ${width} ${height}`" role="img" :aria-label="summary">
      <path v-if="d" :d="d" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" />
      <circle v-if="last" :cx="scale.x(last.t)" :cy="scale.y(last.v)" r="2.2" fill="currentColor" />
      <line v-else :x1="PAD.l" :x2="width - PAD.r" :y1="height / 2" :y2="height / 2" stroke="currentColor" stroke-dasharray="2 3" opacity="0.5" />
    </svg>
    <table class="cr-sr-only" data-testid="sparkline-table">
      <caption>{{ label }}</caption>
      <thead><tr><th scope="col">Time</th><th scope="col">Value</th></tr></thead>
      <tbody>
        <tr v-if="!sorted.length"><td colspan="2">No data</td></tr>
        <tr v-for="(p, i) in sorted" :key="i"><th scope="row">{{ formatTime(p.t) }}</th><td>{{ formatValue(p.v, unit) }}</td></tr>
      </tbody>
    </table>
  </span>
</template>
