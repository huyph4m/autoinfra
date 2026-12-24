<script setup lang="ts">
// Live indicator (§8.7): connection state in words plus a dot, never colour alone.
const props = withDefaults(
  defineProps<{ state?: 'live' | 'reconnecting' | 'paused' | 'stale' | 'idle'; label: string; testId?: string }>(),
  { state: 'live', testId: undefined },
)
</script>

<template>
  <span class="cr-live" :class="`is-${props.state}`" role="status" :data-testid="props.testId">
    <span class="cr-live-dot" aria-hidden="true" />
    <span>{{ props.label }}</span>
  </span>
</template>
