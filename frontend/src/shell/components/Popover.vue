<script setup lang="ts">
import { onBeforeUnmount, ref, useId, watch } from 'vue'
import { focusableWithin, useOverlay } from '../composables/overlay'

/**
 * Anchored popover / menu (§8.6): non-modal layer registered with the overlay manager, so Esc
 * closes only this layer and returns focus to its trigger. Click outside closes it without
 * stealing focus. With `menu`, arrow keys, Home and End move between items.
 */
const props = withDefaults(
  defineProps<{
    open: boolean
    align?: 'start' | 'end'
    menu?: boolean
    /** Panel role; menus with a header use `dialog` and nest a `role="menu"` list. */
    role?: 'menu' | 'dialog'
    label?: string
    panelClass?: string
    testId?: string
  }>(),
  {
    align: 'end',
    menu: false,
    role: undefined,
    label: undefined,
    panelClass: '',
    testId: undefined,
  },
)

const emit = defineEmits<{ 'update:open': [value: boolean] }>()

const rootEl = ref<HTMLElement | null>(null)
const panelEl = ref<HTMLElement | null>(null)
const panelId = `cr-popover-${useId()}`
let restoreOnClose = true

function setOpen(value: boolean, restore = true) {
  restoreOnClose = restore
  emit('update:open', value)
}

function toggle() {
  setOpen(!props.open)
}

function close(restore = true) {
  if (props.open) setOpen(false, restore)
}

useOverlay({
  open: () => props.open,
  element: panelEl,
  modal: false,
  onClose: () => close(true),
  restoreFocus: () => restoreOnClose,
  initialFocus: () => {
    const panel = panelEl.value
    if (!panel) return null
    const items = menuItems()
    return items[0] ?? focusableWithin(panel)[0] ?? panel
  },
})

function onPointerDown(event: PointerEvent) {
  const target = event.target as Node | null
  if (target && rootEl.value && !rootEl.value.contains(target)) close(false)
}

watch(
  () => props.open,
  (isOpen) => {
    if (typeof document === 'undefined') return
    if (isOpen) document.addEventListener('pointerdown', onPointerDown, true)
    else document.removeEventListener('pointerdown', onPointerDown, true)
  },
)

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('pointerdown', onPointerDown, true)
})

function menuItems(): HTMLElement[] {
  const panel = panelEl.value
  if (!panel) return []
  if (!props.menu) return []
  return Array.from(
    panel.querySelectorAll<HTMLElement>('[role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"]'),
  ).filter((el) => !el.hasAttribute('disabled') && el.getAttribute('aria-disabled') !== 'true')
}

function onPanelKeydown(event: KeyboardEvent) {
  if (!props.menu) return
  const items = menuItems()
  if (items.length === 0) return
  const index = items.indexOf(document.activeElement as HTMLElement)
  let next = -1
  if (event.key === 'ArrowDown') next = index < 0 ? 0 : (index + 1) % items.length
  else if (event.key === 'ArrowUp') next = index <= 0 ? items.length - 1 : index - 1
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = items.length - 1
  else if (event.key === 'Tab') {
    close(false)
    return
  }
  if (next >= 0) {
    event.preventDefault()
    items[next].focus()
  }
}

defineExpose({ toggle, close })
</script>

<template>
  <div ref="rootEl" class="cr-pop-anchor">
    <slot name="trigger" :open="props.open" :toggle="toggle" :panel-id="panelId" />
    <div
      v-if="props.open"
      :id="panelId"
      ref="panelEl"
      class="cr-popover"
      :class="[`is-${props.align}`, props.panelClass]"
      :role="props.role ?? (props.menu ? 'menu' : 'dialog')"
      :aria-label="props.label"
      :data-testid="props.testId"
      tabindex="-1"
      @keydown="onPanelKeydown"
    >
      <slot :close="close" />
    </div>
  </div>
</template>

<style>
.cr-pop-anchor {
  position: relative;
  display: inline-flex;
}
.cr-pop-anchor > .cr-popover {
  top: calc(100% + 6px);
}
.cr-pop-anchor > .cr-popover.is-end {
  right: 0;
}
.cr-pop-anchor > .cr-popover.is-start {
  left: 0;
}
</style>
