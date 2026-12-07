<script setup lang="ts">
import { ref, useId, watch } from 'vue'
import {
  ErrorBanner,
  FormField,
  ModalDialog,
  TagInput,
  useToasts,
} from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import { type FieldErrorMap, extractFieldErrorsFromApiError } from '../model/fieldErrors'
import type { DifficultyLevel, EntryView } from '../model/types'
import { TAG_PATTERN, validateTagList } from '../model/uploadValidation'
import CategoryPicker from './CategoryPicker.vue'

const props = withDefaults(
  defineProps<{
    open: boolean
    entry: EntryView
    knownCategories?: readonly string[]
    knownTags?: readonly string[]
    knownProducts?: readonly string[]
  }>(),
  {
    knownCategories: () => [],
    knownTags: () => [],
    knownProducts: () => [],
  },
)

const emit = defineEmits<{
  close: []
  published: [entry: EntryView]
}>()

const toasts = useToasts()
const checkboxId = useId()

const title = ref('')
const summary = ref('')
const category = ref('')
const tags = ref<string[]>([])
const products = ref<string[]>([])
const difficulty = ref<DifficultyLevel>('intermediate')
const durationMinutes = ref('')
const vcpu = ref('0')
const memoryMb = ref('0')
const storageGb = ref('0')
const changeNote = ref('')
const useLatestRevision = ref(false)

const saving = ref(false)
const fieldErrors = ref<FieldErrorMap>({})

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) return
    fieldErrors.value = {}
    title.value = props.entry.title
    summary.value = props.entry.summary
    category.value = props.entry.category
    tags.value = [...props.entry.tags]
    products.value = [...props.entry.products]
    difficulty.value = (
      ['beginner', 'intermediate', 'advanced', 'expert'].includes(props.entry.difficulty)
        ? props.entry.difficulty
        : 'intermediate'
    ) as DifficultyLevel
    durationMinutes.value =
      props.entry.estimated_duration_minutes !== null
        ? String(props.entry.estimated_duration_minutes)
        : ''
    vcpu.value = String(props.entry.estimated_resources.vcpu)
    memoryMb.value = String(props.entry.estimated_resources.memory_mb)
    storageGb.value = String(props.entry.estimated_resources.storage_gb)
    changeNote.value = ''
    useLatestRevision.value = false
  },
  { immediate: true },
)

async function onSubmit() {
  fieldErrors.value = {}

  if (!title.value.trim()) {
    fieldErrors.value = { title: { code: 'title_blank', message: 'Title is required.' } }
    return
  }
  const cat = category.value.trim().toLowerCase()
  if (!TAG_PATTERN.test(cat)) {
    fieldErrors.value = {
      category: {
        code: 'category_invalid',
        message: 'Category must match lowercase slug format (a-z, 0-9, ., _, -).',
      },
    }
    return
  }
  const tagCheck = validateTagList(tags.value)
  if (tagCheck.invalid.length > 0) {
    fieldErrors.value = {
      tags: { code: 'tag_invalid', message: `Invalid tag(s): ${tagCheck.invalid.join(', ')}` },
    }
    return
  }
  const prodCheck = validateTagList(products.value)
  if (prodCheck.invalid.length > 0) {
    fieldErrors.value = {
      products: {
        code: 'product_invalid',
        message: `Invalid product(s): ${prodCheck.invalid.join(', ')}`,
      },
    }
    return
  }

  let parsedDuration: number | null = null
  const durRaw = String(durationMinutes.value ?? '').trim()
  if (durRaw) {
    const n = Number.parseInt(durRaw, 10)
    if (!Number.isFinite(n) || n < 1) {
      fieldErrors.value = {
        estimated_duration_minutes: {
          code: 'duration_invalid',
          message: 'Duration must be at least 1 minute or left empty.',
        },
      }
      return
    }
    parsedDuration = n
  }

  saving.value = true
  try {
    const updated = await knowledgeApi.publishNewVersion(props.entry.id, {
      title: title.value.trim(),
      summary: summary.value.trim(),
      category: cat,
      tags: tagCheck.valid,
      products: prodCheck.valid,
      difficulty: difficulty.value,
      estimated_duration_minutes: parsedDuration,
      estimated_resources: {
        vcpu: Math.max(0, Math.trunc(Number(vcpu.value) || 0)),
        memory_mb: Math.max(0, Math.trunc(Number(memoryMb.value) || 0)),
        storage_gb: Math.max(0, Math.trunc(Number(storageGb.value) || 0)),
      },
      change_note: changeNote.value.trim(),
      use_latest: useLatestRevision.value,
      expected_version: props.entry.version,
    })

    toasts.success(`Published version v${updated.version}.`)
    emit('published', updated)
  } catch (err) {
    fieldErrors.value = extractFieldErrorsFromApiError(err)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <ModalDialog
    :open="props.open"
    :title="`Publish Version v${props.entry.version + 1}`"
    wide
    test-id="new-version-modal"
    @close="emit('close')"
  >
    <form id="kc-new-version-form" @submit.prevent="onSubmit">
      <div v-if="fieldErrors.general" style="margin-bottom: 14px">
        <ErrorBanner
          :error="{ code: fieldErrors.general.code, message: fieldErrors.general.message }"
          dismissible
          @dismiss="delete fieldErrors.general"
        />
      </div>

      <div class="kc-form-grid-2">
        <FormField
          v-slot="{ id, describedby, invalid }"
          label="Title"
          required
          :error="fieldErrors.title?.message"
          :code="fieldErrors.title?.code"
        >
          <input
            :id="id"
            v-model="title"
            type="text"
            required
            maxlength="200"
            class="cr-input"
            :class="{ invalid }"
            :aria-describedby="describedby"
            data-testid="new-version-title-input"
          />
        </FormField>

        <CategoryPicker
          :model-value="category"
          :categories="props.knownCategories"
          :error="fieldErrors.category?.message"
          :code="fieldErrors.category?.code"
          select-test-id="new-version-category-select"
          new-input-test-id="new-version-category-new-input"
          @update:model-value="(val) => (category = val)"
        />
      </div>

      <FormField
        v-slot="{ id, describedby, invalid }"
        label="Summary"
        :error="fieldErrors.summary?.message"
        :code="fieldErrors.summary?.code"
      >
        <textarea
          :id="id"
          v-model="summary"
          rows="2"
          maxlength="2000"
          class="cr-textarea"
          :class="{ invalid }"
          :aria-describedby="describedby"
          data-testid="new-version-summary-input"
        />
      </FormField>

      <div class="kc-form-grid-3">
        <FormField v-slot="{ id, describedby }" label="Difficulty">
          <select :id="id" v-model="difficulty" class="cr-select" :aria-describedby="describedby">
            <option value="beginner">Beginner</option>
            <option value="intermediate">Intermediate</option>
            <option value="advanced">Advanced</option>
            <option value="expert">Expert</option>
          </select>
        </FormField>

        <FormField
          v-slot="{ id }"
          label="Tags"
          help="Press Enter or comma to add."
          :error="fieldErrors.tags?.message"
          :code="fieldErrors.tags?.code"
        >
          <TagInput
            :input-id="id"
            :model-value="tags"
            :suggestions="[...props.knownTags]"
            label="Tags"
            :max="20"
            @update:model-value="(next) => (tags = next.map((t) => t.toLowerCase()))"
          />
        </FormField>

        <FormField
          v-slot="{ id }"
          label="Demonstrated products"
          help="Press Enter or comma to add."
          :error="fieldErrors.products?.message"
          :code="fieldErrors.products?.code"
        >
          <TagInput
            :input-id="id"
            :model-value="products"
            :suggestions="[...props.knownProducts]"
            label="Demonstrated products"
            :max="20"
            @update:model-value="(next) => (products = next.map((p) => p.toLowerCase()))"
          />
        </FormField>
      </div>

      <FormField
        v-slot="{ id, describedby, invalid }"
        label="Change Note"
        help="Describe what changed in this version."
        :error="fieldErrors.change_note?.message"
        :code="fieldErrors.change_note?.code"
      >
        <input
          :id="id"
          v-model="changeNote"
          type="text"
          maxlength="1000"
          class="cr-input"
          :class="{ invalid }"
          :aria-describedby="describedby"
          placeholder="Describe what changed in this version…"
          data-testid="new-version-note-input"
        />
      </FormField>

      <label
        v-if="props.entry.source_scenario_id"
        :for="checkboxId"
        class="cr-checkbox-row"
      >
        <input
          :id="checkboxId"
          v-model="useLatestRevision"
          type="checkbox"
          data-testid="new-version-use-latest-checkbox"
        />
        <span>
          Re-snapshot the source scenario’s ({{ props.entry.source_scenario_id }}) latest approved
          revision
        </span>
      </label>
    </form>

    <template #footer>
      <button type="button" class="cr-btn" :disabled="saving" @click="emit('close')">
        Cancel
      </button>
      <button
        type="submit"
        form="kc-new-version-form"
        class="cr-btn cr-btn-primary"
        :disabled="saving"
        data-testid="new-version-submit-btn"
      >
        {{ saving ? 'Publishing…' : `Publish v${props.entry.version + 1}` }}
      </button>
    </template>
  </ModalDialog>
</template>
