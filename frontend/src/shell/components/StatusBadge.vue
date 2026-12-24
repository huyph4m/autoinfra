<script setup lang="ts">
import { computed } from 'vue'
import Icon from './Icon.vue'
import {
  type BadgeEmphasis,
  type BadgeTone,
  formatBadgeLabel,
  resolveStatusMeta,
} from './statusMeta'

// StatusPill v2 (§8.4, §9.9): tone x emphasis, an icon and a text label (never colour-only).
const props = withDefaults(
  defineProps<{
    status: string
    tone?: BadgeTone
    label?: string
    /** `false` hides the leading glyph (e.g. compact chips that already carry an icon). */
    dot?: boolean
    emphasis?: BadgeEmphasis
    icon?: string
  }>(),
  {
    tone: undefined,
    label: undefined,
    dot: true,
    emphasis: undefined,
    icon: undefined,
  },
)

const meta = computed(() => resolveStatusMeta(props.status, props.tone))
const resolvedTone = computed(() => meta.value.tone)
const resolvedEmphasis = computed(() => props.emphasis ?? meta.value.emphasis)
const glyph = computed(() => props.icon ?? meta.value.icon)
const displayLabel = computed(() => formatBadgeLabel(props.status, props.label))
</script>

<template>
  <span
    class="cr-status-badge"
    :class="[`cr-tone-${resolvedTone}`, `is-${resolvedEmphasis}`]"
    :data-status="props.status"
    data-testid="status-badge"
  >
    <template v-if="props.dot">
      <span v-if="meta.live" class="cr-live-pulse" aria-hidden="true" />
      <Icon v-else :name="glyph" :size="12" :spin="glyph === 'spinner'" />
    </template>
    <span>{{ displayLabel }}</span>
  </span>
</template>
