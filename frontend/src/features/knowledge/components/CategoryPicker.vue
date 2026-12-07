<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { FormField } from '../../../shell'
import { TAG_PATTERN } from '../model/uploadValidation'

const ADD_NEW_SENTINEL = '__add_new__'
const DEFAULT_CATEGORIES = [
  'detection',
  'prevention',
  'training',
  'poc',
  'incident-response',
  'general',
] as const

const props = withDefaults(
  defineProps<{
    modelValue: string
    categories?: readonly string[]
    label?: string
    required?: boolean
    help?: string
    error?: string
    code?: string
    selectTestId?: string
    newInputTestId?: string
  }>(),
  {
    categories: () => [],
    label: 'Category',
    required: true,
    help: 'Choose an existing category or add a new lowercase slug.',
    error: '',
    code: '',
    selectTestId: 'category-picker-select',
    newInputTestId: 'category-picker-new-input',
  },
)

const emit = defineEmits<{
  'update:modelValue': [category: string]
}>()

const customCategories = ref<string[]>([])
const addingNew = ref(false)
const newCategoryDraft = ref('')
const localAddError = ref('')
const localAddCode = ref('')

const availableCategories = computed<string[]>(() => {
  const set = new Set<string>(DEFAULT_CATEGORIES)
  for (const c of props.categories) {
    if (c && TAG_PATTERN.test(c)) set.add(c)
  }
  for (const c of customCategories.value) {
    if (c && TAG_PATTERN.test(c)) set.add(c)
  }
  if (props.modelValue && TAG_PATTERN.test(props.modelValue)) {
    set.add(props.modelValue)
  }
  return Array.from(set).sort()
})

const selectValue = computed(() => {
  if (addingNew.value) return ADD_NEW_SENTINEL
  return props.modelValue
})

watch(
  () => props.modelValue,
  (val) => {
    if (val && availableCategories.value.includes(val) && !addingNew.value) {
      localAddError.value = ''
      localAddCode.value = ''
    }
  },
)

function onSelectChange(event: Event) {
  const chosen = (event.target as HTMLSelectElement).value
  localAddError.value = ''
  localAddCode.value = ''
  if (chosen === ADD_NEW_SENTINEL) {
    addingNew.value = true
    newCategoryDraft.value = ''
    return
  }
  addingNew.value = false
  emit('update:modelValue', chosen)
}

function commitNewCategory() {
  const normalized = newCategoryDraft.value.trim().toLowerCase()
  if (!normalized || !TAG_PATTERN.test(normalized)) {
    localAddError.value =
      'Category must start with a lowercase letter or digit and use only a-z, 0-9, ., _, or - (max 40 chars).'
    localAddCode.value = 'category_invalid'
    return
  }
  if (!customCategories.value.includes(normalized)) {
    customCategories.value = [...customCategories.value, normalized]
  }
  localAddError.value = ''
  localAddCode.value = ''
  addingNew.value = false
  emit('update:modelValue', normalized)
}

function cancelNewCategory() {
  addingNew.value = false
  localAddError.value = ''
  localAddCode.value = ''
  if (!props.modelValue && availableCategories.value.length > 0) {
    emit('update:modelValue', availableCategories.value[0]!)
  }
}
</script>

<template>
  <div class="kc-category-picker">
    <FormField
      v-slot="{ id, describedby, invalid, required: isReq }"
      :label="props.label"
      :required="props.required"
      :help="props.help"
      :error="props.error"
      :code="props.code"
    >
      <select
        :id="id"
        :value="selectValue"
        class="cr-select"
        :class="{ invalid }"
        :aria-describedby="describedby"
        :aria-invalid="invalid || undefined"
        :required="isReq"
        :data-testid="props.selectTestId"
        @change="onSelectChange"
      >
        <option v-for="cat in availableCategories" :key="cat" :value="cat">
          {{ cat }}
        </option>
        <option :value="ADD_NEW_SENTINEL">+ Add new category…</option>
      </select>
    </FormField>

    <div v-if="addingNew" class="kc-category-add-box" data-testid="category-add-new-box">
      <FormField
        v-slot="{ id, describedby, invalid }"
        label="New category slug"
        required
        help="Lowercase letters, digits, '.', '_', or '-' (e.g. cloud-security)."
        :error="localAddError"
        :code="localAddCode"
      >
        <div style="display: flex; gap: 8px; width: 100%">
          <input
            :id="id"
            v-model="newCategoryDraft"
            type="text"
            maxlength="40"
            class="cr-input"
            :class="{ invalid }"
            :aria-describedby="describedby"
            :aria-invalid="invalid || undefined"
            placeholder="e.g. cloud-security"
            :data-testid="props.newInputTestId"
            @keydown.enter.prevent="commitNewCategory"
            @keydown.escape.prevent="cancelNewCategory"
          />
          <button
            type="button"
            class="cr-btn cr-btn-primary"
            data-testid="category-add-confirm-btn"
            @click="commitNewCategory"
          >
            Add
          </button>
          <button
            type="button"
            class="cr-btn"
            data-testid="category-add-cancel-btn"
            @click="cancelNewCategory"
          >
            Cancel
          </button>
        </div>
      </FormField>
    </div>
  </div>
</template>
