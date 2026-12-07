<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { ApiError, ShellIcon, StatusBadge, useAuth, useToasts } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import type { EntrySummary } from '../../model/types'

const props = defineProps<{
  entry: EntrySummary
}>()

const auth = useAuth()
const router = useRouter()
const toasts = useToasts()
const copying = ref(false)

const canUse = computed(
  () =>
    props.entry.status === 'published' &&
    (props.entry.right === 'use' || props.entry.right === 'edit') &&
    auth.hasPermission('topology.edit'),
)

const canLaunch = computed(
  () =>
    props.entry.status === 'published' &&
    (props.entry.right === 'use' || props.entry.right === 'edit') &&
    auth.hasPermission('reservation.create'),
)

function difficultyTone(diff: string): 'success' | 'info' | 'warning' | 'danger' {
  if (diff === 'beginner') return 'success'
  if (diff === 'intermediate') return 'info'
  if (diff === 'advanced') return 'warning'
  return 'danger'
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

function formatResourcesSummary(entry: EntrySummary): string {
  const r = entry.estimated_resources
  const memGb =
    r.memory_mb >= 1024
      ? `${(r.memory_mb / 1024).toFixed(r.memory_mb % 1024 === 0 ? 0 : 1)} GB`
      : `${r.memory_mb} MB`
  return `${r.vcpu} vCPU · ${memGb} RAM · ${r.storage_gb} GB`
}

async function onQuickUse() {
  if (copying.value) return
  copying.value = true
  try {
    const used = await knowledgeApi.useEntry(props.entry.id, {})
    toasts.success(`Scenario copy "${used.title}" (${used.scenario_id}) created.`)
    await router.push(`/designer/${used.scenario_id}`)
  } catch (err) {
    const msg = err instanceof ApiError ? `${err.message} (${err.code})` : String(err)
    toasts.error(msg)
  } finally {
    copying.value = false
  }
}
</script>

<template>
  <article class="kc-entry-card" :data-testid="`kc-card-${props.entry.id}`">
    <div class="kc-card-kind-row">
      <span class="kc-kind-badge" :data-testid="`kc-card-kind-${props.entry.id}`">
        <ShellIcon name="scenarios" :size="13" />
        SCENARIO
      </span>
      <div style="display: inline-flex; align-items: center; gap: 6px">
        <StatusBadge
          v-if="props.entry.status !== 'published'"
          :status="props.entry.status"
          :tone="props.entry.status === 'draft' ? 'neutral' : 'warning'"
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
          <span class="kc-chip kc-mono">v{{ props.entry.version }}</span>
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
      <span v-for="tag in props.entry.tags" :key="`tag-${tag}`" class="kc-chip">
        #{{ tag }}
      </span>
    </div>

    <div class="kc-chip-row">
      <StatusBadge
        :status="props.entry.sharing.audience"
        :tone="audienceTone(props.entry.sharing.audience)"
        :label="formatAudienceLabel(props.entry)"
        :dot="false"
      />
      <span class="kc-chip">Your right: {{ props.entry.right }}</span>
      <span v-if="props.entry.has_video" class="kc-chip">Video</span>
    </div>

    <div class="kc-card-metrics" style="justify-content: space-between; align-items: center">
      <div style="display: flex; flex-wrap: wrap; gap: 10px">
        <span v-if="props.entry.estimated_duration_minutes" class="kc-metric-item">
          {{ props.entry.estimated_duration_minutes }} min
        </span>
        <span class="kc-metric-item">{{ formatResourcesSummary(props.entry) }}</span>
      </div>

      <div style="display: inline-flex; gap: 6px">
        <button
          v-if="canUse"
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="copying"
          :data-testid="`kc-card-use-${props.entry.id}`"
          @click="onQuickUse"
        >
          {{ copying ? 'Copying…' : 'Use' }}
        </button>
        <RouterLink
          v-if="canLaunch"
          :to="{ path: `/knowledge/${props.entry.id}`, query: { action: 'launch' } }"
          class="cr-btn cr-btn-sm cr-btn-primary"
          :data-testid="`kc-card-launch-${props.entry.id}`"
        >
          Launch
        </RouterLink>
      </div>
    </div>
  </article>
</template>
