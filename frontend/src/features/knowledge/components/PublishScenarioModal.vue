<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ApiError, ErrorBanner, ModalDialog, useAuth, useToasts } from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import type {
  ApprovedScenarioOption,
  DifficultyLevel,
  EntryAudience,
  EntryRight,
  EntryView,
  ScenarioRevisionOption,
} from '../model/types'
import { TAG_PATTERN, normalizeSharingPayload, normalizeTagInput } from '../model/uploadValidation'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  close: []
  published: [entry: EntryView]
}>()

const auth = useAuth()
const toasts = useToasts()
const baseId = useId()

const scenarios = ref<ApprovedScenarioOption[]>([])
const revisions = ref<ScenarioRevisionOption[]>([])
const loadingScenarios = ref(false)
const submitting = ref(false)
const apiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const validationError = ref('')

const scenarioId = ref('')
const revisionId = ref('')
const title = ref('')
const summary = ref('')
const category = ref('detection')
const tagsInput = ref('')
const productsInput = ref('')
const difficulty = ref<DifficultyLevel>('intermediate')
const durationMinutes = ref<string>('45')
const vcpu = ref<number>(4)
const memoryMb = ref<number>(8192)
const storageGb = ref<number>(40)
const changeNote = ref('Initial publication')
const scriptMarkdown = ref('')

const audience = ref<EntryAudience>('tenant')
const right = ref<EntryRight>('use')
const usersInput = ref('')

const canManagePlatform = computed(() => auth.hasPermission('knowledge.manage'))

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    apiError.value = null
    validationError.value = ''
    revisions.value = []
    revisionId.value = ''
    loadingScenarios.value = true
    try {
      const res = await knowledgeApi.listApprovedScenarios()
      scenarios.value = res.items
      if (res.items.length > 0 && !scenarioId.value) {
        const first = res.items[0]
        if (first) {
          scenarioId.value = first.id
          if (!title.value) title.value = first.title
          if (!summary.value) summary.value = first.summary
          if (!tagsInput.value && first.tags.length > 0) {
            tagsInput.value = first.tags.join(', ')
          }
        }
      }
    } catch (err) {
      scenarios.value = []
      if (err instanceof ApiError && err.status !== 403) {
        apiError.value = err
      }
    } finally {
      loadingScenarios.value = false
    }
  },
)

watch(scenarioId, async (nextId) => {
  revisionId.value = ''
  revisions.value = []
  if (!nextId || !props.open) return
  const matched = scenarios.value.find((s) => s.id === nextId)
  if (matched && !title.value.trim()) {
    title.value = matched.title
  }
  try {
    const revList = await knowledgeApi.listScenarioRevisions(nextId)
    revisions.value = revList.items.filter((r) => r.status === 'approved')
  } catch {
    revisions.value = []
  }
})

watch(audience, (nextAud) => {
  if (nextAud === 'private') {
    right.value = 'view'
  } else if (nextAud === 'platform' && right.value === 'edit') {
    right.value = 'use'
  }
})

async function onSubmit() {
  apiError.value = null
  validationError.value = ''

  const trimmedScenario = scenarioId.value.trim()
  if (!trimmedScenario) {
    validationError.value = 'Select or enter an approved scenario ID to publish.'
    return
  }

  const trimmedTitle = title.value.trim()
  if (!trimmedTitle) {
    validationError.value = 'Entry title is required.'
    return
  }

  const normalizedCategory = category.value.trim().toLowerCase()
  if (!TAG_PATTERN.test(normalizedCategory)) {
    validationError.value =
      'Category must start with lowercase alphanumeric and contain only a-z, 0-9, ., _, or - (max 40 chars).'
    return
  }

  const parsedTags = normalizeTagInput(tagsInput.value)
  if (parsedTags.invalid.length > 0) {
    validationError.value = `Invalid tag(s): ${parsedTags.invalid.join(', ')}. Use lowercase letters, digits, '.', '_', or '-'.`
    return
  }

  const parsedProducts = normalizeTagInput(productsInput.value)
  if (parsedProducts.invalid.length > 0) {
    validationError.value = `Invalid product slug(s): ${parsedProducts.invalid.join(', ')}. Use lowercase letters, digits, '.', '_', or '-'.`
    return
  }

  const userTokens = usersInput.value
    .split(',')
    .map((u) => u.trim())
    .filter(Boolean)
  const sharingCheck = normalizeSharingPayload(audience.value, right.value, userTokens)
  if (!sharingCheck.ok) {
    validationError.value = sharingCheck.error
    return
  }

  const durRaw = durationMinutes.value.trim()
  let parsedDuration: number | null = null
  if (durRaw.length > 0) {
    const num = Number.parseInt(durRaw, 10)
    if (!Number.isFinite(num) || num < 1) {
      validationError.value = 'Estimated duration must be at least 1 minute or left blank.'
      return
    }
    parsedDuration = num
  }

  submitting.value = true
  try {
    const created = await knowledgeApi.publishEntry({
      scenario_id: trimmedScenario,
      revision_id: revisionId.value.trim() || null,
      title: trimmedTitle,
      summary: summary.value.trim(),
      category: normalizedCategory,
      tags: parsedTags.valid,
      products: parsedProducts.valid,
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
    apiError.value =
      err instanceof ApiError
        ? err
        : { code: 'publish_failed', message: err instanceof Error ? err.message : String(err) }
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
    <form id="kc-publish-form" @submit.prevent="onSubmit">
      <div v-if="apiError" style="margin-bottom: 14px">
        <ErrorBanner :error="apiError" dismissible @dismiss="apiError = null" />
      </div>
      <div
        v-if="validationError"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 14px"
        data-testid="publish-validation-error"
      >
        <span>{{ validationError }}</span>
      </div>

      <div class="kc-form-grid-2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-scenario`">
            Approved Scenario
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <select
            v-if="scenarios.length > 0"
            :id="`${baseId}-scenario`"
            v-model="scenarioId"
            class="cr-select"
            data-testid="publish-scenario-select"
          >
            <option v-for="sc in scenarios" :key="sc.id" :value="sc.id">
              {{ sc.title }} ({{ sc.id }})
            </option>
          </select>
          <input
            v-else
            :id="`${baseId}-scenario`"
            v-model="scenarioId"
            type="text"
            class="cr-input"
            :placeholder="loadingScenarios ? 'Loading approved scenarios…' : 'scn_000001'"
            data-testid="publish-scenario-input"
          />
          <p class="cr-field-desc">
            Pins an immutable approved revision snapshot; later scenario edits do not alter the entry.
          </p>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-revision`">Approved Revision</label>
          <select
            :id="`${baseId}-revision`"
            v-model="revisionId"
            class="cr-select"
            data-testid="publish-revision-select"
          >
            <option value="">Latest approved revision (default)</option>
            <option v-for="rev in revisions" :key="rev.id" :value="rev.id">
              {{ rev.id }}{{ rev.number !== null ? ` (r${rev.number})` : '' }} —
              {{ rev.content_hash.slice(0, 16) }}…
            </option>
          </select>
        </div>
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
            maxlength="200"
            required
            class="cr-input"
            placeholder="e.g. Segmented Web WAF & IDS Lab"
            data-testid="publish-title-input"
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
            maxlength="40"
            required
            class="cr-input"
            placeholder="detection, prevention, training, poc"
            data-testid="publish-category-input"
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
          placeholder="Concise overview of architecture, learning goals, or demonstrated controls."
          data-testid="publish-summary-input"
        />
      </div>

      <div class="kc-form-grid-3">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-difficulty`">Difficulty</label>
          <select
            :id="`${baseId}-difficulty`"
            v-model="difficulty"
            class="cr-select"
            data-testid="publish-difficulty-select"
          >
            <option value="beginner">Beginner</option>
            <option value="intermediate">Intermediate</option>
            <option value="advanced">Advanced</option>
            <option value="expert">Expert</option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-tags`">Tags (comma-separated)</label>
          <input
            :id="`${baseId}-tags`"
            v-model="tagsInput"
            type="text"
            class="cr-input"
            placeholder="waf, inline, blue-team"
            data-testid="publish-tags-input"
          />
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-products`">
            Demonstrated Products (comma-separated)
          </label>
          <input
            :id="`${baseId}-products`"
            v-model="productsInput"
            type="text"
            class="cr-input"
            placeholder="acme-ngfw, modsecurity"
            data-testid="publish-products-input"
          />
        </div>
      </div>

      <fieldset class="cr-fieldset">
        <legend>Estimated Duration &amp; Compute Resources</legend>
        <div class="kc-form-grid-3">
          <div class="cr-field">
            <label class="cr-field-label" :for="`${baseId}-duration`">Duration (minutes)</label>
            <input
              :id="`${baseId}-duration`"
              v-model="durationMinutes"
              type="number"
              min="1"
              max="100000"
              class="cr-input"
              data-testid="publish-duration-input"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="`${baseId}-vcpu`">vCPU</label>
            <input
              :id="`${baseId}-vcpu`"
              v-model.number="vcpu"
              type="number"
              min="0"
              class="cr-input"
              data-testid="publish-vcpu-input"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="`${baseId}-ram`">Memory (MB) / Storage (GB)</label>
            <div style="display: flex; gap: 6px">
              <input
                :id="`${baseId}-ram`"
                v-model.number="memoryMb"
                type="number"
                min="0"
                aria-label="Estimated memory in MB"
                class="cr-input"
                data-testid="publish-memory-input"
              />
              <input
                v-model.number="storageGb"
                type="number"
                min="0"
                aria-label="Estimated storage in GB"
                class="cr-input"
                data-testid="publish-storage-input"
              />
            </div>
          </div>
        </div>
      </fieldset>

      <fieldset class="cr-fieldset">
        <legend>Sharing Audience &amp; Rights</legend>
        <div class="kc-form-grid-2">
          <div class="cr-field">
            <label class="cr-field-label" :for="`${baseId}-audience`">Audience</label>
            <select
              :id="`${baseId}-audience`"
              v-model="audience"
              class="cr-select"
              data-testid="publish-audience-select"
            >
              <option value="private">Private (owner &amp; tenant curators only)</option>
              <option value="users">Named users</option>
              <option value="tenant">Tenant (all members of current tenant)</option>
              <option value="platform" :disabled="!canManagePlatform">
                Platform (all tenants{{ canManagePlatform ? '' : ' — requires knowledge.manage' }})
              </option>
            </select>
          </div>

          <div class="cr-field">
            <label class="cr-field-label" :for="`${baseId}-right`">Audience Right</label>
            <select
              :id="`${baseId}-right`"
              v-model="right"
              class="cr-select"
              :disabled="audience === 'private'"
              data-testid="publish-right-select"
            >
              <option value="view">View (read overview, script, video &amp; assets)</option>
              <option value="use">Use (view + copy scenario &amp; launch instances)</option>
              <option v-if="audience !== 'platform'" value="edit">
                Edit (use + publish versions, edit script &amp; assets)
              </option>
            </select>
          </div>
        </div>

        <div v-if="audience === 'users'" class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-users`">
            Named User IDs (comma-separated)
            <span class="cr-required-star" aria-hidden="true">*</span>
          </label>
          <input
            :id="`${baseId}-users`"
            v-model="usersInput"
            type="text"
            class="cr-input"
            placeholder="usr_000002, usr_000003"
            data-testid="publish-users-input"
          />
        </div>
      </fieldset>

      <div class="kc-form-grid-2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`${baseId}-note`">Change Note</label>
          <input
            :id="`${baseId}-note`"
            v-model="changeNote"
            type="text"
            maxlength="1000"
            class="cr-input"
            data-testid="publish-change-note-input"
          />
        </div>
      </div>

      <div class="cr-field" style="margin-bottom: 0">
        <label class="cr-field-label" :for="`${baseId}-script`">
          Initial Demo Script (Markdown, optional)
        </label>
        <textarea
          :id="`${baseId}-script`"
          v-model="scriptMarkdown"
          rows="4"
          class="cr-textarea kc-mono"
          placeholder="# Demo Walkthrough&#10;&#10;1. Launch the scenario..."
          data-testid="publish-script-input"
        />
      </div>
    </form>

    <template #footer>
      <button
        type="button"
        class="cr-btn"
        :disabled="submitting"
        data-testid="publish-cancel-btn"
        @click="emit('close')"
      >
        Cancel
      </button>
      <button
        type="submit"
        form="kc-publish-form"
        class="cr-btn cr-btn-primary"
        :disabled="submitting"
        data-testid="publish-submit-btn"
      >
        {{ submitting ? 'Publishing…' : 'Publish Entry' }}
      </button>
    </template>
  </ModalDialog>
</template>
