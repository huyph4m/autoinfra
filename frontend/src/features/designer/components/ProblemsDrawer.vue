<script setup lang="ts">
import { computed } from 'vue'
import type { Diagnostic } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const sorted = computed(() => d.diagnostics)

function focus(x: Diagnostic) {
  const nodeId = x.nodes[0] ?? x.ports[0]?.split(':', 1)[0]
  const linkId = x.links[0]
  d.nodes = d.nodes.map((n) => ({ ...n, selected: n.id === nodeId }))
  d.edges = d.edges.map((e) => ({ ...e, selected: !nodeId && e.id === linkId }))
  if (nodeId) {
    const n = d.nodes.find((q) => q.id === nodeId)
    if (n) d.viewport?.focus(n.position.x + 110, n.position.y + 50)
  } else if (linkId) {
    const e = d.edges.find((q) => q.id === linkId)
    const a = e && d.nodes.find((q) => q.id === e.source)
    const b = e && d.nodes.find((q) => q.id === e.target)
    if (a && b) d.viewport?.focus((a.position.x + b.position.x) / 2 + 110, (a.position.y + b.position.y) / 2 + 50)
    d.openLink(linkId)
  }
}
const where = (x: Diagnostic) => [...x.nodes, ...x.links.map((l) => `link ${l}`)].join(', ')
</script>

<template>
  <section class="problems" data-testid="problems-drawer" aria-label="Problems">
    <header>
      <strong>Problems</strong>
      <span class="count">{{ d.diagnostics.length }}</span>
      <span v-if="d.diagnosticsStale" class="stale-tag">edited since validation</span>
      <span class="spacer" />
      <button class="icon-btn" title="Close problems" aria-label="Close problems" @click="d.problemsOpen = false"><Icon name="close" /></button>
    </header>
    <div class="scroll">
      <p v-if="sorted.length === 0" class="muted pad">No problems found.</p>
      <button v-for="(x, i) in sorted" :key="i" class="problem" :class="`sev-${x.severity}`" data-testid="problem-item" @click="focus(x)">
        <span class="dot" />
        <span class="msg">{{ x.message }}</span>
        <span class="where">{{ where(x) }}</span>
        <code>{{ x.code }}</code>
      </button>
    </div>
  </section>
</template>
