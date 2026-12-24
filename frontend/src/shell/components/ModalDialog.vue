<script setup lang="ts">
import { ref, useId } from 'vue'
import { canTeleport, useOverlay } from '../composables/overlay'
import ShellIcon from './ShellIcon.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    wide?: boolean
    closeOnBackdrop?: boolean
    roleType?: 'dialog' | 'alertdialog'
    testId?: string
  }>(),
  {
    wide: false,
    closeOnBackdrop: true,
    roleType: 'dialog',
    testId: 'modal-dialog',
  },
)

const emit = defineEmits<{
  close: []
}>()

const titleId = `cr-modal-title-${useId()}`
const dialogEl = ref<HTMLElement | null>(null)

// Focus trap, Esc closes this layer only, inert background, focus restore (§8.6, UX-009).
useOverlay({
  open: () => props.open,
  element: dialogEl,
  onClose: () => emit('close'),
})
</script>

<template>
  <Teleport to="body" :disabled="!canTeleport">
    <div
      v-if="props.open"
      class="cr-modal-backdrop cr-overlay-root"
      @click.self="props.closeOnBackdrop ? emit('close') : undefined"
    >
      <div
        ref="dialogEl"
        class="cr-modal"
        :class="{ wide: props.wide }"
        :role="props.roleType"
        aria-modal="true"
        :aria-labelledby="titleId"
        :data-testid="props.testId"
        tabindex="-1"
      >
        <div class="cr-modal-header">
          <h2 :id="titleId">{{ props.title }}</h2>
          <button
            type="button"
            class="cr-btn cr-btn-sm cr-btn-ghost cr-btn-icon"
            aria-label="Close dialog"
            data-testid="modal-close"
            data-overlay-close="true"
            @click="emit('close')"
          >
            <ShellIcon name="close" :size="16" />
          </button>
        </div>
        <div class="cr-modal-body">
          <slot />
        </div>
        <div v-if="$slots.footer" class="cr-modal-footer">
          <slot name="footer" />
        </div>
      </div>
    </div>
  </Teleport>
</template>
