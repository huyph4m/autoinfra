<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  FormField,
  StatusBadge,
  useConfirm,
  useToasts,
} from '../../../../shell'
import {
  type ChunkUploadProgress,
  ClientUploadLimitError,
  knowledgeApi,
} from '../../api/knowledgeApi'
import type { AssetView, EntryView } from '../../model/types'
import {
  formatBytes,
  resolveKnowledgeLimits,
  validateUploadPrecheck,
} from '../../model/uploadValidation'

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

const limits = computed(() => resolveKnowledgeLimits())

const selectedAttachmentFile = ref<File | null>(null)
const attachmentLimitError = ref<string | null>(null)
const attachmentLimitCode = ref<string>('')
const attachmentApiError = ref<ApiError | { code?: string; message?: string } | null>(null)
const attachmentProgress = ref<ChunkUploadProgress | null>(null)
const attachmentUploading = ref(false)
let attachmentAbortController: AbortController | null = null

const attachmentAssets = computed<AssetView[]>(() =>
  props.entry.assets.filter((a) => a.kind === 'attachment'),
)

function onAttachmentFileChange(event: Event) {
  attachmentApiError.value = null
  attachmentLimitError.value = null
  attachmentLimitCode.value = ''
  attachmentProgress.value = null
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedAttachmentFile.value = file
  if (!file) return

  const check = validateUploadPrecheck(file, 'attachment')
  if (!check.ok) {
    attachmentLimitError.value = check.message
    attachmentLimitCode.value = check.code
  }
}

async function startAttachmentUpload() {
  const file = selectedAttachmentFile.value
  if (!file) return
  const check = validateUploadPrecheck(file, 'attachment')
  if (!check.ok) {
    attachmentLimitError.value = check.message
    attachmentLimitCode.value = check.code
    return
  }

  attachmentLimitError.value = null
  attachmentLimitCode.value = ''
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
      attachmentLimitCode.value = err.code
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

    <div
      v-if="attachmentAssets.length > 0"
      class="cr-table-scroll"
      style="margin-bottom: 16px"
      tabindex="0"
      role="region"
      aria-label="Entry attachments table"
    >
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
      <FormField
        v-slot="{ id, describedby, invalid }"
        label="Select attachment (PDF, PNG, JPEG, GIF, TXT, MD, CSV)"
        help="Checked against size and content allow-lists before upload."
        :error="attachmentLimitError ?? ''"
        :code="attachmentLimitCode"
      >
        <input
          :id="id"
          type="file"
          accept="application/pdf,image/png,image/jpeg,image/gif,text/plain,text/markdown,text/csv,.pdf,.png,.jpg,.jpeg,.gif,.txt,.md,.csv"
          class="cr-input"
          :class="{ invalid }"
          :aria-describedby="describedby"
          :disabled="attachmentUploading"
          data-testid="attachment-file-input"
          @change="onAttachmentFileChange"
        />
      </FormField>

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
</template>
