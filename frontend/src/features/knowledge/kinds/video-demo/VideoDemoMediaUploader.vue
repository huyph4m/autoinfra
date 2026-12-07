<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { ApiError, type DropzoneRejection, FileDropzone } from '../../../../shell'
import {
  type ChunkUploadProgress,
  ClientUploadLimitError,
  knowledgeApi,
} from '../../api/knowledgeApi'
import type { AssetKind, AssetView } from '../../model/types'
import {
  formatBytes,
  resolveKnowledgeLimits,
  validateUploadPrecheck,
} from '../../model/uploadValidation'

const props = withDefaults(
  defineProps<{
    entryId: string
    kind: Extract<AssetKind, 'video' | 'image'>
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
  uploaded: [asset: AssetView]
}>()

const limits = computed(() => resolveKnowledgeLimits())

const maxBytes = computed<number>(() =>
  props.kind === 'video' ? limits.value.maxVideoBytes : limits.value.maxAttachmentBytes,
)

const acceptAttr = computed<string>(() =>
  props.kind === 'video'
    ? 'video/mp4,video/webm,video/ogg,.mp4,.webm,.ogg'
    : 'image/png,image/jpeg,image/gif,.png,.jpg,.jpeg,.gif',
)

const resolvedLabel = computed<string>(() => {
  if (props.buttonLabel) return props.buttonLabel
  return props.kind === 'video'
    ? 'Choose video file (MP4, WebM, Ogg) or drop here'
    : 'Choose poster image (PNG, JPEG, GIF) or drop here'
})

const lastFile = ref<File | null>(null)
const uploading = ref(false)
const cancelled = ref(false)
const progress = ref<ChunkUploadProgress | null>(null)
const precheckError = ref<{ code: string; message: string } | null>(null)
const serverError = ref<{ code: string; message: string } | null>(null)

let activeController: AbortController | null = null

onBeforeUnmount(() => {
  activeController?.abort()
  activeController = null
})

function checkHook(file: File): string | null {
  lastFile.value = file
  const check = validateUploadPrecheck(file, props.kind)
  if (!check.ok) {
    precheckError.value = { code: check.code, message: check.message }
    return check.message
  }
  return null
}

function onDropzoneRejected(items: DropzoneRejection[]) {
  serverError.value = null
  cancelled.value = false
  const first = items[0]
  if (!first) return
  if (first.code === 'file_too_large') {
    precheckError.value = {
      code: 'upload_too_large',
      message: `${first.name} exceeds the maximum ${props.kind} upload limit of ${formatBytes(maxBytes.value)} (${maxBytes.value.toLocaleString('en-US')} bytes). Nothing was sent.`,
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
    precheckError.value = { code: first.code, message: first.message }
  }
}

async function runUpload(file: File) {
  const check = validateUploadPrecheck(file, props.kind)
  if (!check.ok) {
    precheckError.value = { code: check.code, message: check.message }
    serverError.value = null
    return
  }

  precheckError.value = null
  serverError.value = null
  cancelled.value = false
  uploading.value = true
  lastFile.value = file
  progress.value = {
    phase: 'declaring',
    receivedBytes: 0,
    totalBytes: file.size,
    percent: 0,
    uploadId: null,
  }

  const controller = new AbortController()
  activeController = controller

  try {
    const asset = await knowledgeApi.uploadAssetChunked({
      entryId: props.entryId,
      file,
      kind: props.kind,
      signal: controller.signal,
      onProgress: (next) => {
        progress.value = next
      },
    })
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
    if (activeController === controller) {
      uploading.value = false
      activeController = null
    }
  }
}

function onFilesAccepted(files: File[]) {
  const file = files[0]
  if (!file) return
  precheckError.value = null
  void runUpload(file)
}

function cancelUpload() {
  activeController?.abort()
}

function retryUpload() {
  if (!lastFile.value || uploading.value) return
  void runUpload(lastFile.value)
}
</script>

<template>
  <div
    style="display: flex; flex-direction: column; gap: 10px"
    :data-testid="`${props.testIdPrefix}-uploader`"
  >
    <div
      style="font-size: 12px; color: var(--cr-ink-secondary)"
      :data-testid="`${props.testIdPrefix}-limit-hint`"
    >
      Maximum {{ props.kind }} upload limit:
      <strong>{{ formatBytes(maxBytes) }}</strong>
      ({{ maxBytes.toLocaleString('en-US') }} bytes) — checked before any byte is sent.
    </div>

    <div :data-testid="`${props.testIdPrefix}-dropzone-host`">
      <FileDropzone
        :label="resolvedLabel"
        :accept="acceptAttr"
        :max-bytes="maxBytes"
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
          Uploading <strong>{{ lastFile?.name }}</strong> ({{ progress.phase }}) —
          {{ formatBytes(progress.receivedBytes) }} / {{ formatBytes(progress.totalBytes) }}
        </span>
        <span class="kc-mono">{{ progress.percent }}%</span>
      </div>

      <div
        class="kc-progress-track"
        role="progressbar"
        :aria-label="`Upload progress for ${lastFile?.name ?? props.kind}`"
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
        Upload of <strong>{{ lastFile?.name }}</strong> was cancelled. Staged bytes were discarded.
      </span>
      <button
        v-if="lastFile"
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
        v-if="lastFile"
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
