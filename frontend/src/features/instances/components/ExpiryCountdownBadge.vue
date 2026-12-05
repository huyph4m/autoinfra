<script setup lang="ts">
import { computed } from 'vue'
import { StatusBadge } from '../../../shell'
import { DEFAULT_EXPIRY_WARNING_MINUTES, computeExpiryCountdown } from '../utils'

const props = withDefaults(
  defineProps<{
    expiresAt: string | null | undefined
    instanceState: string
    nowMs: number
    warningThresholdMinutes?: number
  }>(),
  {
    warningThresholdMinutes: DEFAULT_EXPIRY_WARNING_MINUTES,
  },
)

const countdown = computed(() =>
  computeExpiryCountdown(
    props.expiresAt,
    props.instanceState,
    props.nowMs,
    props.warningThresholdMinutes,
  ),
)
</script>

<template>
  <div style="display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap" data-testid="expiry-countdown-wrap">
    <span
      style="font-family: var(--cr-mono); font-size: 12.5px; font-weight: 600"
      data-testid="expiry-countdown"
    >
      {{ countdown.label }}
    </span>
    <StatusBadge
      v-if="countdown.warningBadge"
      :status="countdown.status === 'expired' ? 'failed' : 'expiring'"
      :tone="countdown.tone"
      :label="countdown.status === 'expired' ? 'Expired' : 'Expiring soon'"
      data-testid="expiry-warning-badge"
    />
  </div>
</template>
