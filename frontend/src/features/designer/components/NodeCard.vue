<script setup lang="ts">
import { computed } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import type { ComponentData } from '../model/mapping'
import { counts } from '../model/diagnostics'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const props = defineProps<{ id: string; data: ComponentData; selected?: boolean }>()
const d = useDesigner()

const HEAD = 62
const ROW = 26

const node = computed(() => props.data.node)
const ports = computed(() =>
  node.value.ports.map((p, i) => {
    const side = i % 2 === 0 ? 'left' : 'right'
    const row = Math.floor(i / 2)
    return { ...p, side, top: HEAD + row * ROW + ROW / 2 }
  }),
)
const rows = computed(() => Math.max(1, Math.ceil(node.value.ports.length / 2)))
const diags = computed(() => d.diagIndex.byNode.get(props.id))
const c = computed(() => counts(diags.value))
const live = computed(() => d.live[props.id])
const linked = computed(() => {
  const s = new Set<string>()
  for (const e of d.edges) {
    const [a, b] = e.data.link.endpoints
    if (a.node === props.id) s.add(a.port)
    if (b.node === props.id) s.add(b.port)
  }
  return s
})
const title = computed(() => node.value.label || node.value.id)
const pending = computed(() => {
  const entry = node.value.component ? d.paletteById.get(node.value.component) : undefined
  return entry ? !entry.selectable : false
})
const tip = computed(() => (diags.value ?? []).map((x) => `${x.severity}: ${x.message}`).join('\n'))
</script>

<template>
  <div
    class="node-card"
    :class="[
      `plane-${node.plane}`,
      { selected, 'has-error': c.error > 0, 'has-warning': c.error === 0 && c.warning > 0, stale: d.diagnosticsStale },
    ]"
    :style="{ height: `${HEAD + rows * ROW + 10}px` }"
    :data-testid="`node-${id}`"
    @dblclick.stop="d.openDetails(id)"
  >
    <div class="head">
      <span class="icon"><Icon :name="node.type" :size="22" /></span>
      <span class="titles">
        <span class="title" :title="title">{{ title }}</span>
        <span class="sub">{{ node.role.replace(/_/g, ' ') }} · {{ node.plane.replace(/_/g, ' ') }}</span>
      </span>
    </div>
    <div class="badges">
      <span v-if="c.error" class="badge b-error" :title="tip" :data-testid="`badge-error-${id}`">{{ c.error }}</span>
      <span v-if="c.warning" class="badge b-warning" :title="tip" :data-testid="`badge-warning-${id}`">{{ c.warning }}</span>
      <span v-if="live" class="badge b-live" :data-testid="`live-${id}`">{{ live }}</span>
      <span v-if="pending" class="badge b-pending" title="Component is not approved">unapproved</span>
    </div>
    <div v-for="p in ports" :key="p.id" class="port-row" :class="[p.side, `pt-${p.type}`]" :style="{ top: `${p.top - ROW / 2}px` }">
      <span class="port-label" :title="`${p.type}${p.address ? ' ' + p.address : ''}`">{{ p.id }}</span>
    </div>
    <template v-for="p in ports" :key="`h-${p.id}`">
      <Handle
        :id="p.id"
        type="source"
        :position="p.side === 'left' ? Position.Left : Position.Right"
        :style="{ top: `${p.top}px` }"
        :class="['port-handle', `pt-${p.type}`]"
        :data-testid="`handle-${id}-${p.id}`"
      />
      <button
        v-if="!linked.has(p.id)"
        class="port-plus nodrag nopan"
        :class="p.side"
        :style="{ top: `${p.top - 9}px` }"
        :title="`Add and connect a node to ${p.id}`"
        :data-testid="`plus-${id}-${p.id}`"
        @mousedown.stop
        @click.stop="d.openCreator({ node: id, port: p.id })"
      >+</button>
    </template>
  </div>
</template>
