<script setup lang="ts">
import { computed } from 'vue'
import { type BadgeTone, formatBadgeLabel, resolveBadgeTone } from './statusMeta'

const props = withDefaults(
  defineProps<{
    status: string
    tone?: BadgeTone
    label?: string
    dot?: boolean
  }>(),
  {
    tone: undefined,
    label: undefined,
    dot: true,
  },
)

const resolvedTone = computed(() => resolveBadgeTone(props.status, props.tone))
const displayLabel = computed(() => formatBadgeLabel(props.status, props.label))
</script>

<template>
  <span
    class="cr-status-badge"
    :class="`cr-tone-${resolvedTone}`"
    :data-status="props.status"
    data-testid="status-badge"
  >
    <span v-if="props.dot" class="cr-status-dot" aria-hidden="true" />
    <span>{{ displayLabel }}</span>
  </span>
</template>
