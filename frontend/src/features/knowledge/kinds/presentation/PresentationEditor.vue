<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { EmptyState, ShellIcon, StatusBadge } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import type {
  AssetView,
  EntryView,
  PresentationContentPayload,
  PresentationOutlineView,
  VersionView,
} from '../../model/types'
import { formatBytes } from '../../model/uploadValidation'
import type { KindDraftContentPayload } from '../registry'
import PresentationAssetUploader from './PresentationAssetUploader.vue'
import PresentationOutlinePanel from './PresentationOutlinePanel.vue'
import {
  EMPTY_PRESENTATION_OUTLINE,
  type PresentationAssetView,
  extractIncomingPresentationPayload,
  formatSlideCountLabel,
  normalizePresentationOutline,
  serializePresentationDraftPayload,
} from './presentationModel'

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
  'update:draftContent': [payload: PresentationContentPayload]
  dirty: [isDirty: boolean]
  entryUpdated: [entry: EntryView]
  refresh: []
}>()

const deckAssetId = ref<string | null>(null)
const pdfAssetId = ref<string | null>(null)
const outline = ref<PresentationOutlineView>({ ...EMPTY_PRESENTATION_OUTLINE })
let lastSyncedJson = ''

watch(
  () => props.draftContent,
  (incoming) => {
    const normalized = extractIncomingPresentationPayload(incoming, props.entry)
    const serialized = serializePresentationDraftPayload(
      normalized.deck_asset_id,
      normalized.pdf_asset_id,
      normalized.outline,
    )
    const incomingJson = JSON.stringify(serialized)
    if (incomingJson === lastSyncedJson) return
    deckAssetId.value = normalized.deck_asset_id
    pdfAssetId.value = normalized.pdf_asset_id
    outline.value = normalized.outline
    lastSyncedJson = incomingJson
    emit('dirty', false)
  },
  { immediate: true },
)

function findAsset(assetId: string | null): AssetView | null {
  if (!assetId) return null
  return props.entry.assets.find((a) => a.id === assetId) ?? null
}

const deckAsset = computed(() => findAsset(deckAssetId.value))
const pdfAsset = computed(() => findAsset(pdfAssetId.value))

const isReplacingPublishedDeck = computed(() => {
  const publishedDeckId = props.entry.presentation?.deck_asset_id ?? null
  return Boolean(
    props.entry.version > 0 &&
      publishedDeckId &&
      deckAssetId.value &&
      deckAssetId.value !== publishedDeckId,
  )
})

function commitChanges() {
  const payload = serializePresentationDraftPayload(
    deckAssetId.value,
    pdfAssetId.value,
    outline.value,
  )
  const nextJson = JSON.stringify(payload)
  emit('dirty', false)
  if (nextJson !== lastSyncedJson) {
    lastSyncedJson = nextJson
    emit('update:draftContent', payload)
  }
}

async function syncAssetsPool(primaryAsset: AssetView) {
  try {
    const res = await knowledgeApi.listAssets(props.entry.id)
    const byId = new Map<string, AssetView>()
    for (const a of props.entry.assets) byId.set(a.id, a)
    for (const a of res.items) byId.set(a.id, a)
    byId.set(primaryAsset.id, primaryAsset)
    emit('entryUpdated', {
      ...props.entry,
      assets: Array.from(byId.values()),
    })
  } catch {
    const nextAssets = [...props.entry.assets.filter((a) => a.id !== primaryAsset.id), primaryAsset]
    emit('entryUpdated', {
      ...props.entry,
      assets: nextAssets,
    })
  }
}

async function onDeckUploaded(asset: PresentationAssetView) {
  await syncAssetsPool(asset)
  deckAssetId.value = asset.id
  outline.value = normalizePresentationOutline(asset.outline)
  commitChanges()
}

async function onPdfUploaded(asset: PresentationAssetView) {
  await syncAssetsPool(asset)
  pdfAssetId.value = asset.id
  commitChanges()
}

function removePdfRendition() {
  pdfAssetId.value = null
  commitChanges()
}
</script>

<template>
  <div style="display: flex; flex-direction: column; gap: 18px" data-testid="presentation-editor">
    <!-- 1. Presentation Deck (.pptx) Uploader -->
    <section
      class="cr-card"
      aria-labelledby="pres-deck-heading"
      data-testid="pres-deck-section"
    >
      <div
        style="display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="pres-deck-heading" style="margin: 0; font-size: 16.5px; font-weight: 700">
            Presentation Deck (.pptx) *
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-secondary)">
            Upload one ECMA-376 PowerPoint (<code>.pptx</code>) deck. Macros, OLE objects, ActiveX, and encrypted containers are refused before anything is stored.
          </p>
        </div>
      </div>

      <div
        v-if="deckAssetId"
        style="display: flex; flex-direction: column; gap: 8px; padding: 12px 14px; margin-bottom: 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface-subtle)"
        data-testid="pres-deck-attached"
      >
        <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px">
          <strong data-testid="pres-deck-name">
            {{ deckAsset?.name ?? deckAssetId }}
          </strong>
          <span class="kc-chip" data-testid="pres-deck-slides-chip">
            {{ formatSlideCountLabel(outline.slide_count) }}
          </span>
          <span v-if="deckAsset" class="kc-chip kc-mono" data-testid="pres-deck-type">
            {{ deckAsset.media_type }}
          </span>
          <span v-if="deckAsset" data-testid="pres-deck-size">
            {{ formatBytes(deckAsset.size) }}
          </span>
          <StatusBadge
            v-if="deckAsset"
            status="verified"
            tone="success"
            :label="`SHA-256 ${deckAsset.digest.slice(7, 19)}…`"
            :dot="false"
          />
        </div>
        <span
          v-if="isReplacingPublishedDeck"
          style="font-size: 12px; color: var(--cr-ink-secondary)"
          data-testid="pres-deck-version-notice"
        >
          Staged replacement deck for v{{ props.entry.version + 1 }}. Publishing creates a new immutable version while v{{ props.entry.version }} stays listed and downloadable in Versions.
        </span>
      </div>

      <PresentationAssetUploader
        :entry-id="props.entry.id"
        role="deck"
        :button-label="deckAssetId ? 'Replace PPTX deck' : 'Choose PPTX deck or drop here'"
        test-id-prefix="pres-deck"
        @uploaded="onDeckUploaded"
      />
    </section>

    <!-- 2. Read-only Extracted Outline Preview -->
    <section
      class="cr-card"
      aria-label="Extracted slide outline"
      data-testid="pres-editor-outline-section"
    >
      <PresentationOutlinePanel
        v-if="deckAssetId"
        :entry-id="props.entry.id"
        :entry-title="props.entry.title"
        :outline="outline"
        heading="Extracted Slide Outline (Read-Only)"
        test-id-prefix="pres-outline"
      />
      <EmptyState
        v-else
        title="No deck uploaded yet"
        description="Upload a valid .pptx presentation above to inspect its slide count, slide titles, speaker notes, and embedded thumbnail."
        data-testid="pres-editor-outline-empty"
      />
    </section>

    <!-- 3. Optional PDF Rendition Uploader -->
    <section
      class="cr-card"
      aria-labelledby="pres-pdf-heading"
      data-testid="pres-pdf-section"
    >
      <div
        style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 12px"
      >
        <div>
          <h2 id="pres-pdf-heading" style="margin: 0; font-size: 15.5px; font-weight: 700">
            PDF Rendition (Optional)
          </h2>
          <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-secondary)">
            Supply an optional static PDF copy for readers to download alongside the PowerPoint deck. Never rendered inline.
          </p>
        </div>

        <button
          v-if="pdfAssetId"
          type="button"
          class="cr-btn cr-btn-sm cr-btn-danger"
          data-testid="pres-pdf-remove-btn"
          @click="removePdfRendition"
        >
          <ShellIcon name="trash" :size="14" />
          Remove PDF rendition
        </button>
      </div>

      <div
        v-if="pdfAssetId"
        style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 12px 14px; margin-bottom: 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface-subtle); font-size: 13px"
        data-testid="pres-pdf-attached"
      >
        <strong data-testid="pres-pdf-name">
          {{ pdfAsset?.name ?? pdfAssetId }}
        </strong>
        <span v-if="pdfAsset" class="kc-chip kc-mono" data-testid="pres-pdf-type">
          {{ pdfAsset.media_type }}
        </span>
        <span v-if="pdfAsset" data-testid="pres-pdf-size">
          {{ formatBytes(pdfAsset.size) }}
        </span>
        <StatusBadge
          v-if="pdfAsset"
          status="verified"
          tone="success"
          :label="`SHA-256 ${pdfAsset.digest.slice(7, 19)}…`"
          :dot="false"
        />
      </div>

      <PresentationAssetUploader
        :entry-id="props.entry.id"
        role="pdf"
        :button-label="
          pdfAssetId
            ? 'Replace PDF rendition'
            : 'Choose PDF rendition (optional) or drop here'
        "
        test-id-prefix="pres-pdf"
        @uploaded="onPdfUploaded"
      />
    </section>
  </div>
</template>
