<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { EmptyState, ShellIcon, StatusBadge } from '../../../../shell'
import type {
  AssetView,
  BlogContentPayload,
  EntryView,
  VersionView,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import type { KindDraftContentPayload } from '../registry'
import BlogBlockCard from './BlogBlockCard.vue'
import BlogMediaUploadControl from './BlogMediaUploadControl.vue'
import {
  type BlogBlockKind,
  type EditableBlogBlock,
  MAX_BLOG_BLOCKS,
  MAX_BLOG_TEXT_BYTES,
  createEditableBlogBlock,
  editableBlocksFromPayload,
  estimateReadingTimeMinutes,
  isBlogBlockComplete,
  moveBlogBlockStep,
  reorderBlogBlocks,
  serializeEditableBlogPayload,
  totalBlogMarkdownBytes,
} from './blogModel'
import { useBlogAssetBlobs } from './useBlogAssetBlobs'

const props = defineProps<{
  entry: EntryView
  selectedVersion: VersionView | null
  versions: readonly VersionView[]
  draftContent: KindDraftContentPayload
  canEdit: boolean
  canManage: boolean
  canUse: boolean
  canLaunch: boolean
}>()

const emit = defineEmits<{
  'update:draftContent': [payload: BlogContentPayload]
  dirty: [isDirty: boolean]
  entryUpdated: [entry: EntryView]
  refresh: []
}>()

const coverAssetId = ref<string | null>(null)
const blocks = ref<EditableBlogBlock[]>([])
const dragSourceIndex = ref<number | null>(null)
const dragOverIndex = ref<number | null>(null)
let lastSyncedJson = ''

function extractIncomingBlogPayload(raw: KindDraftContentPayload): BlogContentPayload {
  if (raw && typeof raw === 'object' && 'blocks' in raw && Array.isArray(raw.blocks)) {
    return raw as BlogContentPayload
  }
  const fallback = props.entry.draft?.blog ?? props.entry.blog
  if (!fallback) return { cover_asset_id: null, blocks: [] }
  return {
    cover_asset_id: fallback.cover_asset_id,
    blocks: fallback.blocks.map((b) => ({
      id: b.id,
      kind: b.kind,
      markdown: b.markdown ?? undefined,
      video: b.video ?? undefined,
      asset_id: b.asset_id ?? undefined,
      title: b.title ?? undefined,
      alt: b.alt ?? undefined,
      caption: b.caption ?? undefined,
    })),
  }
}

watch(
  () => props.draftContent,
  (incoming) => {
    const normalized = extractIncomingBlogPayload(incoming)
    const incomingJson = JSON.stringify(normalized)
    if (incomingJson === lastSyncedJson) return
    const hydrated = editableBlocksFromPayload(normalized)
    coverAssetId.value = hydrated.coverAssetId
    blocks.value = hydrated.blocks
    lastSyncedJson = JSON.stringify(
      serializeEditableBlogPayload(coverAssetId.value, blocks.value),
    )
    emit('dirty', false)
  },
  { immediate: true },
)

const entryIdRef = computed(() => props.entry.id)
const assetsRef = computed<readonly AssetView[]>(() => props.entry.assets)
const wantedBlobIds = computed<string[]>(() => {
  const ids: string[] = []
  if (coverAssetId.value) ids.push(coverAssetId.value)
  for (const b of blocks.value) {
    if (b.kind === 'image' && b.assetId) ids.push(b.assetId)
    if (b.kind === 'video' && b.videoMode === 'upload' && b.videoAssetId) {
      ids.push(b.videoAssetId)
    }
  }
  return ids
})

const { blobUrls } = useBlogAssetBlobs(entryIdRef, assetsRef, wantedBlobIds)

const totalTextBytes = computed(() => totalBlogMarkdownBytes(blocks.value))
const overTotalTextLimit = computed(() => totalTextBytes.value > MAX_BLOG_TEXT_BYTES)
const estimatedMinutes = computed(() =>
  estimateReadingTimeMinutes(blocks.value, props.entry.estimated_duration_minutes),
)

function findAsset(assetId: string | null): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

const coverAsset = computed(() => findAsset(coverAssetId.value))

function mergeAssetIntoEntry(asset: AssetView) {
  const nextAssets = [...props.entry.assets.filter((a) => a.id !== asset.id), asset]
  emit('entryUpdated', {
    ...props.entry,
    assets: nextAssets,
  })
}

function commitChanges() {
  const payload = serializeEditableBlogPayload(coverAssetId.value, blocks.value)
  const nextJson = JSON.stringify(payload)
  const hasIncomplete = blocks.value.some((b) => !isBlogBlockComplete(b))
  emit('dirty', hasIncomplete)
  if (nextJson !== lastSyncedJson) {
    lastSyncedJson = nextJson
    emit('update:draftContent', payload)
  }
}

function addBlock(kind: BlogBlockKind) {
  if (blocks.value.length >= MAX_BLOG_BLOCKS) return
  const created = createEditableBlogBlock(kind, blocks.value)
  blocks.value = [...blocks.value, created]
  commitChanges()
  void nextTick(() => {
    const target =
      kind === 'text'
        ? document.querySelector<HTMLElement>(`[data-testid="blog-text-input-${created.id}"]`)
        : document.querySelector<HTMLElement>(`[data-testid="blog-block-${created.id}"] button`)
    target?.focus()
  })
}

function removeBlock(index: number) {
  if (index < 0 || index >= blocks.value.length) return
  const copy = [...blocks.value]
  copy.splice(index, 1)
  blocks.value = copy
  commitChanges()
}

function moveBlock(index: number, direction: 'up' | 'down') {
  const block = blocks.value[index]
  if (!block) return
  const next = moveBlogBlockStep(blocks.value, index, direction)
  if (next.every((b, i) => b.id === blocks.value[i]?.id)) return
  blocks.value = next
  commitChanges()

  const newIdx = next.findIndex((b) => b.id === block.id)
  void nextTick(() => {
    const preferredDir =
      direction === 'up' && newIdx === 0
        ? 'down'
        : direction === 'down' && newIdx === next.length - 1
          ? 'up'
          : direction
    const btn = document.querySelector<HTMLButtonElement>(
      `[data-testid="blog-block-${preferredDir}-${block.id}"]`,
    )
    if (btn && !btn.disabled) {
      btn.focus()
    } else {
      document
        .querySelector<HTMLElement>(`[data-testid="blog-block-drag-${block.id}"]`)
        ?.focus()
    }
  })
}

function onHandleKeydown(index: number, blockId: string, event: KeyboardEvent) {
  if (event.altKey && event.key === 'ArrowUp') {
    event.preventDefault()
    if (index > 0) {
      blocks.value = moveBlogBlockStep(blocks.value, index, 'up')
      commitChanges()
      void nextTick(() => {
        document.querySelector<HTMLElement>(`[data-testid="blog-block-drag-${blockId}"]`)?.focus()
      })
    }
  } else if (event.altKey && event.key === 'ArrowDown') {
    event.preventDefault()
    if (index < blocks.value.length - 1) {
      blocks.value = moveBlogBlockStep(blocks.value, index, 'down')
      commitChanges()
      void nextTick(() => {
        document.querySelector<HTMLElement>(`[data-testid="blog-block-drag-${blockId}"]`)?.focus()
      })
    }
  }
}

function onBlockDragStart(index: number, blockId: string, event: DragEvent) {
  dragSourceIndex.value = index
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', blockId)
  }
}

function onBlockDragOver(index: number, event: DragEvent) {
  event.preventDefault()
  if (event.dataTransfer) {
    event.dataTransfer.dropEffect = 'move'
  }
  dragOverIndex.value = index
}

function onBlockDrop(targetIndex: number, event: DragEvent) {
  event.preventDefault()
  let fromIndex = dragSourceIndex.value
  if (fromIndex === null && event.dataTransfer) {
    const draggedId = event.dataTransfer.getData('text/plain')
    if (draggedId) {
      const found = blocks.value.findIndex((b) => b.id === draggedId)
      if (found >= 0) fromIndex = found
    }
  }
  dragSourceIndex.value = null
  dragOverIndex.value = null
  if (fromIndex === null || fromIndex === targetIndex) return
  blocks.value = reorderBlogBlocks(blocks.value, fromIndex, targetIndex)
  commitChanges()
}

function onBlockDragEnd() {
  dragSourceIndex.value = null
  dragOverIndex.value = null
}

function onCoverUploaded(asset: AssetView) {
  mergeAssetIntoEntry(asset)
  coverAssetId.value = asset.id
  commitChanges()
}

function removeCover() {
  coverAssetId.value = null
  commitChanges()
}

function onBlockAssetUploaded(blockId: string, asset: AssetView) {
  mergeAssetIntoEntry(asset)
  blocks.value = blocks.value.map((b) => {
    if (b.id !== blockId) return b
    if (b.kind === 'video') {
      return { ...b, videoMode: 'upload', videoAssetId: asset.id }
    }
    return { ...b, assetId: asset.id }
  })
  commitChanges()
}

function setVideoMode(blockId: string, mode: 'upload' | 'link') {
  blocks.value = blocks.value.map((b) => (b.id === blockId ? { ...b, videoMode: mode } : b))
  commitChanges()
}

function updateBlockStringField(blockId: string, key: keyof EditableBlogBlock, value: string) {
  blocks.value = blocks.value.map((b) => (b.id === blockId ? { ...b, [key]: value } : b))
  commitChanges()
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 18px" data-testid="blog-block-editor">
    <!-- Optional Cover Image Section -->
    <section class="cr-card" aria-labelledby="blog-cover-heading" data-testid="blog-cover-section">
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="blog-cover-heading" style="margin: 0; font-size: 15.5px; font-weight: 700">
            Cover Image (Optional)
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Displayed at the top of the published blog article ({{ estimatedMinutes }} min estimated read).
          </p>
        </div>

        <button
          v-if="coverAssetId"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          data-testid="blog-cover-remove-btn"
          @click="removeCover"
        >
          <ShellIcon name="trash" :size="14" />
          Remove cover
        </button>
      </div>

      <div
        v-if="coverAssetId"
        style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 12px"
        data-testid="blog-cover-attached"
      >
        <img
          v-if="blobUrls[coverAssetId]"
          :src="blobUrls[coverAssetId]"
          :alt="`Cover image for ${props.entry.title}`"
          style="width: 100%; max-height: 260px; object-fit: cover; border-radius: var(--cr-radius); border: 1px solid var(--cr-border)"
          data-testid="blog-cover-preview-img"
        />
        <div
          v-if="coverAsset"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
        >
          <strong>{{ coverAsset.name }}</strong>
          <span class="kc-chip kc-mono">{{ coverAsset.media_type }}</span>
          <span>{{ formatBytes(coverAsset.size) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 ${coverAsset.digest.slice(7, 19)}…`"
            :dot="false"
          />
        </div>
      </div>

      <BlogMediaUploadControl
        :entry-id="props.entry.id"
        kind="image"
        :button-label="coverAssetId ? 'Replace cover image' : 'Choose cover image or drop here'"
        test-id-prefix="blog-cover"
        @uploaded="onCoverUploaded"
      />
    </section>

    <!-- Block Editor Toolbar & Ordered Blocks -->
    <section class="cr-card" aria-labelledby="blog-blocks-heading" data-testid="blog-blocks-section">
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px"
      >
        <div>
          <h2 id="blog-blocks-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
            Article Blocks ({{ blocks.length }} / {{ MAX_BLOG_BLOCKS }})
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Add text, video, document, or image blocks. Reorder by dragging handles or using Up/Down keyboard controls.
            Text size: {{ formatBytes(totalTextBytes) }} / {{ formatBytes(MAX_BLOG_TEXT_BYTES) }}.
          </p>
        </div>

        <div
          role="group"
          aria-label="Add blog content block"
          style="display: flex; flex-wrap: wrap; gap: 8px"
          data-testid="blog-add-toolbar"
        >
          <button
            type="button"
            class="cr-btn cr-btn-sm cr-btn-primary"
            :disabled="blocks.length >= MAX_BLOG_BLOCKS"
            data-testid="blog-add-text-btn"
            @click="addBlock('text')"
          >
            + Text
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="blocks.length >= MAX_BLOG_BLOCKS"
            data-testid="blog-add-video-btn"
            @click="addBlock('video')"
          >
            + Video
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="blocks.length >= MAX_BLOG_BLOCKS"
            data-testid="blog-add-document-btn"
            @click="addBlock('document')"
          >
            + Document
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="blocks.length >= MAX_BLOG_BLOCKS"
            data-testid="blog-add-image-btn"
            @click="addBlock('image')"
          >
            + Image
          </button>
        </div>
      </div>

      <div
        v-if="overTotalTextLimit"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 14px"
        data-testid="blog-total-text-limit-error"
      >
        <span>
          Total Markdown text across blocks exceeds {{ formatBytes(MAX_BLOG_TEXT_BYTES) }}
          (<code class="kc-mono">blog_text_too_large</code>).
        </span>
      </div>

      <EmptyState
        v-if="blocks.length === 0"
        title="No article blocks added yet"
        description="Use + Text, + Video, + Document, or + Image above to compose this blog post."
        data-testid="blog-blocks-empty"
      />

      <div
        v-else
        style="display: flex; flex-direction: column; gap: 14px"
        data-testid="blog-blocks-list"
      >
        <BlogBlockCard
          v-for="(block, idx) in blocks"
          :key="block.id"
          :block="block"
          :index="idx"
          :total-blocks="blocks.length"
          :entry-id="props.entry.id"
          :assets="props.entry.assets"
          :blob-urls="blobUrls"
          :is-drag-target="dragOverIndex === idx"
          @move="(dir) => moveBlock(idx, dir)"
          @remove="removeBlock(idx)"
          @dragstart="onBlockDragStart(idx, block.id, $event)"
          @dragover="onBlockDragOver(idx, $event)"
          @drop="onBlockDrop(idx, $event)"
          @dragend="onBlockDragEnd"
          @handle-keydown="onHandleKeydown(idx, block.id, $event)"
          @asset-uploaded="(asset) => onBlockAssetUploaded(block.id, asset)"
          @update-field="(key, val) => updateBlockStringField(block.id, key, val)"
          @set-video-mode="(mode) => setVideoMode(block.id, mode)"
        />
      </div>
    </section>
  </div>
</template>
