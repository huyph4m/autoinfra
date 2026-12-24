<script setup lang="ts">
import { computed, ref } from 'vue'
import { counts } from '../model/diagnostics'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

/**
 * Outline (UX-AUDIT §8.8, Figma layers): nodes grouped by plane, then links, with a filter and a
 * problems summary. Selection stays in sync with the canvas; double-click (or Enter) opens the
 * docked details panel exactly like a node card does (A2).
 */
const d = useDesigner()
const query = ref('')
const searching = ref(false)

const PLANE_LABELS: Record<string, string> = {
  lab_data: 'Lab data',
  management: 'Management',
  control: 'Control',
  evidence: 'Evidence',
  access: 'Access',
  external_poc: 'External POC',
}

function planeLabel(plane: string): string {
  return PLANE_LABELS[plane] ?? plane.replace(/_/g, ' ')
}

function matches(text: string): boolean {
  const q = query.value.trim().toLowerCase()
  return !q || text.toLowerCase().includes(q)
}

const groups = computed(() => {
  const byPlane = new Map<string, { id: string; label: string; role: string; type: string }[]>()
  for (const n of d.topoNodes) {
    const label = n.label || n.id
    if (!matches(`${label} ${n.role} ${n.type}`)) continue
    const list = byPlane.get(n.plane) ?? []
    list.push({ id: n.id, label, role: n.role.replace(/_/g, ' '), type: n.type })
    byPlane.set(n.plane, list)
  }
  return Array.from(byPlane.entries())
    .sort(([a], [b]) => planeLabel(a).localeCompare(planeLabel(b)))
    .map(([plane, items]) => ({ plane, label: planeLabel(plane), items: items.sort((a, b) => a.label.localeCompare(b.label)) }))
})

const links = computed(() =>
  d.topoLinks
    .filter((l) => matches(`${l.id} ${l.type}`))
    .map((l) => ({ id: l.id, type: l.type.replace(/_/g, ' '), dashed: l.type !== 'l2_segment' && l.type !== 'routed' && l.type !== 'inline_forwarding' })),
)

const collapsed = ref<string[]>([])
function toggleGroup(key: string) {
  collapsed.value = collapsed.value.includes(key) ? collapsed.value.filter((k) => k !== key) : [...collapsed.value, key]
}

const selected = computed(() => new Set(d.selectedIds))
const selectedLinks = computed(() => new Set(d.selectedEdgeIds))

function focusNode(id: string) {
  d.selectNode(id)
  const node = d.nodes.find((n) => n.id === id)
  if (node) d.viewport?.focus(node.position.x + 115, node.position.y + 55)
}

function nodeDiagnostics(id: string): number {
  return d.diagnostics.filter((x) => x.nodes.includes(id)).length
}

const c = computed(() => counts(d.diagnostics))
const firstProblem = computed(() => d.diagnostics[0] ?? null)
</script>

<template>
  <aside class="dsg-outline" aria-label="Outline" data-testid="designer-outline">
    <header class="dsg-outline-head">
      <h2>Outline</h2>
      <button
        type="button"
        class="icon-btn"
        :aria-pressed="searching"
        aria-label="Filter the outline"
        title="Filter"
        @click="searching = !searching"
      >
        <Icon name="search" :size="16" />
      </button>
      <button type="button" class="icon-btn" aria-label="Add node" title="Add node (N or Tab)" @click="d.openCreator()">
        <Icon name="plus" :size="16" />
      </button>
    </header>
    <div v-if="searching" class="dsg-outline-filter">
      <label class="cr-sr-only" for="dsg-outline-filter">Filter nodes and links</label>
      <input id="dsg-outline-filter" v-model="query" type="search" placeholder="Filter nodes and links" data-testid="outline-filter" />
    </div>

    <div class="dsg-outline-scroll">
      <p v-if="d.topoNodes.length === 0" class="dsg-outline-empty">No nodes yet. Press N or Tab on the canvas to add one.</p>

      <section v-for="g in groups" :key="g.plane" class="dsg-outline-group">
        <button
          type="button"
          class="dsg-outline-group-head"
          :aria-expanded="!collapsed.includes(g.plane)"
          @click="toggleGroup(g.plane)"
        >
          <Icon :name="collapsed.includes(g.plane) ? 'chevron-right' : 'chevron-down'" :size="14" />
          <span class="dsg-outline-group-label">{{ g.label }}</span>
          <span class="dsg-outline-count">{{ g.items.length }} {{ g.items.length === 1 ? 'node' : 'nodes' }}</span>
        </button>
        <ul v-if="!collapsed.includes(g.plane)" class="dsg-outline-list">
          <li v-for="item in g.items" :key="item.id">
            <button
              type="button"
              class="dsg-outline-item"
              :class="{ 'is-selected': selected.has(item.id) }"
              :aria-pressed="selected.has(item.id)"
              :data-testid="`outline-node-${item.id}`"
              @click="focusNode(item.id)"
              @dblclick="d.openDetails(item.id)"
              @keydown.enter.prevent="d.openDetails(item.id)"
            >
              <Icon :name="item.type" :size="16" />
              <span class="dsg-outline-name">{{ item.label }}</span>
              <span class="dsg-outline-meta">{{ item.role }}</span>
              <Icon v-if="nodeDiagnostics(item.id) > 0" class="dsg-outline-flag" name="info" :size="14" />
            </button>
          </li>
        </ul>
      </section>

      <section v-if="links.length" class="dsg-outline-group">
        <button
          type="button"
          class="dsg-outline-group-head"
          :aria-expanded="!collapsed.includes('links')"
          @click="toggleGroup('links')"
        >
          <Icon :name="collapsed.includes('links') ? 'chevron-right' : 'chevron-down'" :size="14" />
          <span class="dsg-outline-group-label">Links</span>
          <span class="dsg-outline-count">{{ links.length }}</span>
        </button>
        <ul v-if="!collapsed.includes('links')" class="dsg-outline-list">
          <li v-for="l in links" :key="l.id">
            <button
              type="button"
              class="dsg-outline-item"
              :class="{ 'is-selected': selectedLinks.has(l.id) }"
              :aria-pressed="selectedLinks.has(l.id)"
              :data-testid="`outline-link-${l.id}`"
              @click="d.openLink(l.id)"
            >
              <span class="dsg-outline-line" :class="{ 'is-dashed': l.dashed }" aria-hidden="true" />
              <span class="dsg-outline-name cr-mono">{{ l.id }}</span>
              <span class="dsg-outline-meta">{{ l.type }}</span>
            </button>
          </li>
        </ul>
      </section>
    </div>

    <footer class="dsg-outline-problems">
      <button type="button" class="dsg-outline-problems-head" @click="d.problemsOpen = !d.problemsOpen">
        <span>Problems</span>
        <span class="dsg-outline-count">{{ c.error }} {{ c.error === 1 ? 'error' : 'errors' }} · {{ c.warning }} {{ c.warning === 1 ? 'warning' : 'warnings' }}</span>
      </button>
      <p v-if="firstProblem" class="dsg-outline-problem" :class="`sev-${firstProblem.severity}`">
        <Icon :name="firstProblem.severity === 'error' ? 'x-circle' : firstProblem.severity === 'warning' ? 'alert-triangle' : 'info'" :size="14" />
        <span>{{ firstProblem.message }}</span>
      </p>
    </footer>
  </aside>
</template>
