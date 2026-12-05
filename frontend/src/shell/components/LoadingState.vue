<script setup lang="ts">
import { t } from '../i18n/strings'

withDefaults(
  defineProps<{
    label?: string
  }>(),
  {
    label: undefined,
  },
)
</script>

<template>
  <div class="cr-loading-state" role="status" aria-live="polite" data-testid="loading-state">
    <div class="cr-spinner" aria-hidden="true" />
    <span>{{ label ?? t('loading.default') }}</span>
  </div>
</template>
