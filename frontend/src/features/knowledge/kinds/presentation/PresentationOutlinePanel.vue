<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { EmptyState, FormField, ShellIcon } from '../../../../shell'
import type { PresentationOutlineView, PresentationSlideView } from '../../model/types'
import { filterPresentationSlides, formatSlideCountLabel } from './presentationModel'
import { usePresentationThumbnailBlob } from './usePresentationThumbnailBlob'

const props = withDefaults(
  defineProps<{
    entryId: string
    entryTitle: string
    outline: PresentationOutlineView
    heading?: string
    testIdPrefix?: string
  }>(),
  {
    heading: 'Slide Outline',
    testIdPrefix: 'pres-outline',
  },
)

const uid = useId()
const searchQuery = ref('')
const manualExpanded = ref<Record<number, boolean>>({})

const entryIdRef = computed(() => props.entryId)
const thumbnailAssetIdRef = computed(() => props.outline.thumbnail_asset_id ?? null)

const { thumbnailUrl, loadingThumbnail } = usePresentationThumbnailBlob(
  entryIdRef,
  thumbnailAssetIdRef,
)

watch(
  () => [props.entryId, props.outline.slide_count, props.outline.thumbnail_asset_id] as const,
  () => {
    manualExpanded.value = {}
  },
)

const filteredSlides = computed<PresentationSlideView[]>(() =>
  filterPresentationSlides(props.outline.slides, searchQuery.value),
)

const hasAnyNotes = computed(() =>
  props.outline.slides.some((s) => Boolean(s.notes && s.notes.trim().length > 0)),
)

const activeQueryTrimmed = computed(() => searchQuery.value.trim().toLowerCase())

function notesMatchQuery(slide: PresentationSlideView): boolean {
  const q = activeQueryTrimmed.value
  if (!q || !slide.notes) return false
  const tokens = q.split(/\s+/).filter(Boolean)
  const lowerNotes = slide.notes.toLowerCase()
  return tokens.some((tok) => lowerNotes.includes(tok))
}

function isSlideExpanded(slide: PresentationSlideView): boolean {
  const explicit = manualExpanded.value[slide.number]
  if (explicit !== undefined) return explicit
  return notesMatchQuery(slide)
}

function toggleSlideNotes(slide: PresentationSlideView) {
  const current = isSlideExpanded(slide)
  manualExpanded.value = {
    ...manualExpanded.value,
    [slide.number]: !current,
  }
}

function expandAllNotes() {
  const next: Record<number, boolean> = {}
  for (const s of props.outline.slides) {
    if (s.notes && s.notes.trim().length > 0) {
      next[s.number] = true
    }
  }
  manualExpanded.value = next
}

function collapseAllNotes() {
  const next: Record<number, boolean> = {}
  for (const s of props.outline.slides) {
    if (s.notes && s.notes.trim().length > 0) {
      next[s.number] = false
    }
  }
  manualExpanded.value = next
}

function notesPanelId(slideNumber: number): string {
  return `${uid}-slide-notes-${slideNumber}`
}
</script>

<template>
  <div
    style="display: flex; flex-direction: column; gap: 16px"
    :data-testid="`${props.testIdPrefix}-panel`"
  >
    <!-- Header row: Heading + Slide Count + Embedded Thumbnail -->
    <div
      style="display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 16px"
    >
      <div style="display: flex; flex-direction: column; gap: 6px; min-width: 0; flex: 1">
        <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
          <h2 :id="`${uid}-heading`" style="margin: 0; font-size: 16.5px; font-weight: 700">
            {{ props.heading }}
          </h2>
          <span
            class="kc-chip"
            :data-testid="`${props.testIdPrefix}-slide-count`"
          >
            {{ formatSlideCountLabel(props.outline.slide_count) }}
          </span>
        </div>
        <p style="margin: 0; font-size: 12.5px; color: var(--cr-ink-secondary)">
          Extracted read-only outline from the uploaded PowerPoint deck. Expand any slide to read its speaker notes.
        </p>
      </div>

      <!-- Embedded Thumbnail (when present in the .pptx package) -->
      <figure
        v-if="props.outline.thumbnail_asset_id && thumbnailUrl"
        style="margin: 0; display: flex; flex-direction: column; align-items: flex-end; gap: 4px"
        :data-testid="`${props.testIdPrefix}-thumbnail-figure`"
      >
        <img
          :src="thumbnailUrl"
          :alt="`Embedded deck thumbnail for ${props.entryTitle}`"
          style="width: 148px; height: 96px; object-fit: contain; background: var(--cr-surface-subtle); border: 1px solid var(--cr-border); border-radius: 8px; padding: 4px"
          :data-testid="`${props.testIdPrefix}-thumbnail`"
        />
        <figcaption style="font-size: 11px; color: var(--cr-ink-secondary)">
          Deck thumbnail
        </figcaption>
      </figure>
      <div
        v-else-if="props.outline.thumbnail_asset_id && loadingThumbnail"
        style="font-size: 12px; color: var(--cr-ink-secondary)"
        :data-testid="`${props.testIdPrefix}-thumbnail-loading`"
      >
        Loading deck thumbnail…
      </div>
    </div>

    <!-- Search within outline & Expand/Collapse all controls -->
    <div
      v-if="props.outline.slides.length > 0"
      style="display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px"
    >
      <div style="flex: 1; min-width: 240px">
        <FormField
          v-slot="{ id, describedby }"
          label="Search within outline"
          help="Filter slides by slide number, title, or speaker notes."
        >
          <div style="display: flex; align-items: center; gap: 8px">
            <input
              :id="id"
              v-model="searchQuery"
              type="search"
              class="cr-input"
              placeholder="Search slide titles or speaker notes…"
              :aria-describedby="describedby"
              :data-testid="`${props.testIdPrefix}-search-input`"
            />
            <button
              v-if="searchQuery.trim().length > 0"
              type="button"
              class="cr-btn cr-btn-sm"
              :data-testid="`${props.testIdPrefix}-search-clear`"
              @click="searchQuery = ''"
            >
              Clear
            </button>
          </div>
        </FormField>
      </div>

      <div
        v-if="hasAnyNotes"
        role="group"
        aria-label="Speaker notes visibility"
        style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding-bottom: 14px"
      >
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :data-testid="`${props.testIdPrefix}-expand-all-btn`"
          @click="expandAllNotes"
        >
          Expand all notes
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          :data-testid="`${props.testIdPrefix}-collapse-all-btn`"
          @click="collapseAllNotes"
        >
          Collapse all notes
        </button>
      </div>
    </div>

    <div
      v-if="activeQueryTrimmed.length > 0 && props.outline.slides.length > 0"
      role="status"
      style="font-size: 12.5px; color: var(--cr-ink-secondary)"
      :data-testid="`${props.testIdPrefix}-search-status`"
    >
      Showing {{ filteredSlides.length }} of {{ props.outline.slides.length }}
      {{ props.outline.slides.length === 1 ? 'slide' : 'slides' }} matching
      “{{ searchQuery.trim() }}”.
    </div>

    <!-- Ordered Slides List -->
    <ol
      v-if="filteredSlides.length > 0"
      style="list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 10px"
      :aria-labelledby="`${uid}-heading`"
      :data-testid="`${props.testIdPrefix}-slides`"
    >
      <li
        v-for="slide in filteredSlides"
        :key="slide.number"
        style="border: 1px solid var(--cr-border); border-radius: 10px; background: var(--cr-surface-subtle); padding: 12px 14px; display: flex; flex-direction: column; gap: 8px"
        :data-testid="`pres-slide-${slide.number}`"
      >
        <div
          style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px"
        >
          <div style="display: flex; align-items: center; gap: 10px; min-width: 0; flex: 1">
            <span
              class="kc-chip kc-mono"
              :data-testid="`pres-slide-number-${slide.number}`"
            >
              Slide {{ slide.number }}
            </span>
            <h3
              style="margin: 0; font-size: 14.5px; font-weight: 700; color: var(--cr-ink); line-height: 1.35"
              :data-testid="`pres-slide-title-${slide.number}`"
            >
              {{ slide.title || `Untitled slide ${slide.number}` }}
            </h3>
          </div>

          <button
            v-if="slide.notes && slide.notes.trim().length > 0"
            type="button"
            class="cr-btn cr-btn-sm"
            :aria-expanded="isSlideExpanded(slide)"
            :aria-controls="notesPanelId(slide.number)"
            :data-testid="`pres-slide-notes-toggle-${slide.number}`"
            @click="toggleSlideNotes(slide)"
          >
            <ShellIcon
              :name="isSlideExpanded(slide) ? 'chevron-down' : 'chevron-right'"
              :size="14"
            />
            {{ isSlideExpanded(slide) ? 'Hide speaker notes' : 'Show speaker notes' }}
          </button>
          <span
            v-else
            style="font-size: 12px; color: var(--cr-ink-secondary)"
            :data-testid="`pres-slide-no-notes-${slide.number}`"
          >
            No speaker notes
          </span>
        </div>

        <div
          v-if="slide.notes && slide.notes.trim().length > 0 && isSlideExpanded(slide)"
          :id="notesPanelId(slide.number)"
          style="padding: 10px 12px; border-radius: 8px; border: 1px solid var(--cr-border); background: var(--cr-surface); font-size: 13.5px; line-height: 1.55; color: var(--cr-ink); white-space: pre-wrap; word-break: break-word"
          :data-testid="`pres-slide-notes-${slide.number}`"
        >
          {{ slide.notes }}
        </div>
      </li>
    </ol>

    <EmptyState
      v-else-if="props.outline.slides.length > 0 && activeQueryTrimmed.length > 0"
      title="No slides match your outline search"
      :description="`No slide title or speaker note matched “${searchQuery.trim()}”.`"
      :data-testid="`${props.testIdPrefix}-search-empty`"
    />

    <EmptyState
      v-else
      title="No slides in outline"
      description="This deck has zero extracted slides."
      :data-testid="`${props.testIdPrefix}-empty`"
    />
  </div>
</template>
