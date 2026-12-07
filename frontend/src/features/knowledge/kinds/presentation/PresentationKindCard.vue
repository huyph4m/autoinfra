<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { ShellIcon, StatusBadge } from '../../../../shell'
import type { EntrySummary } from '../../model/types'
import { type PresentationEntrySummary, formatSlideCountLabel } from './presentationModel'

const props = defineProps<{
  entry: EntrySummary
}>()

const presentationEntry = computed(() => props.entry as PresentationEntrySummary)

const slideCountLabel = computed(() =>
  formatSlideCountLabel(presentationEntry.value.slide_count),
)

function difficultyTone(diff: string): 'success' | 'info' | 'warning' | 'danger' {
  if (diff === 'beginner') return 'success'
  if (diff === 'intermediate') return 'info'
  if (diff === 'advanced') return 'warning'
  return 'danger'
}

function statusTone(status: string): 'neutral' | 'success' | 'warning' {
  if (status === 'published') return 'success'
  if (status === 'draft') return 'neutral'
  return 'warning'
}

function audienceTone(aud: string): 'neutral' | 'info' | 'success' | 'warning' {
  if (aud === 'private') return 'neutral'
  if (aud === 'users') return 'warning'
  if (aud === 'tenant') return 'info'
  return 'success'
}

function formatAudienceLabel(entry: EntrySummary): string {
  const aud = entry.sharing.audience
  if (aud === 'private') return 'Private'
  if (aud === 'users') return `Users (${entry.sharing.users.length}) · ${entry.sharing.right}`
  if (aud === 'tenant') return `Tenant · ${entry.sharing.right}`
  return `Platform · ${entry.sharing.right}`
}
</script>

<template>
  <article class="kc-entry-card" :data-testid="`kc-card-${props.entry.id}`">
    <div class="kc-card-kind-row">
      <span class="kc-kind-badge" :data-testid="`kc-card-kind-${props.entry.id}`">
        <ShellIcon name="presentation" :size="13" />
        PRESENTATION
      </span>
      <div style="display: inline-flex; align-items: center; gap: 6px">
        <StatusBadge
          v-if="props.entry.status !== 'published'"
          :status="props.entry.status"
          :tone="statusTone(props.entry.status)"
          :label="props.entry.status === 'draft' ? 'Draft' : 'Unpublished'"
        />
        <StatusBadge
          :status="String(props.entry.difficulty)"
          :tone="difficultyTone(String(props.entry.difficulty))"
          :dot="false"
        />
      </div>
    </div>

    <div class="kc-card-top">
      <div style="min-width: 0; flex: 1">
        <RouterLink
          :to="`/knowledge/${props.entry.id}`"
          class="kc-card-title-link"
          :data-testid="`kc-card-link-${props.entry.id}`"
        >
          {{ props.entry.title }}
        </RouterLink>
        <div style="margin-top: 5px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center">
          <span class="kc-chip kc-chip-category">{{ props.entry.category }}</span>
          <span class="kc-chip kc-mono">
            {{ props.entry.version > 0 ? `v${props.entry.version}` : 'Draft' }}
          </span>
          <span class="kc-chip" :data-testid="`kc-card-slides-${props.entry.id}`">
            {{ slideCountLabel }}
          </span>
        </div>
      </div>
    </div>

    <p v-if="props.entry.summary" class="kc-card-summary">{{ props.entry.summary }}</p>
    <p v-else class="kc-card-summary" style="font-style: italic">No summary provided.</p>

    <div v-if="props.entry.products.length > 0 || props.entry.tags.length > 0" class="kc-chip-row">
      <span
        v-for="prod in props.entry.products"
        :key="`prod-${prod}`"
        class="kc-chip kc-chip-product"
      >
        {{ prod }}
      </span>
      <span v-for="tag in props.entry.tags" :key="`tag-${tag}`" class="kc-chip">#{{ tag }}</span>
    </div>

    <div class="kc-chip-row">
      <StatusBadge
        :status="props.entry.sharing.audience"
        :tone="audienceTone(props.entry.sharing.audience)"
        :label="formatAudienceLabel(props.entry)"
        :dot="false"
      />
      <span class="kc-chip">Your right: {{ props.entry.right }}</span>
    </div>

    <div class="kc-card-metrics" style="justify-content: space-between; align-items: center">
      <span class="kc-metric-item">{{ slideCountLabel }} · By {{ props.entry.author }}</span>
      <RouterLink
        :to="`/knowledge/${props.entry.id}`"
        class="cr-btn cr-btn-sm cr-btn-primary"
        :data-testid="`kc-card-open-${props.entry.id}`"
      >
        Open
      </RouterLink>
    </div>
  </article>
</template>
