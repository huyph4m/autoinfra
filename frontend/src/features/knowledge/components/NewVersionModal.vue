<script setup lang="ts">
import { ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, ModalDialog, useToasts } from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import type { DifficultyLevel, EntryView } from '../model/types'
import { TAG_PATTERN, normalizeTagInput } from '../model/uploadValidation'

const props = defineProps<{
  open: boolean
  entry: EntryView
}>()

const emit = defineEmits<{
  close: []
  published: [entry: EntryView]
}>()

const toasts = useToasts()
const baseId = useId()

const title = ref('')
const summary = ref('')
const category = ref('')
const tagsInput = ref('')
const productsInput = ref('')
const difficulty = ref<DifficultyLevel>('intermediate')
const durationMinutes = ref('')
const vcpu = ref(0)
const memoryMb = ref(0)
const storageGb = ref(0)
const changeNote = ref('')
const useLatestRevision = ref(false)

const saving = ref(false)
const apiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const validationError = ref('')

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) return
    apiError.value = null
    validationError.value = ''
    title.value = props.entry.title
    summary.value = props.entry.summary
    category.value = props.entry.category
    tagsInput.value = props.entry.tags.join(', ')
    productsInput.value = props.entry.products.join(', ')
    difficulty.value = (
      ['beginner', 'intermediate', 'advanced', 'expert'].includes(props.entry.difficulty)
        ? props.entry.difficulty
        : 'intermediate'
    ) as DifficultyLevel
    durationMinutes.value =
      props.entry.estimated_duration_minutes !== null
        ? String(props.entry.estimated_duration_minutes)
        : ''
    vcpu.value = props.entry.estimated_resources.vcpu
    memoryMb.value = props.entry.estimated_resources.memory_mb
    storageGb.value = props.entry.estimated_resources.storage_gb
    changeNote.value = ''
    useLatestRevision.value = false
  },
  { immediate: true },
)

async function onSubmit() {
  apiError.value = null
  validationError.value = ''

  if (!title.value.trim()) {
    validationError.value = 'Title is required.'
    return
  }
  const cat = category.value.trim().toLowerCase()
  if (!TAG_PATTERN.test(cat)) {
    validationError.value = 'Category must match lowercase slug format (a-z, 0-9, ., _, -).'
    return
  }
  const tags = normalizeTagInput(tagsInput.value)
  if (tags.invalid.length > 0) {
    validationError.value = `Invalid tag(s): ${tags.invalid.join(', ')}`
    return
  }
  const products = normalizeTagInput(productsInput.value)
  if (products.invalid.length > 0) {
    validationError.value = `Invalid product(s): ${products.invalid.join(', ')}`
    return
  }

  let parsedDuration: number | null = null
  if (durationMinutes.value.trim()) {
    const n = Number.parseInt(durationMinutes.value.trim(), 10)
    if (!Number.isFinite(n) || n < 1) {
      validationError.value = 'Duration must be at least 1 minute or left empty.'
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
      tags: tags.valid,
      products: products.valid,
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
    apiError.value =
      err instanceof ApiError
        ? err
        : { code: 'version_failed', message: err instanceof Error ? err.message : String(err) }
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
      <div v-if="apiError" style="margin-bottom: 14px">
        <ErrorBanner :error="apiError" dismissible @dismiss="apiError = null" />
      </div>
      <div
        v-if="validationError"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 14px"
      >
        <span>{{ validationError }}</span>
      </div>

      <div class="kc-form-grid-2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-title`">
            Title
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="`${baseId}-title`"
            v-model="title"
            type="text"
            required
            maxlength="200"
            class="cr-input"
            data-testid="new-version-title-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-category`">
            Category
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="`${baseId}-category`"
            v-model="category"
            type="text"
            required
            maxlength="40"
            class="cr-input"
            data-testid="new-version-category-input"
          />
        </div>
      </div>

      <div class="cr-field">
        <label class="cr-field-label" :for="`${baseId}-summary`">Summary</label>
        <textarea
          :id="`${baseId}-summary`"
          v-model="summary"
          rows="2"
          maxlength="2000"
          class="cr-textarea"
          data-testid="new-version-summary-input"
        />
      </div>

      <div class="kc-form-grid-3">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-diff`">Difficulty</label>
          <select :id="`${baseId}-diff`" v-model="difficulty" class="cr-select">
            <option value="beginner">Beginner</option>
            <option value="intermediate">Intermediate</option>
            <option value="advanced">Advanced</option>
            <option value="expert">Expert</option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-tags`">Tags</label>
          <input :id="`${baseId}-tags`" v-model="tagsInput" type="text" class="cr-input" />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-products`">Products</label>
          <input :id="`${baseId}-products`" v-model="productsInput" type="text" class="cr-input" />
        </div>
      </div>

      <div class="cr-field">
        <label class="cr-field-label" :for="`${baseId}-note`">Change Note</label>
        <input
          :id="`${baseId}-note`"
          v-model="changeNote"
          type="text"
          maxlength="1000"
          class="cr-input"
          placeholder="Describe what changed in this version…"
          data-testid="new-version-note-input"
        />
      </div>

      <label v-if="props.entry.source_scenario_id" class="cr-checkbox-row">
        <input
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
