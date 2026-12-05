<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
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
let previouslyFocused: HTMLElement | null = null

function onKeyDown(e: KeyboardEvent) {
  if (!props.open) return
  if (e.key === 'Escape') {
    e.stopPropagation()
    emit('close')
  }
}

watch(
  () => props.open,
  async (isOpen) => {
    if (typeof document === 'undefined') return
    if (isOpen) {
      previouslyFocused = document.activeElement as HTMLElement | null
      window.addEventListener('keydown', onKeyDown)
      await nextTick()
      const focusable = dialogEl.value?.querySelector<HTMLElement>(
        'input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled)',
      )
      ;(focusable ?? dialogEl.value)?.focus()
    } else {
      window.removeEventListener('keydown', onKeyDown)
      previouslyFocused?.focus?.()
      previouslyFocused = null
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('keydown', onKeyDown)
  }
})
</script>

<template>
  <div
    v-if="props.open"
    class="cr-modal-backdrop"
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
          class="cr-btn cr-btn-sm cr-btn-ghost"
          aria-label="Close dialog"
          data-testid="modal-close"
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
</template>
