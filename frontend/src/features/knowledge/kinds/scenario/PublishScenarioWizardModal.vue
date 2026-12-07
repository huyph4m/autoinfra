<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  FormField,
  LoadingState,
  ModalDialog,
  TagInput,
  type WizardStepDef,
  WizardStepper,
  useAuth,
  useToasts,
} from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import CategoryPicker from '../../components/CategoryPicker.vue'
import {
  type FieldErrorMap,
  extractFieldErrorsFromApiError,
  prefillResourcesFromTopology,
  stepForScenarioField,
} from '../../model/fieldErrors'
import type {
  ApprovedScenarioOption,
  DifficultyLevel,
  DirectoryUserOption,
  EntryAudience,
  EntryRight,
  EntryView,
  ScenarioDetailView,
  ScenarioRevisionOption,
} from '../../model/types'
import {
  TAG_PATTERN,
  normalizeSharingPayload,
  validateTagList,
} from '../../model/uploadValidation'

const props = withDefaults(
  defineProps<{
    open: boolean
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

const auth = useAuth()
const toasts = useToasts()

const stepIndex = ref(0)
const userTouched = ref(false)
const detailsManuallyEdited = ref(false)

const scenarios = ref<ApprovedScenarioOption[]>([])
const scenarioDetailsById = ref<Record<string, ScenarioDetailView>>({})
const revisions = ref<ScenarioRevisionOption[]>([])
const directoryUsers = ref<DirectoryUserOption[]>([])

const loadingScenarios = ref(false)
const submitting = ref(false)
const fieldErrors = ref<FieldErrorMap>({})

// Step 1: Source
const scenarioSearch = ref('')
const scenarioId = ref('')
const revisionId = ref('')

// Step 2: Details
const title = ref('')
const summary = ref('')
const category = ref('detection')
const difficulty = ref<DifficultyLevel>('intermediate')
const tags = ref<string[]>([])
const products = ref<string[]>([])
const durationMinutes = ref<string>('45')
const vcpu = ref<string>('2')
const memoryMb = ref<string>('4096')
const storageGb = ref<string>('20')

// Step 3: Sharing & publish
const audience = ref<EntryAudience>('tenant')
const right = ref<EntryRight>('use')
const sharedUsers = ref<string[]>([])
const changeNote = ref('Initial publication')
const scriptMarkdown = ref('')

const canManagePlatform = computed(() => auth.hasPermission('knowledge.manage'))
const canReadUsers = computed(() => auth.hasPermission('user.manage'))

const filteredScenarios = computed(() => {
  const q = scenarioSearch.value.trim().toLowerCase()
  if (!q) return scenarios.value
  return scenarios.value.filter((sc) => {
    const detail = scenarioDetailsById.value[sc.id]
    const latestRev = detail?.latest_approved_revision_id ?? ''
    return (
      sc.title.toLowerCase().includes(q) ||
      sc.owner.toLowerCase().includes(q) ||
      latestRev.toLowerCase().includes(q) ||
      sc.tags.some((t) => t.toLowerCase().includes(q))
    )
  })
})

const latestApprovedLabel = computed(() => {
  if (!scenarioId.value) return 'Latest approved revision (default)'
  const detail = scenarioDetailsById.value[scenarioId.value]
  if (detail?.latest_approved_revision_id) {
    const rNum = detail.approved_number !== null ? ` (r${detail.approved_number})` : ''
    return `Latest approved: ${detail.latest_approved_revision_id}${rNum}`
  }
  const latestFromList = revisions.value[revisions.value.length - 1]
  if (latestFromList) {
    const rNum = latestFromList.number !== null ? ` (r${latestFromList.number})` : ''
    return `Latest approved: ${latestFromList.id}${rNum}`
  }
  return 'Latest approved revision (default)'
})

const directoryUserSuggestions = computed(() => directoryUsers.value.map((u) => u.id))

function formatScenarioLatestRevision(scId: string): string {
  const detail = scenarioDetailsById.value[scId]
  if (!detail?.latest_approved_revision_id) return 'Latest approved'
  const rNum = detail.approved_number !== null ? `r${detail.approved_number} · ` : ''
  return `${rNum}${detail.latest_approved_revision_id}`
}

function applyScenarioPrefill(sc: ApprovedScenarioOption, detail: ScenarioDetailView | null) {
  if (!detailsManuallyEdited.value) {
    title.value = detail?.title ?? sc.title
    summary.value = detail?.summary ?? sc.summary
    const validTags = validateTagList(detail?.tags ?? sc.tags).valid
    tags.value = validTags.slice(0, 20)
  }
  const prefill = prefillResourcesFromTopology(detail?.topology)
  if (!detailsManuallyEdited.value) {
    durationMinutes.value = String(prefill.durationMinutes)
    vcpu.value = String(prefill.resources.vcpu)
    memoryMb.value = String(prefill.resources.memory_mb)
    storageGb.value = String(prefill.resources.storage_gb)
  }
}

function resetWizardState() {
  stepIndex.value = 0
  userTouched.value = false
  detailsManuallyEdited.value = false
  fieldErrors.value = {}
  scenarioSearch.value = ''
  scenarioId.value = ''
  revisionId.value = ''
  revisions.value = []
  title.value = ''
  summary.value = ''
  category.value = props.knownCategories[0] ?? 'detection'
  difficulty.value = 'intermediate'
  tags.value = []
  products.value = []
  durationMinutes.value = '45'
  vcpu.value = '2'
  memoryMb.value = '4096'
  storageGb.value = '20'
  audience.value = 'tenant'
  right.value = 'use'
  sharedUsers.value = []
  changeNote.value = 'Initial publication'
  scriptMarkdown.value = ''
}

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    resetWizardState()
    loadingScenarios.value = true
    try {
      const res = await knowledgeApi.listApprovedScenarios()
      scenarios.value = res.items

      const detailEntries = await Promise.all(
        res.items.slice(0, 25).map(async (item) => {
          try {
            const d = await knowledgeApi.getScenarioDetail(item.id)
            return [item.id, d] as const
          } catch {
            return null
          }
        }),
      )
      const detailMap: Record<string, ScenarioDetailView> = {}
      for (const pair of detailEntries) {
        if (pair) detailMap[pair[0]] = pair[1]
      }
      scenarioDetailsById.value = detailMap

      if (res.items.length > 0) {
        const first = res.items[0]!
        scenarioId.value = first.id
        applyScenarioPrefill(first, detailMap[first.id] ?? null)
      }

      if (canReadUsers.value) {
        knowledgeApi
          .listUsers()
          .then((uRes) => {
            directoryUsers.value = uRes.items
          })
          .catch(() => {
            directoryUsers.value = []
          })
      }
    } catch (err) {
      scenarios.value = []
      if (err instanceof ApiError && err.status !== 403) {
        fieldErrors.value = extractFieldErrorsFromApiError(err)
      }
    } finally {
      loadingScenarios.value = false
    }
  },
  { immediate: true },
)

watch(scenarioId, async (nextId) => {
  revisionId.value = ''
  revisions.value = []
  if (!nextId || !props.open) return
  delete fieldErrors.value.scenario_id

  const matched = scenarios.value.find((s) => s.id === nextId)
  let detail: ScenarioDetailView | null = scenarioDetailsById.value[nextId] ?? null
  if (!detail) {
    try {
      detail = await knowledgeApi.getScenarioDetail(nextId)
      scenarioDetailsById.value = { ...scenarioDetailsById.value, [nextId]: detail }
    } catch {
      detail = null
    }
  }
  if (matched) {
    applyScenarioPrefill(matched, detail)
  }

  try {
    const revList = await knowledgeApi.listScenarioRevisions(nextId)
    revisions.value = revList.items.filter((r) => r.status === 'approved')
  } catch {
    revisions.value = []
  }
})

watch(revisionId, async (nextRevId) => {
  if (!nextRevId || !props.open || detailsManuallyEdited.value) return
  try {
    const revDetail = await knowledgeApi.getRevisionDetail(nextRevId)
    if (revDetail.topology) {
      const prefill = prefillResourcesFromTopology(revDetail.topology)
      durationMinutes.value = String(prefill.durationMinutes)
      vcpu.value = String(prefill.resources.vcpu)
      memoryMb.value = String(prefill.resources.memory_mb)
      storageGb.value = String(prefill.resources.storage_gb)
    }
  } catch {
    /* keep existing prefilled estimates */
  }
})

watch(audience, (nextAud) => {
  if (nextAud === 'private') {
    right.value = 'view'
  } else if (nextAud === 'platform' && right.value === 'edit') {
    right.value = 'use'
  }
})

function validateSourceStep(): string | null {
  const nextErrors: FieldErrorMap = { ...fieldErrors.value }
  delete nextErrors.scenario_id
  delete nextErrors.revision_id
  delete nextErrors.general

  if (!scenarioId.value.trim()) {
    nextErrors.scenario_id = {
      code: 'scenario_id_required',
      message: 'Select an approved scenario to publish.',
    }
    fieldErrors.value = nextErrors
    return 'Fix the highlighted source field before continuing.'
  }

  fieldErrors.value = nextErrors
  return null
}

function validateDetailsStep(): string | null {
  const nextErrors: FieldErrorMap = { ...fieldErrors.value }
  delete nextErrors.title
  delete nextErrors.summary
  delete nextErrors.category
  delete nextErrors.tags
  delete nextErrors.products
  delete nextErrors.estimated_duration_minutes
  delete nextErrors.vcpu
  delete nextErrors.memory_mb
  delete nextErrors.storage_gb
  delete nextErrors.general

  if (!title.value.trim()) {
    nextErrors.title = {
      code: 'title_blank',
      message: 'Entry title is required.',
    }
  }

  const normalizedCat = category.value.trim().toLowerCase()
  if (!normalizedCat || !TAG_PATTERN.test(normalizedCat)) {
    nextErrors.category = {
      code: 'category_invalid',
      message:
        'Category must start with a lowercase letter or digit and use only a-z, 0-9, ., _, or - (max 40 chars).',
    }
  }

  const tagCheck = validateTagList(tags.value)
  if (tagCheck.invalid.length > 0) {
    nextErrors.tags = {
      code: 'tag_invalid',
      message: `Invalid tag(s): ${tagCheck.invalid.join(', ')}. Use lowercase letters, digits, '.', '_', or '-'.`,
    }
  } else if (tagCheck.valid.length > 20) {
    nextErrors.tags = {
      code: 'too_many_tags',
      message: 'At most 20 tags may be attached to an entry.',
    }
  }

  const prodCheck = validateTagList(products.value)
  if (prodCheck.invalid.length > 0) {
    nextErrors.products = {
      code: 'product_invalid',
      message: `Invalid product slug(s): ${prodCheck.invalid.join(', ')}. Use lowercase letters, digits, '.', '_', or '-'.`,
    }
  } else if (prodCheck.valid.length > 20) {
    nextErrors.products = {
      code: 'too_many_products',
      message: 'At most 20 products may be attached to an entry.',
    }
  }

  const durRaw = String(durationMinutes.value ?? '').trim()
  if (durRaw.length > 0) {
    const durNum = Number(durRaw)
    if (!Number.isInteger(durNum) || durNum < 1 || durNum > 100_000) {
      nextErrors.estimated_duration_minutes = {
        code: 'duration_invalid',
        message: 'Estimated duration must be a whole number between 1 and 100,000 minutes, or left blank.',
      }
    }
  }

  const vcpuNum = Number(vcpu.value)
  if (!Number.isInteger(vcpuNum) || vcpuNum < 0 || vcpuNum > 100_000) {
    nextErrors.vcpu = {
      code: 'vcpu_invalid',
      message: 'vCPU must be a whole number of cores (0 or more).',
    }
  }

  const memNum = Number(memoryMb.value)
  if (!Number.isInteger(memNum) || memNum < 0 || memNum > 100_000_000) {
    nextErrors.memory_mb = {
      code: 'memory_invalid',
      message: 'Memory must be a whole number in MB (0 or more).',
    }
  }

  const storNum = Number(storageGb.value)
  if (!Number.isInteger(storNum) || storNum < 0 || storNum > 10_000_000) {
    nextErrors.storage_gb = {
      code: 'storage_invalid',
      message: 'Storage must be a whole number in GB (0 or more).',
    }
  }

  fieldErrors.value = nextErrors
  if (
    nextErrors.title ||
    nextErrors.category ||
    nextErrors.tags ||
    nextErrors.products ||
    nextErrors.estimated_duration_minutes ||
    nextErrors.vcpu ||
    nextErrors.memory_mb ||
    nextErrors.storage_gb
  ) {
    return 'Fix the highlighted details fields before continuing.'
  }
  return null
}

function validateSharingStep(): string | null {
  const nextErrors: FieldErrorMap = { ...fieldErrors.value }
  delete nextErrors.audience
  delete nextErrors.right
  delete nextErrors.users
  delete nextErrors.change_note
  delete nextErrors.script
  delete nextErrors.general

  const sharingCheck = normalizeSharingPayload(audience.value, right.value, sharedUsers.value, [
    'view',
    'use',
    'edit',
  ])
  if (!sharingCheck.ok) {
    nextErrors[sharingCheck.field] = {
      code: sharingCheck.code,
      message: sharingCheck.error,
    }
    fieldErrors.value = nextErrors
    return 'Fix the highlighted sharing field before publishing.'
  }

  fieldErrors.value = nextErrors
  return null
}

const wizardSteps = computed<WizardStepDef[]>(() => [
  { id: 'source', label: 'Source', validate: validateSourceStep },
  { id: 'details', label: 'Details', validate: validateDetailsStep },
  { id: 'sharing', label: 'Sharing & publish', validate: validateSharingStep },
])

const enteredWizardData = computed(() => (userTouched.value ? 'modified' : ''))

function markDetailsEdited() {
  userTouched.value = true
  detailsManuallyEdited.value = true
}

function onSelectScenario(id: string) {
  userTouched.value = true
  scenarioId.value = id
}

async function onSubmit() {
  if (submitting.value) return
  const s1 = validateSourceStep()
  if (s1) {
    stepIndex.value = 0
    return
  }
  const s2 = validateDetailsStep()
  if (s2) {
    stepIndex.value = 1
    return
  }
  const s3 = validateSharingStep()
  if (s3) {
    stepIndex.value = 2
    return
  }

  const sharingCheck = normalizeSharingPayload(audience.value, right.value, sharedUsers.value, [
    'view',
    'use',
    'edit',
  ])
  if (!sharingCheck.ok) return

  const durRaw = String(durationMinutes.value ?? '').trim()
  const parsedDuration = durRaw.length > 0 ? Number.parseInt(durRaw, 10) : null
  const validTags = validateTagList(tags.value).valid
  const validProducts = validateTagList(products.value).valid

  submitting.value = true
  fieldErrors.value = {}
  try {
    const created = await knowledgeApi.publishEntry({
      kind: 'scenario',
      scenario_id: scenarioId.value.trim(),
      revision_id: revisionId.value.trim() || null,
      title: title.value.trim(),
      summary: summary.value.trim(),
      category: category.value.trim().toLowerCase(),
      tags: validTags,
      products: validProducts,
      difficulty: difficulty.value,
      estimated_duration_minutes: parsedDuration,
      estimated_resources: {
        vcpu: Math.max(0, Math.trunc(Number(vcpu.value) || 0)),
        memory_mb: Math.max(0, Math.trunc(Number(memoryMb.value) || 0)),
        storage_gb: Math.max(0, Math.trunc(Number(storageGb.value) || 0)),
      },
      change_note: changeNote.value.trim(),
      sharing: sharingCheck.payload,
      script: scriptMarkdown.value.trim() ? scriptMarkdown.value : null,
    })

    toasts.success(
      `"${created.title}" published to the Knowledge Center (v${created.version}).`,
    )
    emit('published', created)
  } catch (err) {
    const extracted = extractFieldErrorsFromApiError(err)
    fieldErrors.value = extracted
    stepIndex.value = stepForScenarioField(extracted)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <ModalDialog
    :open="props.open"
    title="Publish Scenario to Knowledge Center"
    wide
    test-id="publish-scenario-modal"
    @close="emit('close')"
  >
    <div v-if="fieldErrors.general" style="margin-bottom: 14px">
      <ErrorBanner
        :error="{ code: fieldErrors.general.code, message: fieldErrors.general.message }"
        dismissible
        @dismiss="delete fieldErrors.general"
      />
    </div>

    <WizardStepper
      v-model="stepIndex"
      :steps="wizardSteps"
      :data="enteredWizardData"
      finish-label="Publish Entry"
      :busy="submitting"
      @finish="onSubmit"
      @cancel="emit('close')"
    >
      <!-- Step 1: Source -->
      <template #source>
        <FormField
          v-slot="{ id, describedby }"
          label="Search approved scenarios"
          help="Filter approved scenarios by title, owner, tag, or revision."
        >
          <input
            :id="id"
            v-model="scenarioSearch"
            type="search"
            maxlength="120"
            class="cr-input"
            :aria-describedby="describedby"
            placeholder="Filter by scenario title, owner, or tag…"
            data-testid="publish-scenario-search"
          />
        </FormField>

        <fieldset class="kc-scenario-picker-fieldset" data-testid="publish-scenario-picker">
          <legend class="cr-kit-field-label">
            Approved scenario
            <span class="cr-required-star" aria-hidden="true"> *</span>
            <span class="cr-sr-only"> (required)</span>
          </legend>
          <p class="cr-field-desc" style="margin: 2px 0 8px">
            Pins an immutable approved revision snapshot; later scenario edits do not alter the entry.
          </p>

          <LoadingState v-if="loadingScenarios" />

          <EmptyState
            v-else-if="filteredScenarios.length === 0"
            title="No approved scenarios found"
            :description="
              scenarios.length === 0
                ? 'Approve a scenario revision first before publishing it to the Knowledge Center.'
                : 'No approved scenarios match your current search filter.'
            "
            data-testid="publish-scenario-empty"
          />

          <div v-else class="kc-scenario-picker-list">
            <label
              v-for="sc in filteredScenarios"
              :key="sc.id"
              class="kc-scenario-picker-card"
              :class="{ selected: scenarioId === sc.id }"
              :data-testid="`publish-scenario-option-${sc.id}`"
            >
              <input
                type="radio"
                name="kc_approved_scenario"
                :value="sc.id"
                :checked="scenarioId === sc.id"
                :data-testid="`publish-scenario-radio-${sc.id}`"
                @change="onSelectScenario(sc.id)"
              />
              <span class="kc-scenario-picker-body">
                <span class="kc-scenario-picker-title">{{ sc.title }}</span>
                <span class="kc-scenario-picker-meta">
                  <span>Owner: <strong>{{ sc.owner }}</strong></span>
                  <span>·</span>
                  <span class="kc-mono">{{ formatScenarioLatestRevision(sc.id) }}</span>
                </span>
              </span>
            </label>
          </div>

          <p
            v-if="fieldErrors.scenario_id"
            class="cr-field-error"
            role="alert"
            data-testid="form-field-error"
          >
            {{ fieldErrors.scenario_id.message }}
            <code class="cr-kit-code" data-testid="form-field-error-code">
              {{ fieldErrors.scenario_id.code }}
            </code>
          </p>
        </fieldset>

        <FormField
          v-slot="{ id, describedby, invalid }"
          label="Approved revision"
          help="Defaults to the latest approved revision of the chosen scenario."
          :error="fieldErrors.revision_id?.message"
          :code="fieldErrors.revision_id?.code"
        >
          <select
            :id="id"
            v-model="revisionId"
            class="cr-select"
            :class="{ invalid }"
            :aria-describedby="describedby"
            :aria-invalid="invalid || undefined"
            :disabled="!scenarioId"
            data-testid="publish-revision-select"
            @change="userTouched = true"
          >
            <option value="">{{ latestApprovedLabel }}</option>
            <option v-for="rev in revisions" :key="rev.id" :value="rev.id">
              {{ rev.id }}{{ rev.number !== null ? ` (r${rev.number})` : '' }} —
              {{ rev.content_hash.slice(0, 16) }}…
            </option>
          </select>
        </FormField>
      </template>

      <!-- Step 2: Details -->
      <template #details>
        <div class="kc-form-grid-2">
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Title"
            required
            help="Clear reader-facing title shown in the Knowledge Center."
            :error="fieldErrors.title?.message"
            :code="fieldErrors.title?.code"
          >
            <input
              :id="id"
              v-model="title"
              type="text"
              maxlength="200"
              required
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              placeholder="e.g. Segmented Web WAF & IDS Lab"
              data-testid="publish-title-input"
              @input="markDetailsEdited"
            />
          </FormField>

          <CategoryPicker
            :model-value="category"
            :categories="props.knownCategories"
            :error="fieldErrors.category?.message"
            :code="fieldErrors.category?.code"
            select-test-id="publish-category-select"
            new-input-test-id="publish-category-new-input"
            @update:model-value="(val) => { category = val; markDetailsEdited() }"
          />
        </div>

        <FormField
          v-slot="{ id, describedby, invalid }"
          label="Summary"
          help="Concise overview of architecture, learning goals, or demonstrated controls."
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
            :aria-invalid="invalid || undefined"
            placeholder="Describe what readers will learn or test in this scenario…"
            data-testid="publish-summary-input"
            @input="markDetailsEdited"
          />
        </FormField>

        <div class="kc-form-grid-3">
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Difficulty"
            help="Target skill level."
            :error="fieldErrors.difficulty?.message"
            :code="fieldErrors.difficulty?.code"
          >
            <select
              :id="id"
              v-model="difficulty"
              class="cr-select"
              :class="{ invalid }"
              :aria-describedby="describedby"
              data-testid="publish-difficulty-select"
              @change="markDetailsEdited"
            >
              <option value="beginner">Beginner</option>
              <option value="intermediate">Intermediate</option>
              <option value="advanced">Advanced</option>
              <option value="expert">Expert</option>
            </select>
          </FormField>

          <FormField
            v-slot="{ id }"
            label="Tags"
            help="Type a lowercase slug and press Enter or comma."
            :error="fieldErrors.tags?.message"
            :code="fieldErrors.tags?.code"
          >
            <div style="width: 100%" data-testid="publish-tags-field">
              <TagInput
                :input-id="id"
                :model-value="tags"
                :suggestions="[...props.knownTags]"
                label="Tags"
                :max="20"
                placeholder="e.g. waf, inline"
                @update:model-value="(next) => { tags = next.map((t) => t.toLowerCase()); markDetailsEdited() }"
              />
            </div>
          </FormField>

          <FormField
            v-slot="{ id }"
            label="Demonstrated products"
            help="Type a product slug and press Enter or comma."
            :error="fieldErrors.products?.message"
            :code="fieldErrors.products?.code"
          >
            <div style="width: 100%" data-testid="publish-products-field">
              <TagInput
                :input-id="id"
                :model-value="products"
                :suggestions="[...props.knownProducts]"
                label="Demonstrated products"
                :max="20"
                placeholder="e.g. acme-ngfw"
                @update:model-value="(next) => { products = next.map((p) => p.toLowerCase()); markDetailsEdited() }"
              />
            </div>
          </FormField>
        </div>

        <div class="kc-form-grid-4">
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Estimated duration (minutes)"
            help="Prefilled from topology; editable."
            :error="fieldErrors.estimated_duration_minutes?.message"
            :code="fieldErrors.estimated_duration_minutes?.code"
          >
            <input
              :id="id"
              v-model="durationMinutes"
              type="number"
              min="1"
              max="100000"
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              data-testid="publish-duration-input"
              @input="markDetailsEdited"
            />
          </FormField>

          <FormField
            v-slot="{ id, describedby, invalid }"
            label="vCPU (cores)"
            help="Estimated virtual CPU cores."
            :error="fieldErrors.vcpu?.message"
            :code="fieldErrors.vcpu?.code"
          >
            <input
              :id="id"
              v-model="vcpu"
              type="number"
              min="0"
              max="100000"
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              data-testid="publish-vcpu-input"
              @input="markDetailsEdited"
            />
          </FormField>

          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Memory (MB)"
            help="Estimated RAM in megabytes."
            :error="fieldErrors.memory_mb?.message"
            :code="fieldErrors.memory_mb?.code"
          >
            <input
              :id="id"
              v-model="memoryMb"
              type="number"
              min="0"
              max="100000000"
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              data-testid="publish-memory-input"
              @input="markDetailsEdited"
            />
          </FormField>

          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Storage (GB)"
            help="Estimated disk in gigabytes."
            :error="fieldErrors.storage_gb?.message"
            :code="fieldErrors.storage_gb?.code"
          >
            <input
              :id="id"
              v-model="storageGb"
              type="number"
              min="0"
              max="10000000"
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              data-testid="publish-storage-input"
              @input="markDetailsEdited"
            />
          </FormField>
        </div>
      </template>

      <!-- Step 3: Sharing & publish -->
      <template #sharing>
        <div class="kc-form-grid-2">
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Audience"
            help="Controls who can discover and open this published scenario."
            :error="fieldErrors.audience?.message"
            :code="fieldErrors.audience?.code"
          >
            <select
              :id="id"
              v-model="audience"
              class="cr-select"
              :class="{ invalid }"
              :aria-describedby="describedby"
              data-testid="publish-audience-select"
              @change="userTouched = true"
            >
              <option value="private">Private (owner &amp; tenant curators only)</option>
              <option value="users">Named users</option>
              <option value="tenant">Tenant (all members of current tenant)</option>
              <option value="platform" :disabled="!canManagePlatform">
                Platform (all tenants{{ canManagePlatform ? '' : ' — requires knowledge.manage' }})
              </option>
            </select>
          </FormField>

          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Right"
            help="Platform audience never grants edit."
            :error="fieldErrors.right?.message"
            :code="fieldErrors.right?.code"
          >
            <select
              :id="id"
              v-model="right"
              class="cr-select"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :disabled="audience === 'private'"
              data-testid="publish-right-select"
              @change="userTouched = true"
            >
              <option value="view">View (read overview, script, video &amp; assets)</option>
              <option value="use">Use (view + copy scenario &amp; launch instances)</option>
              <option v-if="audience !== 'platform'" value="edit">
                Edit (use + publish versions, edit script &amp; assets)
              </option>
            </select>
          </FormField>
        </div>

        <FormField
          v-if="audience === 'users'"
          v-slot="{ id }"
          label="Named user IDs"
          required
          help="Add one or more user IDs (e.g. usr_000002) and press Enter."
          :error="fieldErrors.users?.message"
          :code="fieldErrors.users?.code"
        >
          <div style="width: 100%" data-testid="publish-users-field">
            <TagInput
              :input-id="id"
              :model-value="sharedUsers"
              :suggestions="directoryUserSuggestions"
              label="Named user IDs"
              :max="100"
              placeholder="e.g. usr_000002"
              @update:model-value="(next) => { sharedUsers = next; userTouched = true }"
            />
          </div>
        </FormField>

        <FormField
          v-slot="{ id, describedby, invalid }"
          label="Change note"
          help="Recorded on version v1 in the immutable version history."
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
            :aria-invalid="invalid || undefined"
            data-testid="publish-change-note-input"
            @input="userTouched = true"
          />
        </FormField>

        <FormField
          v-slot="{ id, describedby, invalid }"
          label="Initial demo script (Markdown)"
          help="Optional walkthrough script; can also be authored later in the Demo script tab."
          :error="fieldErrors.script?.message"
          :code="fieldErrors.script?.code"
        >
          <textarea
            :id="id"
            v-model="scriptMarkdown"
            rows="4"
            class="cr-textarea kc-mono"
            :class="{ invalid }"
            :aria-describedby="describedby"
            :aria-invalid="invalid || undefined"
            placeholder="# Demo Walkthrough&#10;&#10;1. Launch the scenario..."
            data-testid="publish-script-input"
            @input="userTouched = true"
          />
        </FormField>
      </template>
    </WizardStepper>
  </ModalDialog>
</template>
