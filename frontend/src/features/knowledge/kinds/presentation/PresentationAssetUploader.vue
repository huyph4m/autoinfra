<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  ApiError,
  type DropzoneRejection,
  FileDropzone,
  apiClient,
  useAuth,
} from '../../../../shell'
import {
  type ChunkUploadProgress,
  ClientUploadLimitError,
  knowledgeApi,
} from '../../api/knowledgeApi'
import {
  DEFAULT_MAX_DOCUMENT_BYTES,
  DEFAULT_MAX_PRESENTATION_BYTES,
  type KnowledgeUploadLimits,
  PPTX_MEDIA_TYPE,
  formatBytes,
} from '../../model/uploadValidation'
import {
  PDF_MEDIA_TYPE,
  type PresentationAssetView,
  type PresentationUploadRole,
  validatePresentationAssetPrecheck,
} from './presentationModel'

const props = withDefaults(
  defineProps<{
    entryId: string
    role: PresentationUploadRole
    buttonLabel?: string
    testIdPrefix: string
    disabled?: boolean
  }>(),
  {
    buttonLabel: undefined,
    disabled: false,
  },
)

const emit = defineEmits<{
  uploaded: [asset: PresentationAssetView]
}>()

const auth = useAuth()
const serverEffectiveLimit = ref<number | null>(null)

function currentLimitsOverride(): Partial<KnowledgeUploadLimits> {
  const runtime =
    typeof window !== 'undefined' ? window.__CYBERRANGE_KNOWLEDGE_LIMITS__ : undefined
  if (props.role === 'deck') {
    const maxPres =
      runtime?.maxPresentationBytes ??
      serverEffectiveLimit.value ??
      DEFAULT_MAX_PRESENTATION_BYTES
    return {
      maxPresentationBytes: maxPres,
      chunkBytes: runtime?.chunkBytes,
    }
  }
  const maxDoc =
    runtime?.maxDocumentBytes ?? serverEffectiveLimit.value ?? DEFAULT_MAX_DOCUMENT_BYTES
  return {
    maxDocumentBytes: maxDoc,
    chunkBytes: runtime?.chunkBytes,
  }
}

const displayedMaxBytes = computed<number>(() => {
  const overrides = currentLimitsOverride()
  if (props.role === 'deck') {
    return overrides.maxPresentationBytes ?? DEFAULT_MAX_PRESENTATION_BYTES
  }
  return overrides.maxDocumentBytes ?? DEFAULT_MAX_DOCUMENT_BYTES
})

const settingKeyLabel = computed(() =>
  props.role === 'deck' ? 'knowledge_max_presentation_bytes' : 'knowledge_max_document_bytes',
)

const acceptAttr = computed<string>(() =>
  props.role === 'deck'
    ? `${PPTX_MEDIA_TYPE},.pptx`
    : `${PDF_MEDIA_TYPE},.pdf`,
)

const resolvedButtonLabel = computed<string>(() => {
  if (props.buttonLabel) return props.buttonLabel
  return props.role === 'deck'
    ? 'Choose PPTX deck or drop here'
    : 'Choose PDF rendition (optional) or drop here'
})

const lastCandidateFile = ref<File | null>(null)
const uploading = ref(false)
const cancelled = ref(false)
const progress = ref<ChunkUploadProgress | null>(null)
const precheckError = ref<{ code: string; message: string } | null>(null)
const serverError = ref<{ code: string; message: string } | null>(null)

let activeAbortController: AbortController | null = null

onMounted(() => {
  if (!auth.hasPermission('settings.view')) return
  const key =
    props.role === 'deck' ? 'knowledge_max_presentation_bytes' : 'knowledge_max_document_bytes'
  void apiClient
    .get<{ effective_value?: unknown }>(`/settings/${key}`)
    .then((item) => {
      if (typeof item?.effective_value === 'number' && Number.isFinite(item.effective_value) && item.effective_value > 0) {
        serverEffectiveLimit.value = item.effective_value
      }
    })
    .catch(() => {
      // Fall back cleanly to client default limit when settings catalog is unreachable
    })
})

onBeforeUnmount(() => {
  activeAbortController?.abort()
  activeAbortController = null
})

function checkHook(file: File): string | null {
  lastCandidateFile.value = file
  const res = validatePresentationAssetPrecheck(file, props.role, currentLimitsOverride())
  if (!res.ok) {
    precheckError.value = { code: res.code, message: res.message }
    return res.message
  }
  return null
}

function onDropzoneRejected(items: DropzoneRejection[]) {
  serverError.value = null
  cancelled.value = false
  const first = items[0]
  if (!first) return
  const maxBytes =
    props.role === 'deck'
      ? (currentLimitsOverride().maxPresentationBytes ?? DEFAULT_MAX_PRESENTATION_BYTES)
      : (currentLimitsOverride().maxDocumentBytes ?? DEFAULT_MAX_DOCUMENT_BYTES)
  const roleLabel = props.role === 'deck' ? 'presentation deck' : 'PDF rendition'
  if (first.code === 'file_too_large') {
    precheckError.value = {
      code: 'upload_too_large',
      message: `${first.name} exceeds the maximum ${roleLabel} limit of ${formatBytes(maxBytes)} (${maxBytes.toLocaleString('en-US')} bytes). Nothing was sent.`,
    }
    return
  }
  if (first.code === 'file_empty') {
    precheckError.value = {
      code: 'upload_empty',
      message: `${first.name} is empty (0 B). Choose a non-empty file.`,
    }
    return
  }
  if (!precheckError.value) {
    precheckError.value = {
      code: first.code,
      message: first.message,
    }
  }
}

async function runChunkedUpload(file: File) {
  const limitsOverride = currentLimitsOverride()
  const check = validatePresentationAssetPrecheck(file, props.role, limitsOverride)
  if (!check.ok) {
    precheckError.value = { code: check.code, message: check.message }
    serverError.value = null
    return
  }

  precheckError.value = null
  serverError.value = null
  cancelled.value = false
  uploading.value = true
  lastCandidateFile.value = file
  progress.value = {
    phase: 'declaring',
    receivedBytes: 0,
    totalBytes: file.size,
    percent: 0,
    uploadId: null,
  }

  const controller = new AbortController()
  activeAbortController = controller

  try {
    const asset = (await knowledgeApi.uploadAssetChunked({
      entryId: props.entryId,
      file,
      kind: 'document',
      limits: limitsOverride,
      signal: controller.signal,
      onProgress: (next) => {
        progress.value = next
      },
    })) as PresentationAssetView

    if (!controller.signal.aborted) {
      emit('uploaded', asset)
    }
  } catch (err) {
    if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
      cancelled.value = true
    } else if (err instanceof ClientUploadLimitError) {
      precheckError.value = { code: err.code, message: err.message }
    } else if (err instanceof ApiError) {
      serverError.value = { code: err.code, message: err.message }
    } else {
      serverError.value = {
        code: 'upload_failed',
        message: err instanceof Error ? err.message : String(err),
      }
    }
  } finally {
    if (activeAbortController === controller) {
      uploading.value = false
      activeAbortController = null
    }
  }
}

function onFilesAccepted(files: File[]) {
  const file = files[0]
  if (!file) return
  precheckError.value = null
  void runChunkedUpload(file)
}

function cancelUpload() {
  activeAbortController?.abort()
}

function retryUpload() {
  if (!lastCandidateFile.value || uploading.value) return
  void runChunkedUpload(lastCandidateFile.value)
}
</script>

<template>
  <div
    style="display: flex; flex-direction: column; gap: 10px"
    :data-testid="`${props.testIdPrefix}-uploader`"
  >
    <div
      style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--cr-ink-secondary)"
      :data-testid="`${props.testIdPrefix}-limit-hint`"
    >
      <span>
        Maximum {{ props.role === 'deck' ? 'presentation deck' : 'PDF rendition' }} size
        (<code class="kc-mono">{{ settingKeyLabel }}</code>):
        <strong>{{ formatBytes(displayedMaxBytes) }}</strong>
        ({{ displayedMaxBytes.toLocaleString('en-US') }} bytes) — checked before any byte is sent.
      </span>
    </div>

    <div :data-testid="`${props.testIdPrefix}-dropzone-host`">
      <FileDropzone
        :label="resolvedButtonLabel"
        :accept="acceptAttr"
        :check="checkHook"
        :disabled="props.disabled || uploading"
        @files="onFilesAccepted"
        @rejected="onDropzoneRejected"
      />
    </div>

    <div
      v-if="precheckError"
      class="cr-banner cr-banner-danger"
      role="alert"
      style="justify-content: space-between; align-items: center; flex-wrap: wrap"
      :data-testid="`${props.testIdPrefix}-limit-error`"
    >
      <span>
        {{ precheckError.message }}
        <code class="kc-mono" :data-testid="`${props.testIdPrefix}-limit-code`">
          {{ precheckError.code }}
        </code>
      </span>
    </div>

    <div
      v-if="uploading && progress"
      style="display: flex; flex-direction: column; gap: 6px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface-subtle)"
      :data-testid="`${props.testIdPrefix}-progress`"
    >
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 12.5px">
        <span>
          Uploading <strong>{{ lastCandidateFile?.name }}</strong> ({{ progress.phase }}) —
          {{ formatBytes(progress.receivedBytes) }} / {{ formatBytes(progress.totalBytes) }}
        </span>
        <span class="kc-mono">{{ progress.percent }}%</span>
      </div>

      <div
        class="kc-progress-track"
        role="progressbar"
        :aria-label="`Upload progress for ${lastCandidateFile?.name ?? props.role}`"
        :aria-valuenow="progress.percent"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        <div class="kc-progress-fill" :style="{ width: `${progress.percent}%` }" />
      </div>

      <div style="display: flex; justify-content: flex-end">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :data-testid="`${props.testIdPrefix}-cancel-btn`"
          @click="cancelUpload"
        >
          Cancel upload
        </button>
      </div>
    </div>

    <div
      v-if="cancelled && !uploading"
      class="cr-banner cr-banner-warning"
      role="status"
      style="justify-content: space-between; align-items: center; flex-wrap: wrap"
      :data-testid="`${props.testIdPrefix}-cancelled`"
    >
      <span>
        Upload of <strong>{{ lastCandidateFile?.name }}</strong> was cancelled. Staged bytes were discarded.
      </span>
      <button
        v-if="lastCandidateFile"
        type="button"
        class="cr-btn cr-btn-sm cr-btn-primary"
        :data-testid="`${props.testIdPrefix}-retry-btn`"
        @click="retryUpload"
      >
        Retry upload
      </button>
    </div>

    <div
      v-if="serverError && !uploading"
      class="cr-banner cr-banner-danger"
      role="alert"
      style="justify-content: space-between; align-items: center; flex-wrap: wrap"
      :data-testid="`${props.testIdPrefix}-server-error`"
    >
      <div style="display: flex; flex-direction: column; gap: 2px">
        <strong>Upload refused by server</strong>
        <span>
          {{ serverError.message }}
          (<code class="kc-mono" :data-testid="`${props.testIdPrefix}-server-error-code`">{{ serverError.code }}</code>)
        </span>
      </div>
      <button
        v-if="lastCandidateFile"
        type="button"
        class="cr-btn cr-btn-sm"
        :data-testid="`${props.testIdPrefix}-retry-btn`"
        @click="retryUpload"
      >
        Retry upload
      </button>
    </div>
  </div>
</template>
