<script setup lang="ts">
import { computed } from 'vue'
import { canTeleport } from '../composables/overlay'
import { useToasts } from '../composables/toasts'
import Icon from './Icon.vue'

const { toasts, dismiss } = useToasts()

// Toast v2 (§8.6): errors announce assertively and persist with their stable code.
const urgent = computed(() => toasts.value.filter((t) => t.tone === 'error'))
const calm = computed(() => toasts.value.filter((t) => t.tone !== 'error'))

function iconFor(tone: string): string {
  if (tone === 'success') return 'check-circle'
  if (tone === 'warning') return 'alert-triangle'
  if (tone === 'error') return 'x-circle'
  return 'info'
}
</script>

<template>
  <Teleport to="body" :disabled="!canTeleport">
    <div class="cr-toast-stack cr-overlay-root" data-testid="shell-toast-host">
      <div role="region" aria-label="Notifications" aria-live="polite" class="cr-toast-region">
        <div
          v-for="item in calm"
          :key="item.id"
          class="cr-toast-item"
          :class="`tone-${item.tone}`"
          data-testid="shell-toast"
        >
          <Icon :name="iconFor(item.tone)" :size="16" />
          <div class="cr-toast-content">
            <span data-testid="shell-toast-message">{{ item.message }}</span>
            <code v-if="item.code" class="cr-error-code" data-testid="shell-toast-code">{{ item.code }}</code>
            <span v-if="item.durationMs === 0" class="cr-toast-persist">Stays until dismissed</span>
          </div>
          <button
            type="button"
            class="cr-btn cr-btn-sm cr-btn-ghost cr-btn-icon"
            aria-label="Dismiss notification"
            @click="dismiss(item.id)"
          >
            <Icon name="close" :size="14" />
          </button>
        </div>
      </div>
      <div role="alert" aria-live="assertive" class="cr-toast-region">
        <div
          v-for="item in urgent"
          :key="item.id"
          class="cr-toast-item tone-error"
          data-testid="shell-toast"
        >
          <Icon :name="iconFor(item.tone)" :size="16" />
          <div class="cr-toast-content">
            <span data-testid="shell-toast-message">{{ item.message }}</span>
            <code v-if="item.code" class="cr-error-code" data-testid="shell-toast-code">{{ item.code }}</code>
            <span v-if="item.durationMs === 0" class="cr-toast-persist">Stays until dismissed</span>
          </div>
          <button
            type="button"
            class="cr-btn cr-btn-sm cr-btn-ghost cr-btn-icon"
            aria-label="Dismiss notification"
            @click="dismiss(item.id)"
          >
            <Icon name="close" :size="14" />
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
