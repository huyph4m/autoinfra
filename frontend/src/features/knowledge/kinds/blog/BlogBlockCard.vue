<script setup lang="ts">
import { nextTick } from 'vue'
import { FormField, StatusBadge } from '../../../../shell'
import SafeHtmlProse from '../../components/SafeHtmlProse'
import { renderSafeMarkdown, safeExternalVideoUrl } from '../../model/markdownSafe'
import type { AssetView } from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import BlogMediaUploadControl from './BlogMediaUploadControl.vue'
import {
  type BlogBlockKind,
  type EditableBlogBlock,
  MAX_BLOCK_TEXT_BYTES,
  type MarkdownToolbarAction,
  applyMarkdownToolbarAction,
  isBlogBlockComplete,
  utf8ByteLength,
  validateEditableBlogBlock,
} from './blogModel'

const props = defineProps<{
  block: EditableBlogBlock
  index: number
  totalBlocks: number
  entryId: string
  assets: readonly AssetView[]
  blobUrls: Readonly<Record<string, string>>
  isDragTarget: boolean
}>()

const emit = defineEmits<{
  move: [direction: 'up' | 'down']
  remove: []
  dragstart: [event: DragEvent]
  dragover: [event: DragEvent]
  drop: [event: DragEvent]
  dragend: []
  handleKeydown: [event: KeyboardEvent]
  assetUploaded: [asset: AssetView]
  updateField: [key: keyof EditableBlogBlock, value: string]
  setVideoMode: [mode: 'upload' | 'link']
}>()

const TOOLBAR_BUTTONS: ReadonlyArray<{ action: MarkdownToolbarAction; label: string }> = [
  { action: 'heading', label: 'Heading' },
  { action: 'bold', label: 'Bold' },
  { action: 'italic', label: 'Italic' },
  { action: 'list', label: 'List' },
  { action: 'link', label: 'Link' },
  { action: 'code', label: 'Code' },
  { action: 'quote', label: 'Quote' },
]

function findAsset(assetId: string | null): AssetView | null {
  if (!assetId) return null
  return props.assets.find((a) => a.id === assetId) ?? null
}

function blockKindHeading(kind: BlogBlockKind): string {
  if (kind === 'text') return 'Text block'
  if (kind === 'video') return 'Video block'
  if (kind === 'document') return 'Document block'
  return 'Image block'
}

function videoUrlError(block: EditableBlogBlock): { code: string; message: string } | null {
  if (block.kind !== 'video' || block.videoMode !== 'link') return null
  const trimmed = block.videoUrl.trim()
  if (!trimmed) return null
  if (!safeExternalVideoUrl(trimmed)) {
    return {
      code: 'video_link_invalid',
      message:
        'Enter a valid http:// or https:// URL without embedded credentials or whitespace.',
    }
  }
  return null
}

function textBlockSizeError(block: EditableBlogBlock): { code: string; message: string } | null {
  if (block.kind !== 'text') return null
  return validateEditableBlogBlock(block)
}

function applyToolbar(action: MarkdownToolbarAction) {
  const textarea = document.querySelector<HTMLTextAreaElement>(
    `[data-testid="blog-text-input-${props.block.id}"]`,
  )
  const selStart = textarea?.selectionStart ?? props.block.markdown.length
  const selEnd = textarea?.selectionEnd ?? props.block.markdown.length
  const formatted = applyMarkdownToolbarAction(props.block.markdown, selStart, selEnd, action)
  emit('updateField', 'markdown', formatted.text)
  void nextTick(() => {
    const el = document.querySelector<HTMLTextAreaElement>(
      `[data-testid="blog-text-input-${props.block.id}"]`,
    )
    if (el) {
      el.focus()
      el.setSelectionRange(formatted.selectionStart, formatted.selectionEnd)
    }
  })
}
</script>

<template>
  <article
    class="cr-card"
    :style="{
      background: 'var(--cr-surface-subtle)',
      borderColor: props.isDragTarget ? 'var(--cr-primary)' : 'var(--cr-border-strong)',
      outline: props.isDragTarget ? '2px dashed var(--cr-primary)' : 'none',
    }"
    :data-testid="`blog-block-${props.block.id}`"
    :data-block-id="props.block.id"
    :data-block-kind="props.block.kind"
    :data-block-index="props.index"
    @dragover="emit('dragover', $event)"
    @drop="emit('drop', $event)"
  >
    <!-- Block Header: Pointer Drag Handle + Position + Keyboard Reorder & Delete -->
    <div
      style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-bottom: 10px; margin-bottom: 12px; border-bottom: 1px solid var(--cr-border)"
    >
      <div style="display: inline-flex; align-items: center; gap: 8px">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          draggable="true"
          style="cursor: grab; font-family: var(--cr-mono)"
          :aria-label="`Drag or press Alt+ArrowUp/Alt+ArrowDown to reorder block ${props.index + 1} (${blockKindHeading(props.block.kind)})`"
          :data-testid="`blog-block-drag-${props.block.id}`"
          @dragstart="emit('dragstart', $event)"
          @dragend="emit('dragend')"
          @keydown="emit('handleKeydown', $event)"
        >
          <span aria-hidden="true">::</span>
        </button>

        <span class="kc-kind-badge">
          #{{ props.index + 1 }} · {{ blockKindHeading(props.block.kind) }}
        </span>

        <span class="kc-mono" style="font-size: 11.5px; color: var(--cr-ink-muted)">
          {{ props.block.id }}
        </span>

        <StatusBadge
          v-if="!isBlogBlockComplete(props.block)"
          status="incomplete"
          tone="warning"
          label="Needs media before saving"
          :dot="false"
          :data-testid="`blog-block-incomplete-${props.block.id}`"
        />
      </div>

      <div style="display: inline-flex; align-items: center; gap: 6px">
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="props.index === 0"
          :aria-label="`Move up (block ${props.index + 1})`"
          :data-testid="`blog-block-up-${props.block.id}`"
          @click="emit('move', 'up')"
        >
          Move up
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="props.index === props.totalBlocks - 1"
          :aria-label="`Move down (block ${props.index + 1})`"
          :data-testid="`blog-block-down-${props.block.id}`"
          @click="emit('move', 'down')"
        >
          Move down
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          :aria-label="`Delete block ${props.index + 1}`"
          :data-testid="`blog-block-delete-${props.block.id}`"
          @click="emit('remove')"
        >
          Delete
        </button>
      </div>
    </div>

    <!-- 1. TEXT BLOCK: Markdown Toolbar + Source + Safe Live Preview -->
    <div
      v-if="props.block.kind === 'text'"
      style="display: flex; flex-direction: column; gap: 10px"
    >
      <div
        role="toolbar"
        :aria-label="`Markdown formatting toolbar for block ${props.index + 1}`"
        style="display: flex; flex-wrap: wrap; gap: 6px"
        :data-testid="`blog-md-toolbar-${props.block.id}`"
      >
        <button
          v-for="item in TOOLBAR_BUTTONS"
          :key="item.action"
          type="button"
          class="cr-btn cr-btn-sm"
          :aria-label="`${item.label} (block ${props.index + 1})`"
          :data-testid="`blog-md-${item.action}-${props.block.id}`"
          @click="applyToolbar(item.action)"
        >
          {{ item.label }}
        </button>
      </div>

      <div class="kc-split-editor">
        <div>
          <FormField
            v-slot="{ id, describedby, invalid }"
            :label="`Markdown text (${formatBytes(utf8ByteLength(props.block.markdown))} / ${formatBytes(MAX_BLOCK_TEXT_BYTES)})`"
            :error="textBlockSizeError(props.block)?.message"
            :code="textBlockSizeError(props.block)?.code"
          >
            <textarea
              :id="id"
              :value="props.block.markdown"
              rows="8"
              class="cr-textarea kc-mono"
              :class="{ invalid }"
              :aria-describedby="describedby"
              placeholder="Write section content in Markdown…"
              :data-testid="`blog-text-input-${props.block.id}`"
              @input="
                emit('updateField', 'markdown', ($event.target as HTMLTextAreaElement).value)
              "
            />
          </FormField>
        </div>

        <div>
          <div class="cr-kit-field-label" style="margin-bottom: 5px">
            Safe Live Preview
          </div>
          <div
            class="cr-card"
            style="min-height: 182px; background: var(--cr-surface)"
            :data-testid="`blog-text-preview-${props.block.id}`"
          >
            <SafeHtmlProse :html="renderSafeMarkdown(props.block.markdown)" />
          </div>
        </div>
      </div>
    </div>

    <!-- 2. VIDEO BLOCK: Chunked Upload OR External Link + Caption -->
    <div
      v-if="props.block.kind === 'video'"
      style="display: flex; flex-direction: column; gap: 12px"
    >
      <div
        role="group"
        :aria-label="`Video source mode for block ${props.index + 1}`"
        style="display: inline-flex; gap: 8px; flex-wrap: wrap"
      >
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :class="{ 'cr-btn-primary': props.block.videoMode === 'upload' }"
          :aria-pressed="props.block.videoMode === 'upload'"
          :data-testid="`blog-video-mode-upload-${props.block.id}`"
          @click="emit('setVideoMode', 'upload')"
        >
          Upload video
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :class="{ 'cr-btn-primary': props.block.videoMode === 'link' }"
          :aria-pressed="props.block.videoMode === 'link'"
          :data-testid="`blog-video-mode-link-${props.block.id}`"
          @click="emit('setVideoMode', 'link')"
        >
          External link
        </button>
      </div>

      <div
        v-if="props.block.videoMode === 'upload'"
        style="display: flex; flex-direction: column; gap: 12px"
      >
        <div
          v-if="props.block.videoAssetId"
          style="display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface)"
          :data-testid="`blog-video-attached-${props.block.id}`"
        >
          <video
            v-if="props.blobUrls[props.block.videoAssetId]"
            controls
            preload="metadata"
            class="kc-video-player"
            :src="props.blobUrls[props.block.videoAssetId]"
            :data-testid="`blog-video-editor-player-${props.block.id}`"
          >
            Your browser does not support HTML5 video playback.
          </video>
          <div
            v-if="findAsset(props.block.videoAssetId)"
            style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
          >
            <strong>{{ findAsset(props.block.videoAssetId)?.name }}</strong>
            <span class="kc-chip kc-mono">{{ findAsset(props.block.videoAssetId)?.media_type }}</span>
            <span>{{ formatBytes(findAsset(props.block.videoAssetId)?.size ?? 0) }}</span>
            <StatusBadge
              status="verified"
              tone="success"
              :label="`SHA-256 ${findAsset(props.block.videoAssetId)?.digest.slice(7, 19)}…`"
              :dot="false"
            />
          </div>
        </div>

        <BlogMediaUploadControl
          :entry-id="props.entryId"
          kind="video"
          :button-label="
            props.block.videoAssetId
              ? 'Replace uploaded video'
              : 'Choose video file or drop here'
          "
          :test-id-prefix="`blog-video-${props.block.id}`"
          @uploaded="(asset) => emit('assetUploaded', asset)"
        />
      </div>

      <div v-else>
        <FormField
          v-slot="{ id, describedby, invalid }"
          label="External video URL (https://)"
          help="Stored as reference text only; never fetched by the platform server."
          :error="videoUrlError(props.block)?.message"
          :code="videoUrlError(props.block)?.code"
        >
          <input
            :id="id"
            :value="props.block.videoUrl"
            type="url"
            maxlength="2048"
            class="cr-input"
            :class="{ invalid }"
            :aria-describedby="describedby"
            placeholder="https://videos.example.invalid/walkthrough"
            :data-testid="`blog-video-url-input-${props.block.id}`"
            @input="emit('updateField', 'videoUrl', ($event.target as HTMLInputElement).value)"
          />
        </FormField>
      </div>

      <FormField v-slot="{ id, describedby }" label="Video caption (optional)">
        <input
          :id="id"
          :value="props.block.caption"
          type="text"
          maxlength="500"
          class="cr-input"
          :aria-describedby="describedby"
          placeholder="Optional caption shown below the video"
          :data-testid="`blog-video-caption-input-${props.block.id}`"
          @input="emit('updateField', 'caption', ($event.target as HTMLInputElement).value)"
        />
      </FormField>
    </div>

    <!-- 3. DOCUMENT BLOCK: FileDropzone Upload + Metadata Summary (Never Inline) -->
    <div
      v-if="props.block.kind === 'document'"
      style="display: flex; flex-direction: column; gap: 12px"
    >
      <div
        v-if="props.block.assetId && findAsset(props.block.assetId)"
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 14px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface)"
        :data-testid="`blog-document-attached-${props.block.id}`"
      >
        <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px">
          <strong>{{ findAsset(props.block.assetId)?.name }}</strong>
          <span class="kc-chip kc-mono">{{ findAsset(props.block.assetId)?.media_type }}</span>
          <span>{{ formatBytes(findAsset(props.block.assetId)?.size ?? 0) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 ${findAsset(props.block.assetId)?.digest.slice(7, 19)}…`"
            :dot="false"
          />
        </div>
        <span style="font-size: 12px; color: var(--cr-ink-muted)">
          Served as verified download only (never rendered inline)
        </span>
      </div>

      <BlogMediaUploadControl
        :entry-id="props.entryId"
        kind="document"
        :button-label="
          props.block.assetId
            ? 'Replace document (PDF, DOCX, PPTX)'
            : 'Choose document (PDF, DOCX, PPTX) or drop here'
        "
        :test-id-prefix="`blog-doc-${props.block.id}`"
        @uploaded="(asset) => emit('assetUploaded', asset)"
      />

      <FormField v-slot="{ id, describedby }" label="Document display title (optional)">
        <input
          :id="id"
          :value="props.block.title"
          type="text"
          maxlength="200"
          class="cr-input"
          :aria-describedby="describedby"
          placeholder="e.g. IPS Tuning Reference Guide"
          :data-testid="`blog-doc-title-input-${props.block.id}`"
          @input="emit('updateField', 'title', ($event.target as HTMLInputElement).value)"
        />
      </FormField>
    </div>

    <!-- 4. IMAGE BLOCK: Upload + Alt Text + Caption -->
    <div
      v-if="props.block.kind === 'image'"
      style="display: flex; flex-direction: column; gap: 12px"
    >
      <div
        v-if="props.block.assetId"
        style="display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface)"
        :data-testid="`blog-image-attached-${props.block.id}`"
      >
        <img
          v-if="props.blobUrls[props.block.assetId]"
          :src="props.blobUrls[props.block.assetId]"
          :alt="
            props.block.alt || findAsset(props.block.assetId)?.name || 'Uploaded blog image'
          "
          style="max-width: 100%; max-height: 280px; object-fit: contain; border-radius: 6px"
          :data-testid="`blog-image-editor-preview-${props.block.id}`"
        />
        <div
          v-if="findAsset(props.block.assetId)"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
        >
          <strong>{{ findAsset(props.block.assetId)?.name }}</strong>
          <span class="kc-chip kc-mono">{{ findAsset(props.block.assetId)?.media_type }}</span>
          <span>{{ formatBytes(findAsset(props.block.assetId)?.size ?? 0) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 ${findAsset(props.block.assetId)?.digest.slice(7, 19)}…`"
            :dot="false"
          />
        </div>
      </div>

      <BlogMediaUploadControl
        :entry-id="props.entryId"
        kind="image"
        :button-label="
          props.block.assetId ? 'Replace image' : 'Choose image (PNG, JPEG, GIF) or drop here'
        "
        :test-id-prefix="`blog-img-${props.block.id}`"
        @uploaded="(asset) => emit('assetUploaded', asset)"
      />

      <div class="kc-form-grid-2">
        <FormField
          v-slot="{ id, describedby }"
          label="Alt text"
          help="Accessible description for screen readers."
        >
          <input
            :id="id"
            :value="props.block.alt"
            type="text"
            maxlength="300"
            class="cr-input"
            :aria-describedby="describedby"
            placeholder="Describe the diagram or screenshot"
            :data-testid="`blog-img-alt-input-${props.block.id}`"
            @input="emit('updateField', 'alt', ($event.target as HTMLInputElement).value)"
          />
        </FormField>

        <FormField v-slot="{ id, describedby }" label="Image caption (optional)">
          <input
            :id="id"
            :value="props.block.caption"
            type="text"
            maxlength="500"
            class="cr-input"
            :aria-describedby="describedby"
            placeholder="Optional caption below the image"
            :data-testid="`blog-img-caption-input-${props.block.id}`"
            @input="emit('updateField', 'caption', ($event.target as HTMLInputElement).value)"
          />
        </FormField>
      </div>
    </div>
  </article>
</template>
