<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { EmptyState, FormField, ShellIcon, StatusBadge } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import SafeHtmlProse from '../../components/SafeHtmlProse'
import { renderSafeMarkdown, safeExternalVideoUrl } from '../../model/markdownSafe'
import type {
  AssetView,
  EntryView,
  VersionView,
  VideoChapterPayload,
  VideoDemoContentPayload,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import type { KindDraftContentPayload } from '../registry'
import VideoDemoMediaUploader from './VideoDemoMediaUploader.vue'
import {
  MAX_DESCRIPTION_BYTES,
  MAX_VIDEO_CHAPTERS,
  type VideoMdToolbarAction,
  applyVideoDescriptionToolbar,
  formatChapterTimestamp,
  hydrateEditableVideoDemo,
  removeChapterAt,
  serializeEditableVideoDemo,
  tryAppendChapter,
  tryEditChapterAt,
  utf8Bytes,
} from './videoDemoModel'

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
  'update:draftContent': [payload: VideoDemoContentPayload]
  dirty: [isDirty: boolean]
  entryUpdated: [entry: EntryView]
  refresh: []
}>()

const videoMode = ref<'upload' | 'link'>('upload')
const videoAssetId = ref<string | null>(null)
const videoUrl = ref<string>('')
const posterAssetId = ref<string | null>(null)
const description = ref<string>('')
const chapters = ref<VideoChapterPayload[]>([])

const newChapterTimestamp = ref<string>('')
const newChapterTitle = ref<string>('')
const chapterError = ref<{ field: 'title' | 'timestamp'; code: string; message: string } | null>(
  null,
)

const rowTimestampDrafts = ref<string[]>([])
const rowTitleDrafts = ref<string[]>([])
let lastSyncedJson = ''

function syncRowDraftsFromChapters(list: readonly VideoChapterPayload[]) {
  rowTimestampDrafts.value = list.map((c) => formatChapterTimestamp(c.timestamp_seconds))
  rowTitleDrafts.value = list.map((c) => c.title)
}

function extractIncomingPayload(raw: KindDraftContentPayload): VideoDemoContentPayload {
  if (raw && typeof raw === 'object' && 'chapters' in raw) {
    return raw as VideoDemoContentPayload
  }
  const fallback = props.entry.draft?.video_demo ?? props.entry.video_demo
  if (!fallback) {
    return { video: null, poster_asset_id: null, description: '', chapters: [] }
  }
  return {
    video: fallback.video,
    poster_asset_id: fallback.poster_asset_id,
    description: fallback.description,
    chapters: fallback.chapters.map((c) => ({
      title: c.title,
      timestamp_seconds: c.timestamp_seconds,
    })),
  }
}

watch(
  () => props.draftContent,
  (incoming) => {
    const normalized = extractIncomingPayload(incoming)
    const incomingJson = JSON.stringify(normalized)
    if (incomingJson === lastSyncedJson) return
    const hydrated = hydrateEditableVideoDemo(normalized)
    videoMode.value = hydrated.videoMode
    videoAssetId.value = hydrated.videoAssetId
    videoUrl.value = hydrated.videoUrl
    posterAssetId.value = hydrated.posterAssetId
    description.value = hydrated.description
    chapters.value = hydrated.chapters
    syncRowDraftsFromChapters(hydrated.chapters)
    chapterError.value = null
    lastSyncedJson = JSON.stringify(serializeEditableVideoDemo(hydrated))
    emit('dirty', false)
  },
  { immediate: true },
)

// Authenticated blob previews for uploaded video and poster image
const videoBlobUrl = ref<string | null>(null)
const posterBlobUrl = ref<string | null>(null)
let videoPreviewAbort: AbortController | null = null

function revokeVideoBlob() {
  videoPreviewAbort?.abort()
  videoPreviewAbort = null
  if (videoBlobUrl.value) {
    URL.revokeObjectURL(videoBlobUrl.value)
    videoBlobUrl.value = null
  }
}

function revokePosterBlob() {
  if (posterBlobUrl.value) {
    URL.revokeObjectURL(posterBlobUrl.value)
    posterBlobUrl.value = null
  }
}

function findAsset(assetId: string | null): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

const attachedVideoAsset = computed(() => findAsset(videoAssetId.value))
const attachedPosterAsset = computed(() => findAsset(posterAssetId.value))

watch(
  () => [props.entry.id, videoMode.value, videoAssetId.value, attachedVideoAsset.value?.size] as const,
  async ([eid, mode, aid]) => {
    revokeVideoBlob()
    if (!eid || mode !== 'upload' || !aid) return
    const controller = new AbortController()
    videoPreviewAbort = controller
    try {
      const meta = findAsset(aid)
      const blob = await knowledgeApi.fetchRangedVideoBlob(
        eid,
        aid,
        meta?.size ?? 0,
        meta?.media_type ?? 'video/mp4',
        controller.signal,
      )
      if (!controller.signal.aborted) {
        videoBlobUrl.value = URL.createObjectURL(blob)
      }
    } catch {
      // Handled gracefully
    }
  },
  { immediate: true },
)

watch(
  () => [props.entry.id, posterAssetId.value] as const,
  async ([eid, pid]) => {
    revokePosterBlob()
    if (!eid || !pid) return
    try {
      const blob = await knowledgeApi.downloadAssetBlob(eid, pid)
      if (posterAssetId.value === pid) {
        posterBlobUrl.value = URL.createObjectURL(blob)
      }
    } catch {
      // Handled gracefully
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  revokeVideoBlob()
  revokePosterBlob()
})

function mergeAssetIntoEntry(asset: AssetView) {
  const nextAssets = [...props.entry.assets.filter((a) => a.id !== asset.id), asset]
  emit('entryUpdated', {
    ...props.entry,
    assets: nextAssets,
  })
}

const externalUrlValidationError = computed<{ code: string; message: string } | null>(() => {
  if (videoMode.value !== 'link') return null
  const trimmed = videoUrl.value.trim()
  if (!trimmed) return null
  if (!safeExternalVideoUrl(trimmed)) {
    return {
      code: 'video_link_invalid',
      message:
        'Enter a valid http:// or https:// URL without embedded credentials or whitespace.',
    }
  }
  return null
})

const descriptionBytes = computed(() => utf8Bytes(description.value))
const overDescriptionLimit = computed(() => descriptionBytes.value > MAX_DESCRIPTION_BYTES)

function commitChanges() {
  const payload = serializeEditableVideoDemo({
    videoMode: videoMode.value,
    videoAssetId: videoAssetId.value,
    videoUrl: videoUrl.value,
    posterAssetId: posterAssetId.value,
    description: description.value,
    chapters: chapters.value,
  })
  const nextJson = JSON.stringify(payload)
  const hasInvalidPartialUrl = Boolean(externalUrlValidationError.value)
  const hasUnsavedChapterTyping =
    newChapterTitle.value.trim().length > 0 || newChapterTimestamp.value.trim().length > 0
  emit('dirty', hasInvalidPartialUrl || hasUnsavedChapterTyping)
  if (nextJson !== lastSyncedJson) {
    lastSyncedJson = nextJson
    emit('update:draftContent', payload)
  }
}

function switchVideoMode(mode: 'upload' | 'link') {
  videoMode.value = mode
  commitChanges()
}

function onVideoUploaded(asset: AssetView) {
  mergeAssetIntoEntry(asset)
  videoMode.value = 'upload'
  videoAssetId.value = asset.id
  commitChanges()
}

function clearVideo() {
  videoAssetId.value = null
  videoUrl.value = ''
  commitChanges()
}

function onVideoUrlInput(value: string) {
  videoUrl.value = value
  commitChanges()
}

function onPosterUploaded(asset: AssetView) {
  mergeAssetIntoEntry(asset)
  posterAssetId.value = asset.id
  commitChanges()
}

function clearPoster() {
  posterAssetId.value = null
  commitChanges()
}

function handleAddChapter() {
  chapterError.value = null
  const res = tryAppendChapter(chapters.value, newChapterTitle.value, newChapterTimestamp.value)
  if (!res.ok) {
    chapterError.value = { field: res.field, code: res.code, message: res.message }
    return
  }
  chapters.value = res.chapters
  syncRowDraftsFromChapters(res.chapters)
  newChapterTimestamp.value = ''
  newChapterTitle.value = ''
  commitChanges()
}

function handleCommitChapterRow(index: number) {
  const draftTs = rowTimestampDrafts.value[index] ?? ''
  const draftTitle = rowTitleDrafts.value[index] ?? ''
  const current = chapters.value[index]
  if (!current) return
  if (
    draftTitle.trim() === current.title &&
    draftTs.trim() === formatChapterTimestamp(current.timestamp_seconds)
  ) {
    return
  }
  const res = tryEditChapterAt(chapters.value, index, draftTitle, draftTs)
  if (!res.ok) {
    chapterError.value = { field: res.field, code: res.code, message: res.message }
    // Restore valid row values so the table stays strictly time-ordered
    syncRowDraftsFromChapters(chapters.value)
    return
  }
  chapterError.value = null
  chapters.value = res.chapters
  syncRowDraftsFromChapters(res.chapters)
  commitChanges()
}

function handleRemoveChapter(index: number) {
  chapterError.value = null
  chapters.value = removeChapterAt(chapters.value, index)
  syncRowDraftsFromChapters(chapters.value)
  commitChanges()
}

const TOOLBAR_ITEMS: ReadonlyArray<{ action: VideoMdToolbarAction; label: string }> = [
  { action: 'heading', label: 'Heading' },
  { action: 'bold', label: 'Bold' },
  { action: 'italic', label: 'Italic' },
  { action: 'list', label: 'List' },
  { action: 'link', label: 'Link' },
  { action: 'code', label: 'Code' },
  { action: 'quote', label: 'Quote' },
]

function applyDescriptionToolbar(action: VideoMdToolbarAction) {
  const el = document.querySelector<HTMLTextAreaElement>('[data-testid="vd-description-input"]')
  const selStart = el?.selectionStart ?? description.value.length
  const selEnd = el?.selectionEnd ?? description.value.length
  const formatted = applyVideoDescriptionToolbar(description.value, selStart, selEnd, action)
  description.value = formatted.text
  commitChanges()
  void nextTick(() => {
    const target = document.querySelector<HTMLTextAreaElement>(
      '[data-testid="vd-description-input"]',
    )
    if (target) {
      target.focus()
      target.setSelectionRange(formatted.selectionStart, formatted.selectionEnd)
    }
  })
}

function onDescriptionInput(value: string) {
  description.value = value
  commitChanges()
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 18px" data-testid="video-demo-editor">
    <!-- 1. Video Source (Upload OR External Link) -->
    <section class="cr-card" aria-labelledby="vd-video-heading" data-testid="vd-video-section">
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="vd-video-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
            Video Source
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Required before publishing: upload one MP4/WebM/Ogg recording or link an external URL.
          </p>
        </div>

        <div style="display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap">
          <div role="group" aria-label="Video demo source mode" style="display: inline-flex; gap: 6px">
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              :class="{ 'cr-btn-primary': videoMode === 'upload' }"
              :aria-pressed="videoMode === 'upload'"
              data-testid="vd-mode-upload"
              @click="switchVideoMode('upload')"
            >
              Upload video
            </button>
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              :class="{ 'cr-btn-primary': videoMode === 'link' }"
              :aria-pressed="videoMode === 'link'"
              data-testid="vd-mode-link"
              @click="switchVideoMode('link')"
            >
              External link
            </button>
          </div>

          <button
            v-if="videoAssetId || videoUrl.trim()"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-danger"
            data-testid="vd-clear-video-btn"
            @click="clearVideo"
          >
            <ShellIcon name="trash" :size="14" />
            Clear video
          </button>
        </div>
      </div>

      <template v-if="videoMode === 'upload'">
        <div
          v-if="videoAssetId"
          style="display: flex; flex-direction: column; gap: 10px; margin-bottom: 12px; padding: 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface-subtle)"
          data-testid="vd-uploaded-video-summary"
        >
          <video
            v-if="videoBlobUrl"
            controls
            preload="metadata"
            class="kc-video-player"
            :src="videoBlobUrl"
            :poster="posterBlobUrl ?? undefined"
            data-testid="vd-editor-video-player"
          >
            Your browser does not support HTML5 video playback.
          </video>

          <div
            v-if="attachedVideoAsset"
            style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
          >
            <strong>{{ attachedVideoAsset.name }}</strong>
            <span class="kc-chip kc-mono">{{ attachedVideoAsset.media_type }}</span>
            <span>{{ formatBytes(attachedVideoAsset.size) }}</span>
            <StatusBadge
              status="verified"
              tone="success"
              :label="`SHA-256 ${attachedVideoAsset.digest.slice(7, 19)}…`"
              :dot="false"
            />
          </div>
        </div>

        <VideoDemoMediaUploader
          :entry-id="props.entry.id"
          kind="video"
          :button-label="
            videoAssetId
              ? 'Replace uploaded video'
              : 'Choose video file (MP4, WebM, Ogg) or drop here'
          "
          test-id-prefix="vd-video"
          @uploaded="onVideoUploaded"
        />
      </template>

      <template v-else>
        <FormField
          v-slot="{ id, describedby, invalid }"
          label="External video URL (https://)"
          required
          help="Stored as reference text only; never fetched by the platform server."
          :error="externalUrlValidationError?.message"
          :code="externalUrlValidationError?.code"
        >
          <input
            :id="id"
            :value="videoUrl"
            type="url"
            maxlength="2048"
            class="cr-input"
            :class="{ invalid }"
            :aria-describedby="describedby"
            placeholder="https://videos.example.invalid/edr-walkthrough"
            data-testid="vd-video-url-input"
            @input="onVideoUrlInput(($event.target as HTMLInputElement).value)"
          />
        </FormField>
      </template>
    </section>

    <!-- 2. Optional Poster Image -->
    <section class="cr-card" aria-labelledby="vd-poster-heading" data-testid="vd-poster-section">
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="vd-poster-heading" style="margin: 0; font-size: 15.5px; font-weight: 700">
            Poster Image (Optional)
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Thumbnail shown on the video player before playback starts.
          </p>
        </div>

        <button
          v-if="posterAssetId"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          data-testid="vd-clear-poster-btn"
          @click="clearPoster"
        >
          <ShellIcon name="trash" :size="14" />
          Remove poster
        </button>
      </div>

      <div
        v-if="posterAssetId"
        style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px"
        data-testid="vd-poster-attached"
      >
        <img
          v-if="posterBlobUrl"
          :src="posterBlobUrl"
          :alt="`Poster image for ${props.entry.title}`"
          style="max-width: 320px; max-height: 200px; object-fit: cover; border-radius: var(--cr-radius); border: 1px solid var(--cr-border)"
          data-testid="vd-poster-preview-img"
        />
        <div
          v-if="attachedPosterAsset"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
        >
          <strong>{{ attachedPosterAsset.name }}</strong>
          <span class="kc-chip kc-mono">{{ attachedPosterAsset.media_type }}</span>
          <span>{{ formatBytes(attachedPosterAsset.size) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 ${attachedPosterAsset.digest.slice(7, 19)}…`"
            :dot="false"
          />
        </div>
      </div>

      <VideoDemoMediaUploader
        :entry-id="props.entry.id"
        kind="image"
        :button-label="
          posterAssetId
            ? 'Replace poster image'
            : 'Choose poster image (PNG, JPEG, GIF) or drop here'
        "
        test-id-prefix="vd-poster"
        @uploaded="onPosterUploaded"
      />
    </section>

    <!-- 3. Chapters Table (Strictly Increasing Timestamps) -->
    <section class="cr-card" aria-labelledby="vd-chapters-heading" data-testid="vd-chapters-section">
      <div style="margin-bottom: 12px">
        <h2 id="vd-chapters-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
          Chapters ({{ chapters.length }} / {{ MAX_VIDEO_CHAPTERS }})
        </h2>
        <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
          Chapters are kept in strictly increasing time order. Clicking a chapter in the reader seeks playback.
        </p>
      </div>

      <div
        v-if="chapterError"
        class="cr-banner cr-banner-danger"
        role="alert"
        style="margin-bottom: 12px"
        data-testid="vd-chapter-error"
      >
        <span>
          {{ chapterError.message }}
          (<code class="kc-mono" data-testid="vd-chapter-error-code">{{ chapterError.code }}</code>)
        </span>
      </div>

      <div
        v-if="chapters.length > 0"
        class="cr-table-scroll"
        style="margin-bottom: 14px"
        tabindex="0"
        role="region"
        aria-label="Video demo chapters table"
      >
        <table class="cr-table" data-testid="vd-chapters-table">
          <caption>Video demo chapters</caption>
          <thead>
            <tr>
              <th scope="col" style="width: 60px">#</th>
              <th scope="col" style="width: 170px">Timestamp</th>
              <th scope="col">Chapter Title</th>
              <th scope="col" style="width: 120px; text-align: right">Actions</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="(ch, idx) in chapters"
              :key="`${idx}-${ch.timestamp_seconds}`"
              :data-testid="`vd-chapter-row-${idx}`"
            >
              <td class="kc-mono">{{ idx + 1 }}</td>
              <td>
                <input
                  v-model="rowTimestampDrafts[idx]"
                  type="text"
                  class="cr-input kc-mono"
                  :aria-label="`Chapter ${idx + 1} timestamp`"
                  :data-testid="`vd-chapter-row-timestamp-${idx}`"
                  @change="handleCommitChapterRow(idx)"
                  @keydown.enter.prevent="handleCommitChapterRow(idx)"
                />
              </td>
              <td>
                <input
                  v-model="rowTitleDrafts[idx]"
                  type="text"
                  maxlength="200"
                  class="cr-input"
                  :aria-label="`Chapter ${idx + 1} title`"
                  :data-testid="`vd-chapter-row-title-${idx}`"
                  @change="handleCommitChapterRow(idx)"
                  @keydown.enter.prevent="handleCommitChapterRow(idx)"
                />
              </td>
              <td style="text-align: right">
                <button
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  :aria-label="`Remove chapter ${idx + 1} (${ch.title})`"
                  :data-testid="`vd-chapter-remove-${idx}`"
                  @click="handleRemoveChapter(idx)"
                >
                  Remove
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <EmptyState
        v-else
        title="No chapters added yet"
        description="Add timestamps and chapter titles below in strictly increasing order (e.g. 0:00, 0:30, 1:45)."
        data-testid="vd-chapters-empty"
      />

      <div
        class="cr-fieldset"
        style="margin-top: 12px; margin-bottom: 0; padding-bottom: 12px"
        data-testid="vd-add-chapter-form"
      >
        <div style="font-size: 13px; font-weight: 700; margin-bottom: 8px">
          Add Chapter
        </div>
        <div
          style="display: grid; grid-template-columns: minmax(160px, 210px) minmax(0, 1fr) auto; gap: 10px; align-items: start"
        >
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Timestamp (MM:SS or s)"
            help="Must increase after last chapter."
            :error="chapterError?.field === 'timestamp' ? chapterError.message : undefined"
            :code="chapterError?.field === 'timestamp' ? chapterError.code : undefined"
          >
            <input
              :id="id"
              v-model="newChapterTimestamp"
              type="text"
              class="cr-input kc-mono"
              :class="{ invalid }"
              :aria-describedby="describedby"
              placeholder="0:00"
              data-testid="vd-chapter-timestamp-input"
              @input="commitChanges"
              @keydown.enter.prevent="handleAddChapter"
            />
          </FormField>

          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Chapter title"
            help="Shown in the seekable chapter list."
            :error="chapterError?.field === 'title' ? chapterError.message : undefined"
            :code="chapterError?.field === 'title' ? chapterError.code : undefined"
          >
            <input
              :id="id"
              v-model="newChapterTitle"
              type="text"
              maxlength="200"
              class="cr-input"
              :class="{ invalid }"
              :aria-describedby="describedby"
              placeholder="e.g. Lab Architecture Overview"
              data-testid="vd-chapter-title-input"
              @input="commitChanges"
              @keydown.enter.prevent="handleAddChapter"
            />
          </FormField>

          <div style="padding-top: 23px">
            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="chapters.length >= MAX_VIDEO_CHAPTERS"
              data-testid="vd-add-chapter-btn"
              @click="handleAddChapter"
            >
              Add chapter
            </button>
          </div>
        </div>
      </div>
    </section>

    <!-- 4. Markdown Description / Transcript + Safe Live Preview -->
    <section
      class="cr-card"
      aria-labelledby="vd-description-heading"
      data-testid="vd-description-section"
    >
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="vd-description-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
            Description &amp; Transcript (Markdown)
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
            Sanitized Markdown walkthrough or transcript ({{ formatBytes(descriptionBytes) }} /
            {{ formatBytes(MAX_DESCRIPTION_BYTES) }}).
          </p>
        </div>

        <div
          role="toolbar"
          aria-label="Markdown formatting toolbar for video description"
          style="display: flex; flex-wrap: wrap; gap: 6px"
          data-testid="vd-description-toolbar"
        >
          <button
            v-for="item in TOOLBAR_ITEMS"
            :key="item.action"
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-label="`${item.label} (description)`"
            :data-testid="`vd-md-${item.action}`"
            @click="applyDescriptionToolbar(item.action)"
          >
            {{ item.label }}
          </button>
        </div>
      </div>

      <div class="kc-split-editor">
        <div>
          <FormField
            v-slot="{ id, describedby, invalid }"
            label="Markdown description"
            :error="
              overDescriptionLimit
                ? `Description exceeds ${formatBytes(MAX_DESCRIPTION_BYTES)}.`
                : undefined
            "
            :code="overDescriptionLimit ? 'description_too_large' : undefined"
          >
            <textarea
              :id="id"
              :value="description"
              rows="10"
              class="cr-textarea kc-mono"
              :class="{ invalid }"
              :aria-describedby="describedby"
              placeholder="Write video demo notes, prerequisites, or transcript in Markdown…"
              data-testid="vd-description-input"
              @input="onDescriptionInput(($event.target as HTMLTextAreaElement).value)"
            />
          </FormField>
        </div>

        <div>
          <div class="cr-kit-field-label" style="margin-bottom: 5px">
            Safe Live Preview
          </div>
          <div
            class="cr-card"
            style="min-height: 224px; background: var(--cr-surface-subtle)"
            data-testid="vd-description-preview"
          >
            <SafeHtmlProse :html="renderSafeMarkdown(description)" />
          </div>
        </div>
      </div>
    </section>
  </div>
</template>
