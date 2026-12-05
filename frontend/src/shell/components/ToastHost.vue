<script setup lang="ts">
import { useToasts } from '../composables/toasts'
import ShellIcon from './ShellIcon.vue'

const { toasts, dismiss } = useToasts()

function iconFor(tone: string): string {
  if (tone === 'success') return 'check'
  if (tone === 'warning') return 'warning'
  if (tone === 'error') return 'error'
  return 'info'
}
</script>

<template>
  <div
    class="cr-toast-stack"
    role="region"
    aria-label="Notifications"
    aria-live="polite"
    data-testid="shell-toast-host"
  >
    <div
      v-for="item in toasts"
      :key="item.id"
      class="cr-toast-item"
      :class="`tone-${item.tone}`"
      data-testid="shell-toast"
    >
      <ShellIcon :name="iconFor(item.tone)" :size="17" />
      <div class="cr-toast-content">
        <code v-if="item.code" class="cr-error-code" data-testid="shell-toast-code">
          {{ item.code }}
        </code>
        <span data-testid="shell-toast-message">{{ item.message }}</span>
      </div>
      <button
        type="button"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        aria-label="Dismiss notification"
        @click="dismiss(item.id)"
      >
        <ShellIcon name="close" :size="14" />
      </button>
    </div>
  </div>
</template>
