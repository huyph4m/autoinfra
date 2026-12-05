<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  ShellIcon,
  StatusBadge,
  useConfirm,
  useToasts,
} from '../../../shell'
import {
  type ChunkUploadProgress,
  ClientUploadLimitError,
  knowledgeApi,
} from '../api/knowledgeApi'
import { safeExternalVideoUrl } from '../model/markdownSafe'
import type { AssetView, EntryView } from '../model/types'
import {
  formatBytes,
  resolveKnowledgeLimits,
  validateUploadPrecheck,
} from '../model/uploadValidation'

const props = defineProps<{
  entry: EntryView
  canEdit: boolean
}>()

const emit = defineEmits<{
  refresh: []
  entryUpdated: [entry: EntryView]
}>()

const { confirm } = useConfirm()
const toasts = useToasts()
const baseId = useId()

const limits = computed(() => resolveKnowledgeLimits())

// Video state
const selectedVideoFile = ref<File | null>(null)
const videoLimitError = ref<string | null>(null)
const videoApiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const videoProgress = ref<ChunkUploadProgress | null>(null)
const videoUploading = ref(false)
let videoAbortController: AbortController | null = null

const externalVideoInput = ref('')
const externalLinkError = ref<string | null>(null)
const savingVideoLink = ref(false)

// Attachment state
const selectedAttachmentFile = ref<File | null>(null)
const attachmentLimitError = ref<string | null>(null)
const attachmentApiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const attachmentProgress = ref<ChunkUploadProgress | null>(null)
const attachmentUploading = ref(false)
let attachmentAbortController: AbortController | null = null

const videoAsset = computed<AssetView | null>(() => {
  if (props.entry.video?.kind !== 'asset' || !props.entry.video.asset_id) return null
  return props.entry.assets.find((a) => a.id === props.entry.video?.asset_id) ?? null
})

const videoBlobUrl = ref<string | null>(null)
const loadingVideoStream = ref(false)
let videoLoadAbort: AbortController | null = null

function revokeCurrentVideoBlob() {
  videoLoadAbort?.abort()
  videoLoadAbort = null
  if (videoBlobUrl.value) {
    URL.revokeObjectURL(videoBlobUrl.value)
    videoBlobUrl.value = null
  }
}

watch(
  () => [props.entry.id, props.entry.video?.kind, props.entry.video?.asset_id, videoAsset.value?.size] as const,
  async ([entryId, kind, assetId]) => {
    revokeCurrentVideoBlob()
    if (kind !== 'asset' || !assetId) return
    const controller = new AbortController()
    videoLoadAbort = controller
    loadingVideoStream.value = true
    try {
      const size = videoAsset.value?.size ?? 0
      const mediaType = videoAsset.value?.media_type ?? 'video/mp4'
      const blob = await knowledgeApi.fetchRangedVideoBlob(
        entryId,
        assetId,
        size,
        mediaType,
        controller.signal,
      )
      if (!controller.signal.aborted) {
        videoBlobUrl.value = URL.createObjectURL(blob)
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        videoApiError.value =
          err instanceof ApiError
            ? err
            : { code: 'video_stream_failed', message: err instanceof Error ? err.message : String(err) }
      }
    } finally {
      if (videoLoadAbort === controller) {
        loadingVideoStream.value = false
      }
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  revokeCurrentVideoBlob()
})

const videoStreamUrl = computed<string | null>(() => videoBlobUrl.value)

const safeExternalLink = computed<string | null>(() => {
  if (props.entry.video?.kind !== 'link') return null
  return safeExternalVideoUrl(props.entry.video.url)
})

const attachmentAssets = computed<AssetView[]>(() =>
  props.entry.assets.filter((a) => a.kind === 'attachment'),
)

function onVideoFileChange(event: Event) {
  videoApiError.value = null
  videoLimitError.value = null
  videoProgress.value = null
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedVideoFile.value = file
  if (!file) return

  const check = validateUploadPrecheck(file, 'video')
  if (!check.ok) {
    videoLimitError.value = check.message
  }
}

async function startVideoUpload() {
  const file = selectedVideoFile.value
  if (!file) return
  const check = validateUploadPrecheck(file, 'video')
  if (!check.ok) {
    videoLimitError.value = check.message
    return
  }

  videoLimitError.value = null
  videoApiError.value = null
  videoUploading.value = true
  videoAbortController = new AbortController()
  try {
    await knowledgeApi.uploadAssetChunked({
      entryId: props.entry.id,
      file,
      kind: 'video',
      signal: videoAbortController.signal,
      onProgress: (p) => {
        videoProgress.value = p
      },
    })
    selectedVideoFile.value = null
    toasts.success(`"${file.name}" verified by SHA-256 and ready for HTTP Range streaming.`)
    emit('refresh')
  } catch (err) {
    if (err instanceof ClientUploadLimitError) {
      videoLimitError.value = err.message
    } else if (!(err instanceof DOMException && err.name === 'AbortError')) {
      videoApiError.value =
        err instanceof ApiError
          ? err
          : { code: 'video_upload_failed', message: err instanceof Error ? err.message : String(err) }
    }
  } finally {
    videoUploading.value = false
    videoAbortController = null
  }
}

function cancelVideoUpload() {
  videoAbortController?.abort()
}

async function saveExternalVideoLink() {
  externalLinkError.value = null
  videoApiError.value = null
  const checked = safeExternalVideoUrl(externalVideoInput.value)
  if (!checked) {
    externalLinkError.value =
      'Enter a valid http:// or https:// URL without embedded credentials or whitespace.'
    return
  }

  savingVideoLink.value = true
  try {
    const updated = await knowledgeApi.setVideoLink(props.entry.id, checked)
    externalVideoInput.value = ''
    toasts.success('External video link saved (metadata only, never server-fetched).')
    emit('entryUpdated', updated)
  } catch (err) {
    videoApiError.value =
      err instanceof ApiError
        ? err
        : { code: 'video_link_invalid', message: err instanceof Error ? err.message : String(err) }
  } finally {
    savingVideoLink.value = false
  }
}

async function confirmClearVideo() {
  const decision = await confirm({
    title: 'Remove Demo Video',
    message:
      props.entry.video?.kind === 'asset'
        ? 'Remove the uploaded demo video from this entry? Its stored asset will be deleted if unused elsewhere.'
        : 'Remove the external demo video link from this entry?',
    confirmLabel: 'Remove Video',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  videoApiError.value = null
  try {
    const updated = await knowledgeApi.clearVideo(props.entry.id)
    toasts.info('Demo video removed from entry.')
    emit('entryUpdated', updated)
  } catch (err) {
    videoApiError.value =
      err instanceof ApiError
        ? err
        : { code: 'clear_video_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

function onAttachmentFileChange(event: Event) {
  attachmentApiError.value = null
  attachmentLimitError.value = null
  attachmentProgress.value = null
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedAttachmentFile.value = file
  if (!file) return

  const check = validateUploadPrecheck(file, 'attachment')
  if (!check.ok) {
    attachmentLimitError.value = check.message
  }
}

async function startAttachmentUpload() {
  const file = selectedAttachmentFile.value
  if (!file) return
  const check = validateUploadPrecheck(file, 'attachment')
  if (!check.ok) {
    attachmentLimitError.value = check.message
    return
  }

  attachmentLimitError.value = null
  attachmentApiError.value = null
  attachmentUploading.value = true
  attachmentAbortController = new AbortController()
  try {
    await knowledgeApi.uploadAssetChunked({
      entryId: props.entry.id,
      file,
      kind: 'attachment',
      signal: attachmentAbortController.signal,
      onProgress: (p) => {
        attachmentProgress.value = p
      },
    })
    selectedAttachmentFile.value = null
    toasts.success(`Attachment "${file.name}" verified by SHA-256 and attached.`)
    emit('refresh')
  } catch (err) {
    if (err instanceof ClientUploadLimitError) {
      attachmentLimitError.value = err.message
    } else if (!(err instanceof DOMException && err.name === 'AbortError')) {
      attachmentApiError.value =
        err instanceof ApiError
          ? err
          : {
              code: 'attachment_upload_failed',
              message: err instanceof Error ? err.message : String(err),
            }
    }
  } finally {
    attachmentUploading.value = false
    attachmentAbortController = null
  }
}

function cancelAttachmentUpload() {
  attachmentAbortController?.abort()
}

async function downloadAttachment(asset: AssetView) {
  attachmentApiError.value = null
  try {
    const blob = await knowledgeApi.downloadAssetBlob(props.entry.id, asset.id)
    const objUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objUrl
    link.download = asset.name
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(objUrl), 5000)
  } catch (err) {
    attachmentApiError.value =
      err instanceof ApiError
        ? err
        : { code: 'download_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function confirmRemoveAttachment(asset: AssetView) {
  const decision = await confirm({
    title: 'Delete Attachment',
    message: `Delete attachment "${asset.name}" (${formatBytes(asset.size)}) from this entry?`,
    confirmLabel: 'Delete Attachment',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  attachmentApiError.value = null
  try {
    const updated = await knowledgeApi.removeAsset(props.entry.id, asset.id)
    toasts.info(`Attachment "${asset.name}" removed.`)
    emit('entryUpdated', updated)
  } catch (err) {
    attachmentApiError.value =
      err instanceof ApiError
        ? err
        : { code: 'asset_delete_failed', message: err instanceof Error ? err.message : String(err) }
  }
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 20px" data-testid="video-and-assets-panel">
    <!-- Demo Video Section -->
    <section class="cr-card" aria-labelledby="kc-video-heading">
      <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 14px">
        <div>
          <h2 id="kc-video-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
            Demo Video
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Authenticated HTTP Range-request video streaming (max
            {{ formatBytes(limits.maxVideoBytes) }}) or external link (stored without server fetching).
          </p>
        </div>

        <button
          v-if="props.canEdit && props.entry.video"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          data-testid="remove-video-btn"
          @click="confirmClearVideo"
        >
          <ShellIcon name="trash" :size="14" />
          Remove Video
        </button>
      </div>

      <div v-if="videoApiError" style="margin-bottom: 14px">
        <ErrorBanner :error="videoApiError" dismissible @dismiss="videoApiError = null" />
      </div>

      <!-- Uploaded Video Player -->
      <div
        v-if="props.entry.video?.kind === 'asset'"
        style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 16px"
      >
        <video
          v-if="videoStreamUrl"
          controls
          preload="metadata"
          class="kc-video-player"
          :src="videoStreamUrl"
          data-testid="knowledge-video-player"
        >
          Your browser does not support HTML5 video playback.
        </video>
        <div v-else-if="loadingVideoStream" class="cr-loading-state" style="padding: 20px">
          <span>Loading authenticated video stream…</span>
        </div>

        <div
          v-if="videoAsset"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 12.5px; color: var(--cr-ink-secondary)"
          data-testid="video-asset-metadata"
        >
          <strong>{{ videoAsset.name }}</strong>
          <span class="kc-chip kc-mono">{{ videoAsset.media_type }}</span>
          <span>{{ formatBytes(videoAsset.size) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 ${videoAsset.digest.slice(7, 19)}…`"
            :dot="false"
          />
          <span class="kc-chip">HTTP Range Seeking Enabled</span>
        </div>
      </div>

      <!-- External Video Link Card (never fetched by server or auto-requested by page) -->
      <div
        v-else-if="props.entry.video?.kind === 'link'"
        class="cr-banner cr-banner-info"
        style="align-items: center; justify-content: space-between; flex-wrap: wrap; margin-bottom: 16px"
        data-testid="knowledge-video-link-card"
      >
        <div style="display: flex; flex-direction: column; gap: 4px; min-width: 0">
          <strong>External Demo Video Link</strong>
          <code class="kc-mono" style="word-break: break-all" data-testid="knowledge-video-link-url">
            {{ props.entry.video.url }}
          </code>
          <span style="font-size: 12px">
            External link — stored as reference only; never fetched by the platform server.
          </span>
        </div>

        <a
          v-if="safeExternalLink"
          :href="safeExternalLink"
          target="_blank"
          rel="noopener noreferrer nofollow"
          class="cr-btn cr-btn-primary"
          data-testid="knowledge-video-external-link"
        >
          Open External Video
        </a>
      </div>

      <EmptyState
        v-else
        title="No demo video attached"
        description="Upload an MP4/WebM/Ogg walkthrough video or link an external recording."
        data-testid="video-empty-state"
      />

      <!-- Editor Controls: Upload Video OR Set External Link -->
      <div
        v-if="props.canEdit"
        class="kc-form-grid-2"
        style="margin-top: 16px; padding-top: 16px; border-top: 1px solid var(--cr-border)"
      >
        <div class="cr-fieldset" style="margin-bottom: 0; padding-bottom: 14px">
          <div style="font-size: 13px; font-weight: 700; margin-bottom: 8px">
            Upload Video File (Limit: {{ formatBytes(limits.maxVideoBytes) }})
          </div>
          <div class="cr-field" style="margin-bottom: 10px">
            <label class="cr-field-label" :for="`${baseId}-video-file`">
              Select video (MP4, WebM, Ogg)
            </label>
            <input
              :id="`${baseId}-video-file`"
              type="file"
              accept="video/mp4,video/webm,video/ogg,.mp4,.webm,.ogg"
              class="cr-input"
              :disabled="videoUploading"
              data-testid="video-file-input"
              @change="onVideoFileChange"
            />
          </div>

          <div
            v-if="videoLimitError"
            class="cr-banner cr-banner-danger"
            role="alert"
            style="margin-bottom: 10px"
            data-testid="video-upload-limit-error"
          >
            <span>{{ videoLimitError }}</span>
          </div>

          <div v-if="videoProgress && videoUploading" style="margin-bottom: 10px" data-testid="video-upload-progress">
            <div style="display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px">
              <span>Uploading chunks ({{ videoProgress.phase }})…</span>
              <span>{{ videoProgress.percent }}%</span>
            </div>
            <div class="kc-progress-track" role="progressbar" :aria-valuenow="videoProgress.percent" aria-valuemin="0" aria-valuemax="100">
              <div class="kc-progress-fill" :style="{ width: `${videoProgress.percent}%` }" />
            </div>
          </div>

          <div style="display: flex; gap: 8px">
            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="!selectedVideoFile || Boolean(videoLimitError) || videoUploading"
              data-testid="video-upload-submit-btn"
              @click="startVideoUpload"
            >
              {{ videoUploading ? 'Uploading…' : 'Upload Video' }}
            </button>
            <button
              v-if="videoUploading"
              type="button"
              class="cr-btn"
              data-testid="video-upload-cancel-btn"
              @click="cancelVideoUpload"
            >
              Abort
            </button>
          </div>
        </div>

        <div class="cr-fieldset" style="margin-bottom: 0; padding-bottom: 14px">
          <div style="font-size: 13px; font-weight: 700; margin-bottom: 8px">
            Or Link External Video
          </div>
          <div class="cr-field" style="margin-bottom: 10px">
            <label class="cr-field-label" :for="`${baseId}-video-url`">
              External Video URL (https://)
            </label>
            <input
              :id="`${baseId}-video-url`"
              v-model="externalVideoInput"
              type="url"
              maxlength="2048"
              class="cr-input"
              placeholder="https://media-server/walkthrough"
              data-testid="video-link-input"
            />
          </div>

          <div
            v-if="externalLinkError"
            class="cr-banner cr-banner-danger"
            role="alert"
            style="margin-bottom: 10px"
            data-testid="video-link-error"
          >
            <span>{{ externalLinkError }}</span>
          </div>

          <button
            type="button"
            class="cr-btn"
            :disabled="!externalVideoInput.trim() || savingVideoLink"
            data-testid="video-link-save-btn"
            @click="saveExternalVideoLink"
          >
            {{ savingVideoLink ? 'Saving…' : 'Save External Link' }}
          </button>
        </div>
      </div>
    </section>

    <!-- Attachments Section -->
    <section class="cr-card" aria-labelledby="kc-attachments-heading" data-testid="attachments-section">
      <div style="margin-bottom: 14px">
        <h2 id="kc-attachments-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
          Attachments ({{ attachmentAssets.length }})
        </h2>
        <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
          Reference guides, diagrams, and handouts verified by SHA-256 checksum on write and read
          (max {{ formatBytes(limits.maxAttachmentBytes) }} per file).
        </p>
      </div>

      <div v-if="attachmentApiError" style="margin-bottom: 14px">
        <ErrorBanner :error="attachmentApiError" dismissible @dismiss="attachmentApiError = null" />
      </div>

      <div v-if="attachmentAssets.length > 0" class="cr-table-scroll" style="margin-bottom: 16px">
        <table class="cr-table" data-testid="attachments-table">
          <caption>Entry attachments</caption>
          <thead>
            <tr>
              <th scope="col">File Name</th>
              <th scope="col">Media Type</th>
              <th scope="col">Size</th>
              <th scope="col">SHA-256 Checksum</th>
              <th scope="col" style="text-align: right">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="asset in attachmentAssets"
              :key="asset.id"
              :data-testid="`attachment-row-${asset.id}`"
            >
              <td>
                <strong>{{ asset.name }}</strong>
              </td>
              <td>
                <span class="kc-chip kc-mono">{{ asset.media_type }}</span>
              </td>
              <td>{{ formatBytes(asset.size) }}</td>
              <td>
                <StatusBadge
                  status="verified"
                  tone="success"
                  :label="`${asset.digest.slice(0, 22)}…`"
                  :dot="false"
                />
              </td>
              <td style="text-align: right; white-space: nowrap">
                <div style="display: inline-flex; gap: 6px">
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :data-testid="`attachment-download-${asset.id}`"
                    @click="downloadAttachment(asset)"
                  >
                    Download
                  </button>
                  <button
                    v-if="props.canEdit"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-danger"
                    :data-testid="`attachment-delete-${asset.id}`"
                    @click="confirmRemoveAttachment(asset)"
                  >
                    Delete
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <EmptyState
        v-else
        title="No attachments uploaded"
        description="PDFs, PNG/JPEG/GIF diagrams, and plain-text guides appear here with checksum verification."
        data-testid="attachments-empty-state"
      />

      <div
        v-if="props.canEdit"
        class="cr-fieldset"
        style="margin-top: 14px; margin-bottom: 0; padding-bottom: 14px"
      >
        <div style="font-size: 13px; font-weight: 700; margin-bottom: 8px">
          Upload Attachment (Limit: {{ formatBytes(limits.maxAttachmentBytes) }})
        </div>
        <div class="cr-field" style="margin-bottom: 10px">
          <label class="cr-field-label" :for="`${baseId}-att-file`">
            Select attachment (PDF, PNG, JPEG, GIF, TXT, MD, CSV)
          </label>
          <input
            :id="`${baseId}-att-file`"
            type="file"
            accept="application/pdf,image/png,image/jpeg,image/gif,text/plain,text/markdown,text/csv,.pdf,.png,.jpg,.jpeg,.gif,.txt,.md,.csv"
            class="cr-input"
            :disabled="attachmentUploading"
            data-testid="attachment-file-input"
            @change="onAttachmentFileChange"
          />
        </div>

        <div
          v-if="attachmentLimitError"
          class="cr-banner cr-banner-danger"
          role="alert"
          style="margin-bottom: 10px"
          data-testid="attachment-upload-limit-error"
        >
          <span>{{ attachmentLimitError }}</span>
        </div>

        <div
          v-if="attachmentProgress && attachmentUploading"
          style="margin-bottom: 10px"
          data-testid="attachment-upload-progress"
        >
          <div style="display: flex; justify-content: space-between; font-size: 12px; margin-bottom: 4px">
            <span>Uploading attachment ({{ attachmentProgress.phase }})…</span>
            <span>{{ attachmentProgress.percent }}%</span>
          </div>
          <div class="kc-progress-track" role="progressbar" :aria-valuenow="attachmentProgress.percent" aria-valuemin="0" aria-valuemax="100">
            <div class="kc-progress-fill" :style="{ width: `${attachmentProgress.percent}%` }" />
          </div>
        </div>

        <div style="display: flex; gap: 8px">
          <button
            type="button"
            class="cr-btn cr-btn-primary"
            :disabled="!selectedAttachmentFile || Boolean(attachmentLimitError) || attachmentUploading"
            data-testid="attachment-upload-submit-btn"
            @click="startAttachmentUpload"
          >
            {{ attachmentUploading ? 'Uploading…' : 'Upload Attachment' }}
          </button>
          <button
            v-if="attachmentUploading"
            type="button"
            class="cr-btn"
            @click="cancelAttachmentUpload"
          >
            Abort
          </button>
        </div>
      </div>
    </section>
  </div>
</template>
