<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'
import ShellIcon from './ShellIcon.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    subtitle?: string
    testId?: string
  }>(),
  {
    subtitle: '',
    testId: 'slide-drawer',
  },
)

const emit = defineEmits<{
  close: []
}>()

const titleId = `cr-drawer-title-${useId()}`
const drawerEl = ref<HTMLElement | null>(null)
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
      const focusable = drawerEl.value?.querySelector<HTMLElement>(
        'input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled)',
      )
      ;(focusable ?? drawerEl.value)?.focus()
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
  <div v-if="props.open" class="cr-drawer-backdrop" @click.self="emit('close')">
    <div
      ref="drawerEl"
      class="cr-drawer"
      role="dialog"
      aria-modal="true"
      :aria-labelledby="titleId"
      :data-testid="props.testId"
      tabindex="-1"
    >
      <div class="cr-drawer-header">
        <div style="min-width: 0; flex: 1">
          <h2 :id="titleId">{{ props.title }}</h2>
          <p v-if="props.subtitle" class="cr-field-desc" style="margin-top: 2px">
            {{ props.subtitle }}
          </p>
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-sm cr-btn-ghost"
          aria-label="Close drawer"
          data-testid="drawer-close"
          @click="emit('close')"
        >
          <ShellIcon name="close" :size="16" />
        </button>
      </div>
      <div class="cr-drawer-body">
        <slot />
      </div>
      <div v-if="$slots.footer" class="cr-drawer-footer">
        <slot name="footer" />
      </div>
    </div>
  </div>
</template>
