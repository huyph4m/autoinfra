<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  FormField,
  LoadingState,
  useToasts,
} from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import SafeHtmlProse from '../../components/SafeHtmlProse'
import {
  MAX_SCRIPT_BYTES,
  renderSafeMarkdown,
  sanitizeRenderedScriptHtml,
} from '../../model/markdownSafe'
import type { ScriptRevisionView, ScriptView } from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'

const props = defineProps<{
  entryId: string
  initialScriptVersion: number | null
  canEdit: boolean
}>()

const emit = defineEmits<{
  scriptSaved: [version: number]
  dirty: [isDirty: boolean]
}>()

const toasts = useToasts()
const baseId = useId()

const currentScript = ref<ScriptView | null>(null)
const latestVersionNumber = ref<number>(0)
const history = ref<ScriptRevisionView[]>([])
const selectedVersion = ref<number>(0)

const loading = ref(false)
const saving = ref(false)
const editing = ref(false)
const initialDraftMarkdown = ref('')
const draftMarkdown = ref('')
const draftChangeNote = ref('')
const error = ref<ApiError | { code?: string; message?: string } | null>(null)

const utf8Bytes = computed(() => new TextEncoder().encode(draftMarkdown.value).length)
const overScriptLimit = computed(() => utf8Bytes.value > MAX_SCRIPT_BYTES)

const isScriptDirty = computed(
  () =>
    editing.value &&
    (draftMarkdown.value !== initialDraftMarkdown.value || draftChangeNote.value.trim().length > 0),
)

watch(isScriptDirty, (val) => {
  emit('dirty', val)
})

const renderedReaderHtml = computed(() =>
  currentScript.value ? sanitizeRenderedScriptHtml(currentScript.value.html) : '',
)

const livePreviewHtml = computed(() => renderSafeMarkdown(draftMarkdown.value))

async function loadScriptWorkspace(preferLatest = true) {
  error.value = null
  if (props.initialScriptVersion === null && latestVersionNumber.value === 0 && preferLatest) {
    currentScript.value = null
    history.value = []
    selectedVersion.value = 0
    return
  }

  loading.value = true
  try {
    const [latest, hist] = await Promise.all([
      knowledgeApi.getScript(props.entryId),
      knowledgeApi.listScriptVersions(props.entryId),
    ])
    currentScript.value = latest
    latestVersionNumber.value = latest.number
    history.value = hist.items
    selectedVersion.value = latest.number
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      currentScript.value = null
      history.value = []
      selectedVersion.value = 0
    } else {
      error.value =
        err instanceof ApiError
          ? err
          : { code: 'script_load_failed', message: err instanceof Error ? err.message : String(err) }
    }
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.entryId, props.initialScriptVersion] as const,
  () => {
    editing.value = false
    emit('dirty', false)
    void loadScriptWorkspace(true)
  },
  { immediate: true },
)

async function onSelectScriptVersion(event: Event) {
  const num = Number.parseInt((event.target as HTMLSelectElement).value, 10)
  if (!Number.isFinite(num) || num < 1) return
  selectedVersion.value = num
  error.value = null
  loading.value = true
  try {
    currentScript.value = await knowledgeApi.getScriptVersion(props.entryId, num)
  } catch (err) {
    error.value =
      err instanceof ApiError
        ? err
        : { code: 'script_version_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    loading.value = false
  }
}

function startEditing() {
  const baseline = currentScript.value?.markdown ?? '# Demo Script\n\n1. Open the lab.\n'
  initialDraftMarkdown.value = baseline
  draftMarkdown.value = baseline
  draftChangeNote.value = ''
  editing.value = true
}

function cancelEditing() {
  editing.value = false
  error.value = null
  emit('dirty', false)
}

async function saveDraft() {
  if (overScriptLimit.value) return
  saving.value = true
  error.value = null
  try {
    const saved = await knowledgeApi.saveScript(props.entryId, {
      markdown: draftMarkdown.value,
      change_note: draftChangeNote.value.trim(),
      expected_version: latestVersionNumber.value,
    })
    currentScript.value = saved
    latestVersionNumber.value = saved.number
    selectedVersion.value = saved.number
    const hist = await knowledgeApi.listScriptVersions(props.entryId)
    history.value = hist.items
    editing.value = false
    emit('dirty', false)
    toasts.success(`Demo script v${saved.number} saved.`)
    emit('scriptSaved', saved.number)
  } catch (err) {
    error.value =
      err instanceof ApiError
        ? err
        : { code: 'script_save_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <section class="cr-card" aria-labelledby="kc-script-heading" data-testid="demo-script-workspace">
    <div class="kc-script-toolbar">
      <div>
        <h2 id="kc-script-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
          Demo Script (Walkthrough)
        </h2>
        <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
          Sanitized Markdown with full revision history — scripts and unsafe URL schemes never execute.
        </p>
      </div>

      <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 10px">
        <div v-if="history.length > 0 && !editing" style="display: flex; align-items: center; gap: 6px">
          <label class="kc-filter-label" :for="`${baseId}-script-ver`">Script version</label>
          <select
            :id="`${baseId}-script-ver`"
            :value="selectedVersion"
            class="cr-select"
            style="width: auto; padding: 5px 10px"
            data-testid="script-version-select"
            @change="onSelectScriptVersion"
          >
            <option v-for="rev in history" :key="rev.number" :value="rev.number">
              v{{ rev.number }}{{ rev.number === latestVersionNumber ? ' (latest)' : '' }} —
              {{ rev.author }}{{ rev.change_note ? ` · ${rev.change_note}` : '' }}
            </option>
          </select>
        </div>

        <button
          v-if="props.canEdit && !editing"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="script-edit-btn"
          @click="startEditing"
        >
          {{ currentScript ? 'Edit Script' : 'Create Demo Script' }}
        </button>
      </div>
    </div>

    <div v-if="error" style="margin-bottom: 14px">
      <ErrorBanner :error="error" dismissible @dismiss="error = null" />
    </div>

    <!-- Split-pane versioned Markdown editor -->
    <div v-if="editing" data-testid="script-editor-pane">
      <div class="kc-split-editor">
        <div>
          <FormField
            v-slot="{ id, describedby, invalid }"
            :label="`Markdown Source (${formatBytes(utf8Bytes)} / ${formatBytes(MAX_SCRIPT_BYTES)})`"
            :error="overScriptLimit ? `Script exceeds the ${formatBytes(MAX_SCRIPT_BYTES)} limit.` : ''"
            :code="overScriptLimit ? 'script_too_large' : ''"
          >
            <textarea
              :id="id"
              v-model="draftMarkdown"
              rows="14"
              class="cr-textarea kc-mono"
              :class="{ invalid }"
              :aria-describedby="describedby"
              :aria-invalid="invalid || undefined"
              data-testid="script-editor-textarea"
            />
          </FormField>
        </div>

        <div>
          <div class="cr-kit-field-label" style="margin-bottom: 5px">
            Live Safe Preview
          </div>
          <div
            class="cr-card"
            style="min-height: 280px; background: var(--cr-surface-subtle)"
            data-testid="script-live-preview"
          >
            <SafeHtmlProse :html="livePreviewHtml" />
          </div>
        </div>
      </div>

      <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; margin-top: 8px">
        <div style="flex: 1; min-width: 220px">
          <FormField v-slot="{ id, describedby }" label="Version Change Note">
            <input
              :id="id"
              v-model="draftChangeNote"
              type="text"
              maxlength="1000"
              class="cr-input"
              :aria-describedby="describedby"
              placeholder="e.g. Added step 3 firewall verification checks"
              data-testid="script-change-note-input"
            />
          </FormField>
        </div>

        <div style="display: flex; gap: 8px; margin-bottom: 14px">
          <button
            type="button"
            class="cr-btn"
            :disabled="saving"
            data-testid="script-cancel-btn"
            @click="cancelEditing"
          >
            Cancel
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-primary"
            :disabled="saving || overScriptLimit"
            data-testid="script-save-btn"
            @click="saveDraft"
          >
            {{ saving ? 'Saving…' : `Save as v${latestVersionNumber + 1}` }}
          </button>
        </div>
      </div>
    </div>

    <LoadingState v-else-if="loading" />

    <div v-else-if="currentScript">
      <div
        v-if="selectedVersion !== latestVersionNumber"
        class="cr-banner cr-banner-warning"
        style="margin-bottom: 12px"
        data-testid="script-historical-banner"
      >
        <span>
          Viewing historical script <strong>v{{ currentScript.number }}</strong> (latest is
          v{{ latestVersionNumber }}).
        </span>
      </div>

      <div
        style="display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--cr-ink-muted); margin-bottom: 14px; padding-bottom: 10px; border-bottom: 1px solid var(--cr-border)"
      >
        <span><strong>Version:</strong> v{{ currentScript.number }}</span>
        <span><strong>Author:</strong> {{ currentScript.author }}</span>
        <span v-if="currentScript.change_note">
          <strong>Note:</strong> {{ currentScript.change_note }}
        </span>
        <span class="kc-mono"><strong>Digest:</strong> {{ currentScript.digest.slice(0, 22) }}…</span>
      </div>

      <div data-testid="script-reader-html">
        <SafeHtmlProse :html="renderedReaderHtml" />
      </div>
    </div>

    <EmptyState
      v-else
      title="No demo script published yet"
      description="Authors with edit permission can write a step-by-step Markdown walkthrough with version history."
      data-testid="script-empty-state"
    />
  </section>
</template>
