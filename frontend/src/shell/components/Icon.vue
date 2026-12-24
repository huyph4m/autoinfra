<script setup lang="ts">
import { computed } from 'vue'
import { hasIcon, resolveIconPath } from '../icons/iconPaths'

const props = withDefaults(
  defineProps<{
    name?: string
    size?: number
    /** Accessible name; when absent the icon is decorative (`aria-hidden`). */
    label?: string
    /** Glyph used when `name` is not in the set. */
    fallback?: string
    spin?: boolean
  }>(),
  {
    name: 'circle',
    size: 16,
    label: undefined,
    fallback: 'circle',
    spin: false,
  },
)

const d = computed(() => resolveIconPath(hasIcon(props.name) ? props.name : props.fallback))
// §9.7: 1.5 px stroke for in-content icons, 1.75 px for rail/top-bar (20 px) icons.
const strokeWidth = computed(() => (props.size >= 20 ? 1.75 : 1.5))
</script>

<template>
  <svg
    class="cr-icon"
    :class="{ 'cr-icon-spin': props.spin }"
    :width="props.size"
    :height="props.size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    :stroke-width="strokeWidth"
    stroke-linecap="round"
    stroke-linejoin="round"
    :role="props.label ? 'img' : undefined"
    :aria-label="props.label"
    :aria-hidden="props.label ? undefined : 'true'"
    focusable="false"
  >
    <path :d="d" vector-effect="non-scaling-stroke" />
  </svg>
</template>

<style>
.cr-icon {
  flex: none;
  vertical-align: middle;
}
.cr-icon-spin {
  animation: cr-spin 0.9s linear infinite;
}
</style>
