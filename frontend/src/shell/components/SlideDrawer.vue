<script setup lang="ts">
import { ref, useId } from 'vue'
import { canTeleport, useOverlay } from '../composables/overlay'
import ShellIcon from './ShellIcon.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    subtitle?: string
    testId?: string
    size?: 'sm' | 'md' | 'lg'
  }>(),
  {
    subtitle: '',
    testId: 'slide-drawer',
    size: 'md',
  },
)

const emit = defineEmits<{
  close: []
}>()

const titleId = `cr-drawer-title-${useId()}`
const drawerEl = ref<HTMLElement | null>(null)

useOverlay({
  open: () => props.open,
  element: drawerEl,
  onClose: () => emit('close'),
})
</script>

<template>
  <Teleport to="body" :disabled="!canTeleport">
    <div v-if="props.open" class="cr-drawer-backdrop cr-overlay-root" @click.self="emit('close')">
      <div
        ref="drawerEl"
        class="cr-drawer"
        :class="`is-${props.size}`"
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
            class="cr-btn cr-btn-sm cr-btn-ghost cr-btn-icon"
            aria-label="Close drawer"
            data-testid="drawer-close"
            data-overlay-close="true"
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
  </Teleport>
</template>
