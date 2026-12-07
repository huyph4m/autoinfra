<script setup lang="ts">
import { nextTick, ref, useId } from 'vue'
import { type SplitAction, moveIndex, navKeyFor } from './kitLogic'

const props = withDefaults(
  defineProps<{ label: string; actions: SplitAction[]; disabled?: boolean; menuLabel?: string; tone?: 'primary' | 'default' }>(),
  { disabled: false, menuLabel: 'More actions', tone: 'primary' },
)
const emit = defineEmits<{ primary: []; select: [id: string] }>()

const uid = useId()
const open = ref(false)
const items = ref<HTMLElement[]>([])
const toggleBtn = ref<HTMLElement | null>(null)
const menuId = `cr-split-${uid}`

async function openMenu(index: 'first' | 'last') {
  if (props.disabled) return
  open.value = true
  await nextTick()
  const dis = props.actions.map((a) => !!a.disabled)
  const i = moveIndex(0, index, dis)
  items.value[i]?.focus()
}

async function close(refocus: boolean) {
  open.value = false
  if (refocus) {
    await nextTick()
    toggleBtn.value?.focus()
  }
}

function onToggleKey(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    void openMenu('first')
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    void openMenu('last')
  }
}

function onMenuKey(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    e.preventDefault()
    void close(true)
    return
  }
  if (e.key === 'Tab') {
    open.value = false
    return
  }
  const move = navKeyFor(e.key, 'vertical')
  if (!move) return
  e.preventDefault()
  const current = items.value.findIndex((el) => el === document.activeElement)
  const i = moveIndex(current < 0 ? 0 : current, move, props.actions.map((a) => !!a.disabled))
  if (i >= 0) items.value[i]?.focus()
}

function choose(a: SplitAction) {
  if (a.disabled) return
  emit('select', a.id)
  void close(true)
}
</script>

<template>
  <div class="cr-kit-split" data-testid="split-button" @focusout="(e: FocusEvent) => { if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node | null)) open = false }">
    <button
      type="button"
      class="cr-btn cr-kit-split-main"
      :class="tone === 'primary' ? 'cr-btn-primary' : ''"
      :disabled="disabled"
      data-testid="split-primary"
      @click="emit('primary')"
    >
      {{ label }}
    </button>
    <button
      ref="toggleBtn"
      type="button"
      class="cr-btn cr-kit-split-toggle"
      :class="tone === 'primary' ? 'cr-btn-primary' : ''"
      :disabled="disabled"
      aria-haspopup="menu"
      :aria-expanded="open"
      :aria-controls="menuId"
      :aria-label="menuLabel"
      data-testid="split-toggle"
      @click="open ? close(false) : openMenu('first')"
      @keydown="onToggleKey"
    >
      <span aria-hidden="true">▾</span>
    </button>
    <ul v-show="open" :id="menuId" class="cr-kit-menu" role="menu" :aria-label="menuLabel" @keydown="onMenuKey">
      <li v-for="a in actions" :key="a.id" role="none">
        <button
          ref="items"
          type="button"
          role="menuitem"
          class="cr-kit-menu-item"
          tabindex="-1"
          :disabled="a.disabled"
          :data-testid="`split-item-${a.id}`"
          @click="choose(a)"
        >
          {{ a.label }}
        </button>
      </li>
    </ul>
  </div>
</template>
