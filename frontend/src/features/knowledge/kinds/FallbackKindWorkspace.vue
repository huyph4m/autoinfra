<script setup lang="ts">
import { computed } from 'vue'
import { EmptyState, StatusBadge } from '../../../shell'
import SafeHtmlProse from '../components/SafeHtmlProse'
import { formatBytes } from '../model/uploadValidation'
import type { EntryView, VersionView } from '../model/types'
import { getKnowledgeKindModule } from './registry'

const props = defineProps<{
  entry: EntryView
  selectedVersion?: VersionView | null
  versions?: readonly VersionView[]
  draftContent?: unknown
  canEdit?: boolean
}>()

const kindMod = computed(() => getKnowledgeKindModule(props.entry.kind))
const activeBlog = computed(() => props.selectedVersion?.blog ?? props.entry.blog ?? null)
const activeVideoDemo = computed(
  () => props.selectedVersion?.video_demo ?? props.entry.video_demo ?? null,
)
const activePresentation = computed(
  () => props.selectedVersion?.presentation ?? props.entry.presentation ?? null,
)
</script>

<template>
  <section
    class="cr-card"
    style="display: flex; flex-direction: column; gap: 16px"
    :data-testid="`fallback-kind-workspace-${props.entry.kind}`"
  >
    <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap">
      <h2 style="margin: 0; font-size: 16.5px; font-weight: 700">
        {{ kindMod.label }} Content
      </h2>
      <StatusBadge
        :status="props.entry.status"
        :tone="props.entry.status === 'published' ? 'success' : props.entry.status === 'draft' ? 'neutral' : 'warning'"
      />
    </div>

    <div v-if="activeBlog && activeBlog.blocks.length > 0" style="display: flex; flex-direction: column; gap: 14px">
      <div
        v-for="block in activeBlog.blocks"
        :key="block.id"
        class="cr-card"
        style="background: var(--cr-surface-subtle)"
      >
        <SafeHtmlProse v-if="block.kind === 'text' && block.html" :html="block.html" />
        <div v-else style="font-size: 13px; color: var(--cr-ink-secondary)">
          <strong>{{ block.kind.toUpperCase() }} block:</strong>
          {{ block.title || block.caption || block.alt || block.asset_id || block.video?.url || 'Attached media' }}
        </div>
      </div>
    </div>

    <div v-else-if="activeVideoDemo && (activeVideoDemo.description_html || activeVideoDemo.chapters.length > 0)" style="display: flex; flex-direction: column; gap: 12px">
      <SafeHtmlProse v-if="activeVideoDemo.description_html" :html="activeVideoDemo.description_html" />
      <ul v-if="activeVideoDemo.chapters.length > 0" style="margin: 0; padding-left: 18px; font-size: 13.5px">
        <li v-for="ch in activeVideoDemo.chapters" :key="`${ch.timestamp_seconds}-${ch.title}`">
          <code class="kc-mono">{{ ch.timestamp_seconds }}s</code> — {{ ch.title }}
        </li>
      </ul>
    </div>

    <div v-else-if="activePresentation && activePresentation.outline.slides.length > 0" style="display: flex; flex-direction: column; gap: 10px">
      <div style="font-size: 13.5px; font-weight: 600">
        Outline ({{ activePresentation.outline.slide_count }} slides)
      </div>
      <ol style="margin: 0; padding-left: 20px; font-size: 13.5px; display: flex; flex-direction: column; gap: 6px">
        <li v-for="slide in activePresentation.outline.slides" :key="slide.number">
          <strong>{{ slide.title || `Slide ${slide.number}` }}</strong>
          <p v-if="slide.notes" style="margin: 2px 0 0; color: var(--cr-ink-secondary); font-size: 12.5px">
            {{ slide.notes }}
          </p>
        </li>
      </ol>
    </div>

    <EmptyState
      v-else
      :title="`No ${kindMod.label.toLowerCase()} body content yet`"
      :description="
        props.canEdit
          ? `Update metadata, sharing, draft status, and publication from the workspace panel.`
          : `This ${kindMod.label.toLowerCase()} entry currently contains summary metadata only.`
      "
    />

    <div v-if="props.entry.assets.length > 0" style="border-top: 1px solid var(--cr-border); padding-top: 12px">
      <div class="kc-meta-label" style="margin-bottom: 8px">Attached Assets ({{ props.entry.assets.length }})</div>
      <div class="kc-chip-row">
        <span v-for="asset in props.entry.assets" :key="asset.id" class="kc-chip">
          {{ asset.name }} ({{ formatBytes(asset.size) }})
        </span>
      </div>
    </div>
  </section>
</template>
