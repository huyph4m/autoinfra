<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ShellIcon, useAuth } from '../../../../shell'
import { knowledgeApi } from '../../api/knowledgeApi'
import type { EntryView, ScenarioRevisionOption } from '../../model/types'

const props = defineProps<{
  entry: EntryView
  displayedDigest: string
}>()

const auth = useAuth()
const revisionDetail = ref<ScenarioRevisionOption | null>(null)

const topoSummary = computed(
  () => props.entry.topology ?? { node_count: 0, link_count: 0, node_types: [] },
)

watch(
  () => [props.entry.source_revision_id, props.displayedDigest] as const,
  async ([sourceRevId]) => {
    revisionDetail.value = null
    if (!sourceRevId || !auth.hasPermission('topology.view')) return
    try {
      const detail = await knowledgeApi.getRevisionDetail(sourceRevId)
      if (detail.content_hash === props.displayedDigest) {
        revisionDetail.value = detail
      }
    } catch {
      revisionDetail.value = null
    }
  },
  { immediate: true },
)
</script>

<template>
  <section class="cr-card" aria-labelledby="kc-topo-heading" data-testid="topology-preview-card">
    <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 14px">
      <div>
        <h2 id="kc-topo-heading" style="margin: 0; font-size: 16px; font-weight: 700">
          Pinned Topology Snapshot Preview
        </h2>
        <p style="margin: 3px 0 0; font-size: 12.5px; color: var(--cr-ink-muted)">
          Read-only architecture view of the immutable revision pinned by digest
          <code class="kc-mono">{{ props.displayedDigest || '—' }}</code>
        </p>
      </div>
      <div class="kc-chip-row">
        <span class="kc-chip" data-testid="topo-node-count">
          {{ topoSummary.node_count }} Nodes
        </span>
        <span class="kc-chip" data-testid="topo-link-count">
          {{ topoSummary.link_count }} Links
        </span>
      </div>
    </div>

    <div v-if="revisionDetail?.topology?.nodes?.length" style="display: flex; flex-direction: column; gap: 14px">
      <div>
        <div class="kc-meta-label" style="margin-bottom: 8px">Topology Nodes</div>
        <div class="kc-topology-grid" data-testid="topo-detailed-nodes">
          <div
            v-for="node in revisionDetail.topology.nodes"
            :key="node.id"
            class="kc-topo-node"
          >
            <div style="display: flex; align-items: center; gap: 6px; font-weight: 700; font-size: 13.5px">
              <ShellIcon name="designer" :size="15" />
              <span>{{ node.name || node.label || node.id }}</span>
            </div>
            <span class="kc-mono" style="color: var(--cr-ink-secondary)">{{ node.type }}</span>
            <div class="kc-chip-row" style="margin-top: 2px">
              <span v-if="node.role" class="kc-chip">{{ node.role }}</span>
              <span v-if="node.zone" class="kc-chip kc-chip-product">{{ node.zone }}</span>
            </div>
          </div>
        </div>
      </div>

      <div v-if="revisionDetail.topology.links?.length">
        <div class="kc-meta-label" style="margin-bottom: 8px">Network Links</div>
        <div style="display: flex; flex-direction: column; gap: 6px" data-testid="topo-detailed-links">
          <div
            v-for="link in revisionDetail.topology.links"
            :key="link.id"
            class="kc-topo-link-row"
          >
            <span class="kc-chip kc-mono">{{ link.type }}</span>
            <span>
              {{
                (link.endpoints ?? [])
                  .map((ep) => (ep.port ? `${ep.node}:${ep.port}` : ep.node))
                  .join(' ↔ ')
              }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <div v-else data-testid="topo-summary-diagram">
      <div class="kc-meta-label" style="margin-bottom: 8px">Included Component Families</div>
      <div v-if="topoSummary.node_types.length > 0" class="kc-topology-grid">
        <div
          v-for="ntype in topoSummary.node_types"
          :key="ntype"
          class="kc-topo-node"
        >
          <div style="display: flex; align-items: center; gap: 6px; font-weight: 700">
            <ShellIcon name="definitions" :size="15" />
            <span>{{ ntype }}</span>
          </div>
          <span style="font-size: 12px; color: var(--cr-ink-muted)">Pinned definition family</span>
        </div>
      </div>
      <p v-else style="margin: 0; font-size: 13px; color: var(--cr-ink-muted)">
        Blank snapshot (0 nodes, 0 links).
      </p>
    </div>
  </section>
</template>
