<script setup lang="ts">
import { ref } from 'vue'
import Icon from './Icon.vue'
import Popover from './Popover.vue'

/**
 * Overflow menu (§8.5): row and object actions behind one labelled "More actions" button.
 * Danger items are listed last, separated, and tinted (never filled); the action itself must
 * still go through ConfirmDialog (G9).
 */
export interface OverflowAction {
  id: string
  label: string
  icon?: string
  danger?: boolean
  disabled?: boolean
  /** Inline reason shown for disabled items (G2). */
  reason?: string
  testId?: string
}

const props = withDefaults(
  defineProps<{
    actions: readonly OverflowAction[]
    label?: string
    testId?: string
    size?: 'sm' | 'md'
    /** Visible text next to the icon (command bars); the accessible name stays `label`. */
    buttonText?: string
  }>(),
  {
    label: 'More actions',
    buttonText: undefined,
    testId: undefined,
    size: 'sm',
  },
)

const emit = defineEmits<{ select: [id: string] }>()
const open = ref(false)

function choose(action: OverflowAction, close: (restore?: boolean) => void) {
  if (action.disabled) return
  close(true)
  emit('select', action.id)
}
</script>

<template>
  <Popover v-model:open="open" menu align="end" :label="props.label">
    <template #trigger="{ toggle, open: isOpen, panelId }">
      <button
        type="button"
        class="cr-btn cr-btn-ghost"
        :class="{ 'cr-btn-sm': props.size === 'sm', 'cr-btn-icon': !props.buttonText }"
        :aria-label="props.label"
        aria-haspopup="menu"
        :aria-expanded="isOpen"
        :aria-controls="isOpen ? panelId : undefined"
        :data-testid="props.testId"
        @click.stop="toggle"
      >
        <Icon name="more" :size="16" />
        <span v-if="props.buttonText" aria-hidden="true">{{ props.buttonText }}</span>
      </button>
    </template>
    <template #default="{ close }">
      <template v-for="(action, index) in props.actions" :key="action.id">
        <div
          v-if="action.danger && index > 0 && !props.actions[index - 1].danger"
          class="cr-popover-sep"
          role="separator"
        />
        <button
          type="button"
          role="menuitem"
          class="cr-menu-item"
          :class="{ 'is-danger': action.danger }"
          :aria-disabled="action.disabled ? 'true' : undefined"
          :data-testid="action.testId"
          @click.stop="choose(action, close)"
        >
          <Icon v-if="action.icon" :name="action.icon" :size="16" />
          <span>{{ action.label }}</span>
          <span v-if="action.disabled && action.reason" class="cr-menu-item-meta">{{ action.reason }}</span>
        </button>
      </template>
    </template>
  </Popover>
</template>
