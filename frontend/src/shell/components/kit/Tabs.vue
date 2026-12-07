<script setup lang="ts">
import { computed, nextTick, ref, useId } from 'vue'
import { type TabItem, moveIndex, navKeyFor } from './kitLogic'

const props = defineProps<{ tabs: TabItem[]; modelValue: string; label?: string }>()
const emit = defineEmits<{ 'update:modelValue': [id: string] }>()
const uid = useId()
const buttons = ref<HTMLElement[]>([])

const activeIndex = computed(() => Math.max(0, props.tabs.findIndex((t) => t.id === props.modelValue)))
const tabId = (id: string) => `cr-tab-${uid}-${id}`
const panelId = (id: string) => `cr-tabpanel-${uid}-${id}`

async function select(i: number, focus: boolean) {
  const tab = props.tabs[i]
  if (!tab || tab.disabled) return
  emit('update:modelValue', tab.id)
  if (focus) {
    await nextTick()
    buttons.value[i]?.focus()
  }
}

function onKey(e: KeyboardEvent) {
  const move = navKeyFor(e.key, 'horizontal')
  if (!move) return
  e.preventDefault()
  const i = moveIndex(activeIndex.value, move, props.tabs.map((t) => !!t.disabled))
  if (i >= 0) void select(i, true)
}
</script>

<template>
  <div class="cr-kit-tabs" data-testid="tabs">
    <div class="cr-kit-tablist" role="tablist" :aria-label="label" aria-orientation="horizontal" @keydown="onKey">
      <button
        v-for="(tab, i) in tabs"
        :id="tabId(tab.id)"
        :key="tab.id"
        ref="buttons"
        type="button"
        role="tab"
        class="cr-kit-tab"
        :aria-selected="i === activeIndex"
        :aria-controls="panelId(tab.id)"
        :tabindex="i === activeIndex ? 0 : -1"
        :disabled="tab.disabled"
        :data-testid="`tab-${tab.id}`"
        @click="select(i, false)"
      >
        <span>{{ tab.label }}</span>
        <span v-if="tab.count !== undefined" class="cr-kit-tab-count" data-testid="tab-count">{{ tab.count }}</span>
      </button>
    </div>
    <div
      v-for="(tab, i) in tabs"
      v-show="i === activeIndex"
      :id="panelId(tab.id)"
      :key="tab.id"
      role="tabpanel"
      class="cr-kit-tabpanel"
      :aria-labelledby="tabId(tab.id)"
      tabindex="0"
    >
      <slot v-if="i === activeIndex" :name="tab.id" />
    </div>
  </div>
</template>
