<script setup lang="ts">
import { computed, nextTick, ref, useId } from 'vue'
import { addTag, filterSuggestions, removeTag } from './kitLogic'

const props = withDefaults(
  defineProps<{
    modelValue: string[]
    suggestions?: string[]
    label: string
    max?: number
    placeholder?: string
    inputId?: string
  }>(),
  { suggestions: () => [], max: Number.POSITIVE_INFINITY, placeholder: '', inputId: undefined },
)
const emit = defineEmits<{ 'update:modelValue': [tags: string[]] }>()

const uid = useId()
const query = ref('')
const open = ref(false)
const active = ref(-1)
const input = ref<HTMLInputElement | null>(null)
const listId = `cr-tag-list-${uid}`
const id = computed(() => props.inputId ?? `cr-tag-input-${uid}`)
const options = computed(() => filterSuggestions(props.suggestions, props.modelValue, query.value))
const showList = computed(() => open.value && options.value.length > 0)
const optionId = (i: number) => `${listId}-opt-${i}`
const status = ref('')

function commit(raw: string) {
  const next = addTag(props.modelValue, raw, props.max)
  if (next.length !== props.modelValue.length) {
    emit('update:modelValue', next)
    status.value = `Added ${raw.trim()}`
  }
  query.value = ''
  active.value = -1
}

function drop(tag: string) {
  emit('update:modelValue', removeTag(props.modelValue, tag))
  status.value = `Removed ${tag}`
  void nextTick(() => input.value?.focus())
}

function onKey(e: KeyboardEvent) {
  switch (e.key) {
    case 'ArrowDown':
      e.preventDefault()
      open.value = true
      if (options.value.length) active.value = (active.value + 1) % options.value.length
      break
    case 'ArrowUp':
      e.preventDefault()
      if (options.value.length) active.value = (active.value - 1 + options.value.length) % options.value.length
      break
    case 'Enter':
    case ',':
      e.preventDefault()
      if (showList.value && active.value >= 0) commit(options.value[active.value])
      else commit(query.value)
      break
    case 'Escape':
      open.value = false
      active.value = -1
      break
    case 'Backspace':
      if (query.value === '' && props.modelValue.length) drop(props.modelValue[props.modelValue.length - 1])
      break
  }
}
</script>

<template>
  <div class="cr-kit-tags" data-testid="tag-input">
    <ul class="cr-kit-chips" role="list" :aria-label="`${label} selected`">
      <li v-for="tag in modelValue" :key="tag" class="cr-kit-chip" data-testid="tag-chip">
        <span>{{ tag }}</span>
        <button type="button" class="cr-kit-chip-x" :aria-label="`Remove ${tag}`" @click="drop(tag)">×</button>
      </li>
    </ul>
    <input
      :id="id"
      ref="input"
      v-model="query"
      class="cr-input"
      type="text"
      role="combobox"
      autocomplete="off"
      :placeholder="placeholder"
      :disabled="modelValue.length >= max"
      :aria-label="inputId ? undefined : label"
      aria-autocomplete="list"
      :aria-expanded="showList"
      :aria-controls="listId"
      :aria-activedescendant="showList && active >= 0 ? optionId(active) : undefined"
      data-testid="tag-input-field"
      @keydown="onKey"
      @input="open = true"
      @focus="open = true"
      @blur="open = false"
    />
    <ul v-show="showList" :id="listId" class="cr-kit-suggest" role="listbox" :aria-label="`${label} suggestions`">
      <li
        v-for="(opt, i) in options"
        :id="optionId(i)"
        :key="opt"
        role="option"
        class="cr-kit-suggest-opt"
        :class="{ 'is-active': i === active }"
        :aria-selected="i === active"
        @mousedown.prevent="commit(opt)"
      >
        {{ opt }}
      </li>
    </ul>
    <span class="cr-sr-only" role="status" aria-live="polite">{{ status }}</span>
  </div>
</template>
