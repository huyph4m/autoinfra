<script setup lang="ts">
import { computed, ref } from 'vue'
import { type TabItem, Tabs } from '../../../../shell'
import type { EntryView, VersionView } from '../../model/types'
import DemoScriptWorkspace from './DemoScriptWorkspace.vue'
import ScenarioAttachmentsPanel from './ScenarioAttachmentsPanel.vue'
import ScenarioVideoPanel from './ScenarioVideoPanel.vue'
import TopologyPreviewCard from './TopologyPreviewCard.vue'

const props = defineProps<{
  entry: EntryView
  selectedVersion: VersionView | null
  versions: readonly VersionView[]
  canEdit: boolean
  canManage?: boolean
  canUse?: boolean
  canLaunch?: boolean
  draftContent?: unknown
}>()

const emit = defineEmits<{
  'entry-updated': [entry: EntryView]
  refresh: []
  dirty: [isDirty: boolean]
}>()

const activeTab = ref<string>('overview')

const displayedDigest = computed(
  () => props.selectedVersion?.revision_digest ?? props.entry.revision_digest ?? '',
)

const attachmentCount = computed(
  () => props.entry.assets.filter((a) => a.kind === 'attachment').length,
)

const hasVideo = computed(() => Boolean(props.entry.video))

const scenarioTabs = computed<TabItem[]>(() => [
  { id: 'overview', label: 'Overview' },
  {
    id: 'script',
    label: 'Demo script',
    count: props.entry.script_version ?? undefined,
  },
  {
    id: 'video',
    label: 'Video',
    count: hasVideo.value ? 1 : 0,
  },
  {
    id: 'attachments',
    label: 'Attachments',
    count: attachmentCount.value,
  },
  {
    id: 'versions',
    label: 'Versions',
    count: props.versions.length,
  },
])

function formatDate(iso: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toISOString().replace('T', ' ').slice(0, 19) + ' UTC'
}
</script>

<template>
  <div class="kc-scenario-workspace" data-testid="scenario-kind-workspace">
    <Tabs v-model="activeTab" :tabs="scenarioTabs" label="Scenario entry sections">
      <template #overview>
        <div style="display: flex; flex-direction: column; gap: 18px">
          <TopologyPreviewCard :entry="props.entry" :displayed-digest="displayedDigest" />
        </div>
      </template>

      <template #script>
        <DemoScriptWorkspace
          :entry-id="props.entry.id"
          :initial-script-version="props.entry.script_version"
          :can-edit="props.canEdit"
          @script-saved="(ver) => emit('entry-updated', { ...props.entry, script_version: ver })"
          @dirty="(d) => emit('dirty', d)"
        />
      </template>

      <template #video>
        <ScenarioVideoPanel
          :entry="props.entry"
          :can-edit="props.canEdit"
          @refresh="emit('refresh')"
          @entry-updated="(updated) => emit('entry-updated', updated)"
        />
      </template>

      <template #attachments>
        <ScenarioAttachmentsPanel
          :entry="props.entry"
          :can-edit="props.canEdit"
          @refresh="emit('refresh')"
          @entry-updated="(updated) => emit('entry-updated', updated)"
        />
      </template>

      <template #versions>
        <section class="cr-card" aria-labelledby="kc-ver-history-heading" data-testid="entry-versions-card">
          <h2 id="kc-ver-history-heading" style="margin: 0 0 12px; font-size: 16px; font-weight: 700">
            Published Version Lineage ({{ props.versions.length }})
          </h2>
          <div
            class="cr-table-scroll"
            tabindex="0"
            role="region"
            aria-label="Published versions table"
          >
            <table class="cr-table">
              <caption>Published versions of this Knowledge Center scenario entry</caption>
              <thead>
                <tr>
                  <th scope="col">Version</th>
                  <th scope="col">Title</th>
                  <th scope="col">Author</th>
                  <th scope="col">Change Note</th>
                  <th scope="col">Pinned Digest</th>
                  <th scope="col">Published At</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="ver in props.versions"
                  :key="ver.number"
                  :data-testid="`entry-version-row-${ver.number}`"
                >
                  <td class="kc-mono">
                    <strong>v{{ ver.number }}</strong>
                  </td>
                  <td>{{ ver.title }}</td>
                  <td>{{ ver.author }}</td>
                  <td>{{ ver.change_note || '—' }}</td>
                  <td class="kc-mono">{{ ver.revision_digest.slice(0, 22) }}…</td>
                  <td>{{ formatDate(ver.published_at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </Tabs>
  </div>
</template>
