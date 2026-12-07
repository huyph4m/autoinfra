<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ApiError, EmptyState, ErrorBanner, StatusBadge } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import type {
  AssetView,
  EntryView,
  PresentationContentView,
  VersionView,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import type { KindDraftContentPayload } from '../registry'
import PresentationOutlinePanel from './PresentationOutlinePanel.vue'
import {
  formatSlideCountLabel,
  resolveActivePresentationContent,
} from './presentationModel'

const props = defineProps<{
  entry: EntryView
  selectedVersion?: VersionView | null
  versions?: readonly VersionView[]
  draftContent?: KindDraftContentPayload
  canEdit?: boolean
  canManage?: boolean
  canUse?: boolean
  canLaunch?: boolean
}>()

const route = useRoute()
const downloadError = ref<ApiError | { code?: string; message?: string } | null>(null)
const downloadingTarget = ref<'pptx' | 'pdf' | null>(null)

const isEditPreview = computed(
  () => route.name === 'knowledge-entry-edit' || route.path.endsWith('/edit'),
)

const activePresentation = computed<PresentationContentView>(() =>
  resolveActivePresentationContent({
    isEditPreview: isEditPreview.value,
    draftContent: props.draftContent,
    selectedVersion: props.selectedVersion,
    entry: props.entry,
  }),
)

const activeVersionLabel = computed<string>(() => {
  if (isEditPreview.value) return 'Draft preview'
  const num = props.selectedVersion?.number ?? props.entry.version
  return num > 0 ? `v${num}` : 'Draft'
})

const displayedAuthor = computed<string>(
  () => props.selectedVersion?.author ?? props.entry.author,
)

function findAsset(assetId: string | null | undefined): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

const deckAsset = computed(() => findAsset(activePresentation.value.deck_asset_id))
const pdfAsset = computed(() => findAsset(activePresentation.value.pdf_asset_id))

async function triggerAssetDownload(
  assetId: string | null,
  fallbackName: string,
  target: 'pptx' | 'pdf',
) {
  if (!assetId || downloadingTarget.value) return
  downloadError.value = null
  downloadingTarget.value = target
  try {
    const meta = findAsset(assetId)
    const blob = await knowledgeApi.downloadAssetBlob(props.entry.id, assetId)
    const objUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objUrl
    link.download = meta?.name ?? fallbackName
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
    downloadingTarget.value = null
  }
}

function downloadPptx() {
  const num = props.selectedVersion?.number ?? props.entry.version
  const fallback = num > 0 ? `presentation-v${num}.pptx` : 'presentation.pptx'
  void triggerAssetDownload(activePresentation.value.deck_asset_id, fallback, 'pptx')
}

function downloadPdf() {
  const num = props.selectedVersion?.number ?? props.entry.version
  const fallback = num > 0 ? `presentation-v${num}.pdf` : 'presentation.pdf'
  void triggerAssetDownload(activePresentation.value.pdf_asset_id, fallback, 'pdf')
}
</script>

<template>
  <article
    class="cr-card"
    style="display: flex; flex-direction: column; gap: 20px"
    data-testid="presentation-reader"
  >
    <!-- Top metadata & attachment download bar (NEVER renders Office or PDF files inline) -->
    <div
      style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 14px; border-bottom: 1px solid var(--cr-border)"
    >
      <div style="display: flex; flex-direction: column; gap: 6px; min-width: 0">
        <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
          <span class="kc-chip" data-testid="pres-reader-slide-count">
            {{ formatSlideCountLabel(activePresentation.outline.slide_count) }}
          </span>
          <span class="kc-chip kc-mono" data-testid="pres-reader-version">
            {{ activeVersionLabel }}
          </span>
          <span style="font-size: 12.5px; color: var(--cr-ink-secondary)">
            Author: <strong>{{ displayedAuthor }}</strong>
          </span>
        </div>

        <div
          v-if="deckAsset"
          style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12.5px; color: var(--cr-ink-secondary)"
          data-testid="pres-reader-deck-meta"
        >
          <strong style="color: var(--cr-ink)" data-testid="pres-reader-deck-name">
            {{ deckAsset.name }}
          </strong>
          <span>{{ formatBytes(deckAsset.size) }}</span>
          <StatusBadge
            status="verified"
            tone="success"
            :label="`SHA-256 verified (${deckAsset.digest.slice(7, 19)}…)`"
            :dot="false"
          />
          <template v-if="pdfAsset">
            <span aria-hidden="true">·</span>
            <span data-testid="pres-reader-pdf-name">
              PDF: <strong style="color: var(--cr-ink)">{{ pdfAsset.name }}</strong>
              ({{ formatBytes(pdfAsset.size) }})
            </span>
          </template>
        </div>
      </div>

      <div
        v-if="activePresentation.deck_asset_id || activePresentation.pdf_asset_id"
        style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px"
        data-testid="pres-reader-actions"
      >
        <button
          v-if="activePresentation.deck_asset_id"
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="downloadingTarget !== null"
          data-testid="pres-download-pptx-btn"
          @click="downloadPptx"
        >
          {{ downloadingTarget === 'pptx' ? 'Downloading PPTX…' : 'Download PPTX' }}
        </button>

        <button
          v-if="activePresentation.pdf_asset_id"
          type="button"
          class="cr-btn"
          :disabled="downloadingTarget !== null"
          data-testid="pres-download-pdf-btn"
          @click="downloadPdf"
        >
          {{ downloadingTarget === 'pdf' ? 'Downloading PDF…' : 'Download PDF' }}
        </button>
      </div>
    </div>

    <ErrorBanner
      v-if="downloadError"
      :error="downloadError"
      dismissible
      @dismiss="downloadError = null"
    />

    <!-- Searchable Slide Outline + Thumbnail + Expandable Speaker Notes -->
    <PresentationOutlinePanel
      v-if="activePresentation.deck_asset_id"
      :entry-id="props.entry.id"
      :entry-title="props.selectedVersion?.title ?? props.entry.title"
      :outline="activePresentation.outline"
      heading="Slide Outline"
      test-id-prefix="pres-outline"
    />

    <EmptyState
      v-else
      title="No presentation deck attached yet"
      description="This presentation entry does not have a PowerPoint (.pptx) deck uploaded yet."
      data-testid="pres-reader-empty"
    />
  </article>
</template>
