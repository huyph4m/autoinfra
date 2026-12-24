<script setup lang="ts">
import { computed, useId } from 'vue'
import { formatValue, meterModel } from './kitLogic'

const props = withDefaults(
  defineProps<{
    label: string
    used: number
    capacity: number
    unit?: string
    marker?: number | null
    markerLabel?: string
    warnAt?: number
    dangerAt?: number
    /** §9.9: measured on a simulated platform — the track is hatched violet. */
    simulated?: boolean
  }>(),
  { unit: '', marker: null, markerLabel: 'Marker', warnAt: 0.75, dangerAt: 0.9, simulated: false },
)
const hatchId = `cr-meter-hatch-${useId()}`
const SVG_W = 200
const SVG_H = 12
const model = computed(() =>
  meterModel(props.used, props.capacity, { marker: props.marker, warnAt: props.warnAt, dangerAt: props.dangerAt }),
)
const known = computed(() => Number.isFinite(props.used) && Number.isFinite(props.capacity) && props.capacity > 0)
const text = computed(() =>
  known.value
    ? `${formatValue(props.used, props.unit)} of ${formatValue(props.capacity, props.unit)} (${model.value.percent}%)`
    : 'Capacity unknown',
)
const warnX = computed(() => Math.max(0, Math.min(1, props.warnAt)) * SVG_W)
const dangerX = computed(() => Math.max(0, Math.min(1, props.dangerAt)) * SVG_W)
</script>

<template>
  <div class="cr-kit-meter" :class="[`is-${model.level}`, { 'is-sim': simulated }]" data-testid="meter-bar">
    <div class="cr-kit-meter-head">
      <span class="cr-kit-meter-label">{{ label }}</span>
      <span class="cr-kit-meter-text" data-testid="meter-text">{{ text }}</span>
    </div>
    <div
      class="cr-kit-meter-track"
      role="meter"
      :aria-label="label"
      aria-valuemin="0"
      :aria-valuemax="known ? capacity : 1"
      :aria-valuenow="known ? Math.min(used, capacity) : 1"
      :aria-valuetext="simulated ? `${text}, simulated` : text"
    >
      <svg
        class="cr-kit-meter-svg"
        :viewBox="`0 0 ${SVG_W} ${SVG_H}`"
        preserveAspectRatio="none"
        aria-hidden="true"
        focusable="false"
      >
        <defs v-if="simulated">
          <pattern :id="hatchId" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="2" height="5" class="cr-kit-meter-hatch" />
          </pattern>
        </defs>
        <rect x="0" y="2" :width="SVG_W" height="8" rx="4" class="cr-kit-meter-bg" />
        <rect v-if="simulated" x="0" y="2" :width="SVG_W" height="8" rx="4" :fill="`url(#${hatchId})`" />
        <rect x="0" y="2" :width="model.ratio * SVG_W" height="8" rx="4" class="cr-kit-meter-fill-svg" />
        <line :x1="warnX" :x2="warnX" y1="1" y2="11" class="cr-kit-meter-threshold" data-testid="meter-warn-tick" />
        <line :x1="dangerX" :x2="dangerX" y1="1" y2="11" class="cr-kit-meter-threshold" data-testid="meter-danger-tick" />
        <line
          v-if="model.markerRatio !== null"
          :x1="model.markerRatio * SVG_W"
          :x2="model.markerRatio * SVG_W"
          y1="0"
          :y2="SVG_H"
          class="cr-kit-meter-marker-svg"
          data-testid="meter-marker"
        />
      </svg>
    </div>
    <p class="cr-kit-meter-level" data-testid="meter-level">
      <span class="cr-kit-dot" :class="`is-${model.level}`" aria-hidden="true" />
      {{ model.level === 'danger' ? 'Critical' : model.level === 'warning' ? 'High' : 'Normal' }}<template v-if="model.over"> (over capacity)</template
      ><template v-if="model.markerRatio !== null"> · {{ markerLabel }} {{ formatValue(marker, unit) }}</template>
    </p>
    <table class="cr-sr-only" data-testid="meter-table">
      <caption>{{ label }}</caption>
      <thead>
        <tr>
          <th scope="col">Used</th>
          <th scope="col">Capacity</th>
          <th scope="col">Percent</th>
          <th v-if="model.markerRatio !== null" scope="col">{{ markerLabel }}</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>{{ formatValue(used, unit) }}</td>
          <td>{{ known ? formatValue(capacity, unit) : '—' }}</td>
          <td>{{ known ? `${model.percent}%` : '—' }}</td>
          <td v-if="model.markerRatio !== null">{{ formatValue(marker, unit) }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
