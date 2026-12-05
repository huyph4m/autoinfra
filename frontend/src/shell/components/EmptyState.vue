<script setup lang="ts">
import ShellIcon from './ShellIcon.vue'

withDefaults(
  defineProps<{
    title: string
    description?: string
    icon?: string
  }>(),
  {
    description: '',
    icon: 'overview',
  },
)
</script>

<template>
  <div class="cr-empty-state" data-testid="empty-state">
    <div class="cr-module-icon" aria-hidden="true">
      <ShellIcon :name="icon" :size="20" />
    </div>
    <h2>{{ title }}</h2>
    <p v-if="description">{{ description }}</p>
    <div v-if="$slots.actions" style="margin-top: 8px; display: flex; gap: 8px">
      <slot name="actions" />
    </div>
  </div>
</template>
