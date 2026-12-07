<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError, EmptyState, ErrorBanner, StatusBadge } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import SafeHtmlProse from '../../components/SafeHtmlProse'
import {
  renderSafeMarkdown,
  safeExternalVideoUrl,
  sanitizeRenderedScriptHtml,
} from '../../model/markdownSafe'
import type {
  AssetView,
  EntryView,
  VersionView,
  VideoChapterView,
  VideoDemoContentView,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import { activeChapterIndexForTime, formatChapterTimestamp } from './videoDemoModel'

const props = defineProps<{
  entry: EntryView
  selectedVersion?: VersionView | null
  versions?: readonly VersionView[]
  canEdit?: boolean
  canManage?: boolean
  canUse?: boolean
  canLaunch?: boolean
}>()

const route = useRoute()

const isEditPreview = computed(
  () => route.name === 'knowledge-entry-edit' || route.path.endsWith('/edit'),
)

const activeContent = computed<VideoDemoContentView>(() => {
  const src = isEditPreview.value
    ? props.entry.video_demo
    : (props.selectedVersion?.video_demo ?? props.entry.video_demo)
  return (
    src ?? {
      video: null,
      poster_asset_id: null,
      description: '',
      description_html: '',
      chapters: [],
    }
  )
})

const playerEl = ref<HTMLVideoElement | null>(null)
const videoBlobUrl = ref<string | null>(null)
const posterBlobUrl = ref<string | null>(null)
const loadingVideo = ref(false)
const streamError = ref<ApiError | { code?: string; message?: string } | null>(null)

const currentSeconds = ref(0)
const pendingSeekSeconds = ref<number | null>(null)
let videoLoadController: AbortController | null = null

function findAsset(assetId: string | null | undefined): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

const videoAsset = computed(() =>
  activeContent.value.video?.kind === 'asset'
    ? findAsset(activeContent.value.video.asset_id)
    : null,
)

function revokeVideoBlob() {
  videoLoadController?.abort()
  videoLoadController = null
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

watch(
  () =>
    [
      props.entry.id,
      activeContent.value.video?.kind,
      activeContent.value.video?.asset_id,
      videoAsset.value?.size,
    ] as const,
  async ([eid, kind, aid]) => {
    revokeVideoBlob()
    streamError.value = null
    currentSeconds.value = 0
    pendingSeekSeconds.value = null
    if (!eid || kind !== 'asset' || !aid) return

    const controller = new AbortController()
    videoLoadController = controller
    loadingVideo.value = true
    try {
      const blob = await knowledgeApi.fetchRangedVideoBlob(
        eid,
        aid,
        videoAsset.value?.size ?? 0,
        videoAsset.value?.media_type ?? 'video/mp4',
        controller.signal,
      )
      if (!controller.signal.aborted) {
        videoBlobUrl.value = URL.createObjectURL(blob)
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        streamError.value =
          err instanceof ApiError
            ? err
            : {
                code: 'video_stream_failed',
                message: err instanceof Error ? err.message : String(err),
              }
      }
    } finally {
      if (videoLoadController === controller) {
        loadingVideo.value = false
      }
    }
  },
  { immediate: true },
)

watch(
  () => [props.entry.id, activeContent.value.poster_asset_id] as const,
  async ([eid, pid]) => {
    revokePosterBlob()
    if (!eid || !pid) return
    try {
      const blob = await knowledgeApi.downloadAssetBlob(eid, pid)
      if (activeContent.value.poster_asset_id === pid) {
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

const safeExternalHref = computed<string | null>(() => {
  if (activeContent.value.video?.kind !== 'link') return null
  return safeExternalVideoUrl(activeContent.value.video.url)
})

const safeDescriptionHtml = computed<string>(() => {
  const raw =
    activeContent.value.description_html ||
    renderSafeMarkdown(activeContent.value.description ?? '')
  return sanitizeRenderedScriptHtml(raw)
})

const activeChapterIdx = computed(() =>
  activeChapterIndexForTime(activeContent.value.chapters, currentSeconds.value),
)

const activeChapter = computed<VideoChapterView | null>(() =>
  activeChapterIdx.value >= 0
    ? (activeContent.value.chapters[activeChapterIdx.value] ?? null)
    : null,
)

function onLoadedMetadata() {
  const el = playerEl.value
  if (!el) return
  if (pendingSeekSeconds.value !== null) {
    const target = pendingSeekSeconds.value
    pendingSeekSeconds.value = null
    el.currentTime = target
    currentSeconds.value = el.currentTime
  }
}

function onTimeUpdate() {
  const el = playerEl.value
  if (!el) return
  currentSeconds.value = el.currentTime
}

function seekToChapter(chapter: VideoChapterView) {
  const target = chapter.timestamp_seconds
  currentSeconds.value = target
  const el = playerEl.value
  if (!el) return
  if (el.readyState >= 1) {
    el.currentTime = target
  } else {
    pendingSeekSeconds.value = target
  }
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 18px" data-testid="video-demo-reader">
    <!-- Video Player / External Link Section -->
    <section class="cr-card" aria-labelledby="vd-reader-player-heading" data-testid="vd-reader-player-card">
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <h2 id="vd-reader-player-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
          Video Walkthrough
        </h2>
        <div style="display: inline-flex; align-items: center; gap: 8px">
          <span
            v-if="activeChapter"
            class="kc-chip"
            data-testid="vd-active-chapter"
          >
            Chapter: {{ formatChapterTimestamp(activeChapter.timestamp_seconds) }} — {{ activeChapter.title }}
          </span>
          <span class="kc-chip kc-mono" data-testid="vd-current-time">
            {{ formatChapterTimestamp(currentSeconds) }}
          </span>
        </div>
      </div>

      <ErrorBanner
        v-if="streamError"
        :error="streamError"
        dismissible
        @dismiss="streamError = null"
      />

      <div
        v-if="activeContent.video?.kind === 'asset'"
        style="display: flex; flex-direction: column; gap: 10px"
      >
        <video
          v-if="videoBlobUrl"
          ref="playerEl"
          controls
          preload="metadata"
          class="kc-video-player"
          :src="videoBlobUrl"
          :poster="posterBlobUrl ?? undefined"
          data-testid="vd-reader-player"
          @loadedmetadata="onLoadedMetadata"
          @timeupdate="onTimeUpdate"
          @seeked="onTimeUpdate"
        >
          Your browser does not support HTML5 video playback.
        </video>
        <div v-else-if="loadingVideo" class="cr-loading-state" style="padding: 24px">
          <span>Loading authenticated video stream…</span>
        </div>

        <div
          v-if="videoAsset"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
          data-testid="vd-reader-asset-meta"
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

      <div
        v-else-if="activeContent.video?.kind === 'link'"
        style="display: flex; flex-direction: column; gap: 12px"
      >
        <img
          v-if="posterBlobUrl"
          :src="posterBlobUrl"
          :alt="`Poster image for ${props.entry.title}`"
          style="width: 100%; max-height: 320px; object-fit: cover; border-radius: var(--cr-radius); border: 1px solid var(--cr-border)"
          data-testid="vd-reader-poster"
        />

        <div
          class="cr-banner cr-banner-info"
          style="align-items: center; justify-content: space-between; flex-wrap: wrap"
          data-testid="vd-reader-external-card"
        >
          <div style="display: flex; flex-direction: column; gap: 4px; min-width: 0">
            <strong>External Video Demo Link</strong>
            <code
              class="kc-mono"
              style="word-break: break-all"
              data-testid="vd-reader-external-url"
            >
              {{ activeContent.video.url }}
            </code>
            <span style="font-size: 12px">
              External link — stored as reference only; never fetched by the platform server.
            </span>
          </div>

          <a
            v-if="safeExternalHref"
            :href="safeExternalHref"
            target="_blank"
            rel="noopener noreferrer nofollow"
            class="cr-btn cr-btn-primary"
            data-testid="vd-reader-external-open"
          >
            Open External Video
          </a>
        </div>
      </div>

      <EmptyState
        v-else
        title="No video attached yet"
        description="Upload an MP4/WebM/Ogg recording or save an external link in the editor."
        data-testid="vd-reader-empty-video"
      />
    </section>

    <!-- Seekable Chapters List -->
    <section
      v-if="activeContent.chapters.length > 0"
      class="cr-card"
      aria-labelledby="vd-reader-chapters-heading"
      data-testid="vd-reader-chapters"
    >
      <h2
        id="vd-reader-chapters-heading"
        style="margin: 0 0 12px; font-size: 15.5px; font-weight: 700"
      >
        Chapters ({{ activeContent.chapters.length }})
      </h2>

      <ol
        style="list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px"
      >
        <li
          v-for="(ch, idx) in activeContent.chapters"
          :key="`${idx}-${ch.timestamp_seconds}`"
        >
          <button
            type="button"
            class="kc-version-btn"
            style="width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 9px 12px; border-radius: 8px; cursor: pointer; text-align: left"
            :style="{
              border:
                activeChapterIdx === idx
                  ? '1px solid var(--cr-primary)'
                  : '1px solid var(--cr-border)',
              background:
                activeChapterIdx === idx
                  ? 'var(--cr-primary-soft)'
                  : 'var(--cr-surface-subtle)',
              color: 'var(--cr-ink)',
            }"
            :aria-current="activeChapterIdx === idx ? 'step' : undefined"
            :data-testid="`vd-chapter-seek-${idx}`"
            @click="seekToChapter(ch)"
          >
            <span style="display: inline-flex; align-items: center; gap: 10px">
              <code class="kc-mono" style="font-weight: 700">
                {{ formatChapterTimestamp(ch.timestamp_seconds) }}
              </code>
              <span style="font-weight: 600">{{ ch.title }}</span>
            </span>
            <span style="font-size: 12px; color: var(--cr-ink-secondary)">
              Seek
            </span>
          </button>
        </li>
      </ol>
    </section>

    <!-- Safe Markdown Description / Transcript -->
    <section
      v-if="safeDescriptionHtml"
      class="cr-card"
      aria-labelledby="vd-reader-desc-heading"
      data-testid="vd-reader-description-card"
    >
      <h2
        id="vd-reader-desc-heading"
        style="margin: 0 0 12px; font-size: 15.5px; font-weight: 700"
      >
        Description &amp; Notes
      </h2>
      <div data-testid="vd-reader-description">
        <SafeHtmlProse :html="safeDescriptionHtml" />
      </div>
    </section>
  </div>
</template>
