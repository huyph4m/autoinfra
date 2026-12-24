<script setup lang="ts">
import { computed } from 'vue'
import {
  type ChartSeries,
  SERIES_COLORS,
  buildScale,
  formatAxisTick,
  formatTime,
  formatValue,
  latestPoint,
  linePath,
} from './kitLogic'

const props = withDefaults(
  defineProps<{ series: ChartSeries[]; title: string; height?: number; width?: number; unit?: string }>(),
  { height: 220, width: 640, unit: '' },
)

const PAD = { l: 44, r: 12, t: 10, b: 24 }
const scale = computed(() => buildScale(props.series, props.width, props.height, PAD))
const hasData = computed(() => props.series.some((s) => s.points.length > 0))
const paths = computed(() =>
  props.series.map((s, i) => ({
    id: s.id,
    d: linePath(s.points, scale.value),
    color: SERIES_COLORS[i % SERIES_COLORS.length],
    dots: s.points.length <= 40 ? [...s.points].map((p) => ({ x: scale.value.x(p.t), y: scale.value.y(p.v) })) : [],
  })),
)
const yTicks = computed(() => [0, 0.5, 1].map((f) => ({ v: scale.value.vMax * f, y: scale.value.y(scale.value.vMax * f) })))
const legend = computed(() =>
  props.series.map((s, i) => {
    const last = latestPoint(s.points)
    return {
      id: s.id,
      label: s.label,
      color: SERIES_COLORS[i % SERIES_COLORS.length],
      value: last ? last.v : null,
      text: formatValue(last ? last.v : null, s.unit ?? props.unit),
    }
  }),
)
const times = computed(() =>
  [...new Set(props.series.flatMap((s) => s.points.map((p) => p.t)))].sort((a, b) => a - b),
)
const cell = (s: ChartSeries, t: number) => {
  const p = [...s.points].reverse().find((q) => q.t === t)
  return p ? formatValue(p.v, s.unit ?? props.unit) : '—'
}
const summary = computed(() => {
  const n = props.series.reduce((a, s) => a + s.points.length, 0)
  return `${props.title}: ${props.series.length} series, ${n} data points.`
})
</script>

<template>
  <figure class="cr-kit-chart" data-testid="line-chart">
    <figcaption class="cr-kit-chart-title">{{ title }}</figcaption>
    <svg
      class="cr-kit-chart-svg"
      :viewBox="`0 0 ${width} ${height}`"
      role="img"
      :aria-label="summary"
      preserveAspectRatio="xMidYMid meet"
    >
      <g class="cr-kit-grid">
        <g v-for="tick in yTicks" :key="tick.v">
          <line :x1="PAD.l" :x2="width - PAD.r" :y1="tick.y" :y2="tick.y" />
          <text :x="PAD.l - 6" :y="tick.y + 4" text-anchor="end">{{ formatAxisTick(tick.v) }}</text>
        </g>
      </g>
      <g v-if="hasData" class="cr-kit-axis">
        <text :x="PAD.l" :y="height - 6" text-anchor="start">{{ formatTime(scale.tMin) }}</text>
        <text v-if="scale.tMax !== scale.tMin" :x="width - PAD.r" :y="height - 6" text-anchor="end">{{ formatTime(scale.tMax) }}</text>
      </g>
      <text v-else :x="width / 2" :y="height / 2" text-anchor="middle" class="cr-kit-axis-empty" data-testid="chart-empty">No data</text>
      <g v-for="p in paths" :key="p.id" :data-series="p.id">
        <path v-if="p.d" :d="p.d" fill="none" :style="{ stroke: p.color }" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round" />
        <circle v-for="(dot, i) in p.dots" :key="i" :cx="dot.x" :cy="dot.y" r="2.5" :style="{ fill: p.color }" />
      </g>
    </svg>
    <ul class="cr-kit-legend" role="list" data-testid="chart-legend">
      <li v-for="l in legend" :key="l.id" class="cr-kit-legend-item" :data-series="l.id">
        <span class="cr-kit-swatch" :style="{ background: l.color }" aria-hidden="true" />
        <span class="cr-kit-legend-label">{{ l.label }}</span>
        <strong class="cr-kit-legend-value" data-testid="legend-value" :data-value="l.value ?? ''">{{ l.text }}</strong>
      </li>
    </ul>
    <details class="cr-kit-chart-table">
      <summary>View data as table</summary>
      <table data-testid="chart-table">
        <caption class="cr-sr-only">{{ title }}</caption>
        <thead>
          <tr>
            <th scope="col">Time</th>
            <th v-for="s in series" :key="s.id" scope="col">{{ s.label }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!times.length"><td :colspan="series.length + 1">No data</td></tr>
          <tr v-for="t in times" :key="t">
            <th scope="row">{{ formatTime(t) }}</th>
            <td v-for="s in series" :key="s.id">{{ cell(s, t) }}</td>
          </tr>
        </tbody>
      </table>
    </details>
  </figure>
</template>
