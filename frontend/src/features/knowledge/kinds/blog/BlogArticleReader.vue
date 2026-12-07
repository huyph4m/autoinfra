<script setup lang="ts">
import { computed, ref } from 'vue'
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
  BlogBlockView,
  BlogContentView,
  EntryView,
  VersionView,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import { estimateReadingTimeMinutes } from './blogModel'
import { useBlogAssetBlobs } from './useBlogAssetBlobs'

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
const downloadError = ref<ApiError | { code?: string; message?: string } | null>(null)
const downloadingAssetId = ref<string | null>(null)

const isEditPreview = computed(
  () => route.name === 'knowledge-entry-edit' || route.path.endsWith('/edit'),
)

const activeBlog = computed<BlogContentView>(() => {
  if (isEditPreview.value) {
    return props.entry.blog ?? { cover_asset_id: null, blocks: [] }
  }
  return props.selectedVersion?.blog ?? props.entry.blog ?? { cover_asset_id: null, blocks: [] }
})

const readingMinutes = computed(() =>
  estimateReadingTimeMinutes(activeBlog.value.blocks, props.entry.estimated_duration_minutes),
)

const entryIdRef = computed(() => props.entry.id)
const assetsRef = computed<readonly AssetView[]>(() => props.entry.assets)
const wantedBlobIds = computed<string[]>(() => {
  const ids: string[] = []
  if (activeBlog.value.cover_asset_id) {
    ids.push(activeBlog.value.cover_asset_id)
  }
  for (const b of activeBlog.value.blocks) {
    if (b.kind === 'image' && b.asset_id) {
      ids.push(b.asset_id)
    } else if (b.kind === 'video' && b.video?.kind === 'asset' && b.video.asset_id) {
      ids.push(b.video.asset_id)
    }
  }
  return ids
})

const { blobUrls, loadingIds } = useBlogAssetBlobs(entryIdRef, assetsRef, wantedBlobIds)

function findAsset(assetId: string | null | undefined): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

function safeBlockHtml(block: BlogBlockView): string {
  const raw = block.html ?? renderSafeMarkdown(block.markdown ?? '')
  return sanitizeRenderedScriptHtml(raw)
}

function safeVideoHref(block: BlogBlockView): string | null {
  if (block.video?.kind !== 'link') return null
  return safeExternalVideoUrl(block.video.url)
}

async function downloadDocument(asset: AssetView) {
  if (downloadingAssetId.value) return
  downloadError.value = null
  downloadingAssetId.value = asset.id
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
    downloadError.value =
      err instanceof ApiError
        ? err
        : { code: 'download_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    downloadingAssetId.value = null
  }
}
</script>

<template>
  <article
    class="cr-card"
    style="display: flex; flex-direction: column; gap: 20px"
    data-testid="blog-article-reader"
  >
    <div
      style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding-bottom: 12px; border-bottom: 1px solid var(--cr-border)"
    >
      <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
        <span class="kc-chip" data-testid="blog-reading-time">
          {{ readingMinutes }} min read
        </span>
        <span class="kc-chip">
          {{ activeBlog.blocks.length }} {{ activeBlog.blocks.length === 1 ? 'block' : 'blocks' }}
        </span>
      </div>
      <span style="font-size: 12.5px; color: var(--cr-ink-secondary)">
        Author: <strong>{{ props.selectedVersion?.author ?? props.entry.author }}</strong>
      </span>
    </div>

    <ErrorBanner
      v-if="downloadError"
      :error="downloadError"
      dismissible
      @dismiss="downloadError = null"
    />

    <!-- Optional Cover Image -->
    <figure
      v-if="activeBlog.cover_asset_id && blobUrls[activeBlog.cover_asset_id]"
      style="margin: 0"
      data-testid="blog-reader-cover"
    >
      <img
        :src="blobUrls[activeBlog.cover_asset_id]"
        :alt="`Cover image for ${props.entry.title}`"
        style="width: 100%; max-height: 340px; object-fit: cover; border-radius: var(--cr-radius); border: 1px solid var(--cr-border)"
        data-testid="blog-cover-image"
      />
    </figure>

    <!-- Ordered Article Blocks -->
    <div
      v-if="activeBlog.blocks.length > 0"
      style="display: flex; flex-direction: column; gap: 20px"
      data-testid="blog-reader-blocks"
    >
      <div
        v-for="(block, idx) in activeBlog.blocks"
        :key="block.id || `block-${idx}`"
        :data-testid="`blog-reader-block-${block.id}`"
        :data-block-kind="block.kind"
      >
        <!-- 1. Text Block (Safe Vue VNodes, never innerHTML / v-html) -->
        <div
          v-if="block.kind === 'text'"
          :data-testid="`blog-reader-text-${block.id}`"
        >
          <SafeHtmlProse :html="safeBlockHtml(block)" />
        </div>

        <!-- 2. Video Block (Ranged Asset Stream OR External Link Card) -->
        <figure
          v-else-if="block.kind === 'video'"
          style="margin: 0; display: flex; flex-direction: column; gap: 10px"
          :data-testid="`blog-reader-video-${block.id}`"
        >
          <template v-if="block.video?.kind === 'asset' && block.video.asset_id">
            <video
              v-if="blobUrls[block.video.asset_id]"
              controls
              preload="metadata"
              class="kc-video-player"
              :src="blobUrls[block.video.asset_id]"
              :data-testid="`blog-reader-video-player-${block.id}`"
            >
              Your browser does not support HTML5 video playback.
            </video>
            <div
              v-else-if="loadingIds[block.video.asset_id]"
              class="cr-loading-state"
              style="padding: 18px"
            >
              <span>Loading authenticated video stream…</span>
            </div>

            <div
              v-if="findAsset(block.video.asset_id)"
              style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12px; color: var(--cr-ink-secondary)"
            >
              <strong>{{ findAsset(block.video.asset_id)?.name }}</strong>
              <span class="kc-chip kc-mono">{{ findAsset(block.video.asset_id)?.media_type }}</span>
              <span>{{ formatBytes(findAsset(block.video.asset_id)?.size ?? 0) }}</span>
              <StatusBadge
                status="verified"
                tone="success"
                :label="`SHA-256 ${findAsset(block.video.asset_id)?.digest.slice(7, 19)}…`"
                :dot="false"
              />
            </div>
          </template>

          <div
            v-else-if="block.video?.kind === 'link'"
            class="cr-banner cr-banner-info"
            style="align-items: center; justify-content: space-between; flex-wrap: wrap"
            :data-testid="`blog-reader-video-link-${block.id}`"
          >
            <div style="display: flex; flex-direction: column; gap: 4px; min-width: 0">
              <strong>External Video Link</strong>
              <code
                class="kc-mono"
                style="word-break: break-all"
                :data-testid="`blog-reader-video-url-${block.id}`"
              >
                {{ block.video.url }}
              </code>
              <span style="font-size: 12px">
                External link — stored as reference only; never fetched by the platform server.
              </span>
            </div>

            <a
              v-if="safeVideoHref(block)"
              :href="safeVideoHref(block) ?? undefined"
              target="_blank"
              rel="noopener noreferrer nofollow"
              class="cr-btn cr-btn-primary"
              :data-testid="`blog-reader-video-open-${block.id}`"
            >
              Open External Video
            </a>
          </div>

          <figcaption
            v-if="block.caption"
            style="font-size: 12.5px; color: var(--cr-ink-secondary)"
          >
            {{ block.caption }}
          </figcaption>
        </figure>

        <!-- 3. Document Block (Name, Type, Size, Checksum Status, Download — NEVER Rendered Inline) -->
        <div
          v-else-if="block.kind === 'document'"
          class="cr-card"
          style="background: var(--cr-surface-subtle); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 14px"
          :data-testid="`blog-reader-document-${block.id}`"
        >
          <template v-if="findAsset(block.asset_id)">
            <div style="display: flex; flex-direction: column; gap: 6px; min-width: 0">
              <div v-if="block.title" style="font-size: 14.5px; font-weight: 700; color: var(--cr-ink)">
                {{ block.title }}
              </div>
              <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px">
                <strong :data-testid="`blog-doc-name-${block.id}`">
                  {{ findAsset(block.asset_id)?.name }}
                </strong>
                <span class="kc-chip kc-mono" :data-testid="`blog-doc-type-${block.id}`">
                  {{ findAsset(block.asset_id)?.media_type }}
                </span>
                <span :data-testid="`blog-doc-size-${block.id}`">
                  {{ formatBytes(findAsset(block.asset_id)?.size ?? 0) }}
                </span>
                <span :data-testid="`blog-doc-checksum-${block.id}`">
                  <StatusBadge
                    status="verified"
                    tone="success"
                    :label="`SHA-256 verified (${findAsset(block.asset_id)?.digest.slice(0, 22)}…)`"
                    :dot="false"
                  />
                </span>
              </div>
            </div>

            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="downloadingAssetId === block.asset_id"
              :data-testid="`blog-doc-download-${block.id}`"
              @click="downloadDocument(findAsset(block.asset_id)!)"
            >
              {{ downloadingAssetId === block.asset_id ? 'Downloading…' : 'Download' }}
            </button>
          </template>

          <span v-else style="font-size: 13px; color: var(--cr-ink-secondary)">
            Document asset unavailable.
          </span>
        </div>

        <!-- 4. Image Block -->
        <figure
          v-else-if="block.kind === 'image'"
          style="margin: 0; display: flex; flex-direction: column; gap: 8px"
          :data-testid="`blog-reader-image-${block.id}`"
        >
          <img
            v-if="block.asset_id && blobUrls[block.asset_id]"
            :src="blobUrls[block.asset_id]"
            :alt="block.alt || findAsset(block.asset_id)?.name || 'Blog illustration'"
            style="max-width: 100%; max-height: 440px; object-fit: contain; border-radius: var(--cr-radius); border: 1px solid var(--cr-border)"
            :data-testid="`blog-reader-image-el-${block.id}`"
          />
          <figcaption
            v-if="block.caption"
            style="font-size: 12.5px; color: var(--cr-ink-secondary)"
          >
            {{ block.caption }}
          </figcaption>
        </figure>
      </div>
    </div>

    <EmptyState
      v-else-if="!activeBlog.cover_asset_id"
      title="No article content published yet"
      description="This blog entry currently has summary metadata only."
      data-testid="blog-reader-empty"
    />
  </article>
</template>
