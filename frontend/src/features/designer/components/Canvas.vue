<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ConnectionMode, VueFlow, useVueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import { useDesigner } from '../state/designer'
import NodeCard from './NodeCard.vue'
import NoteNode from './NoteNode.vue'
import TypedEdge from './TypedEdge.vue'

const d = useDesigner()
const wrap = ref<HTMLElement | null>(null)
const { fitView, setCenter, screenToFlowCoordinate, getViewport } = useVueFlow()

const connecting = ref(false)
let origin: { nodeId: string; handleId: string | null } | null = null
let connected = false

d.viewport = {
  fit: () => void fitView({ padding: 0.2, maxZoom: 1.1, duration: 200 }),
  focus: (x, y) =>
    void setCenter(x, y, { zoom: Math.max(getViewport().zoom, 0.9), duration: 250 }),
  center: () => {
    const r = wrap.value?.getBoundingClientRect()
    if (!r) return { x: 240, y: 180 }
    return screenToFlowCoordinate({ x: r.left + r.width / 2, y: r.top + r.height / 2 })
  },
}

function onConnectStart(e: { nodeId?: string; handleId?: string | null }) {
  connecting.value = true
  connected = false
  d.refusal = null
  origin = e.nodeId ? { nodeId: e.nodeId, handleId: e.handleId ?? null } : null
}

function isValid(c: {
  id?: string
  source: string
  sourceHandle?: string | null
  target: string
  targetHandle?: string | null
}) {
  if (c.id && d.edges.some((e) => e.id === c.id)) return true
  return d.checkConnection(c)
}

function onConnect(c: {
  source: string
  sourceHandle?: string | null
  target: string
  targetHandle?: string | null
}) {
  connected = d.connect(c) !== null
}

function onConnectEnd(event?: MouseEvent | TouchEvent) {
  connecting.value = false
  d.refusal = null
  if (connected || !origin) return
  const raw = event && 'target' in event ? (event.target as Element | null) : null
  const handle = raw?.closest?.('.vue-flow__handle') as HTMLElement | null
  if (!handle) return
  const target = handle.dataset.nodeid
  const targetHandle = handle.dataset.handleid ?? null
  if (!target) return
  const allowed = d.checkConnection({
    source: origin.nodeId,
    sourceHandle: origin.handleId,
    target,
    targetHandle,
  })
  const decision = allowed ? null : d.refusal
  d.refusal = null
  if (decision) d.toast('error', `Connection refused: ${decision}`)
}

function onNodeDragStop() {
  d.commit(false)
}

function onDrop(e: DragEvent) {
  const defId =
    e.dataTransfer?.getData('application/x-range-definition') ||
    e.dataTransfer?.getData('application/x-range-component')
  if (!defId) return
  const entry = d.resolvePaletteEntry(defId)
  if (!entry) return
  const p = screenToFlowCoordinate({ x: e.clientX, y: e.clientY })
  d.addDefinition(entry, { x: Math.round(p.x - 110), y: Math.round(p.y - 30) })
}

function labelFlowControls() {
  const controlsMap: [string, string][] = [
    ['.vue-flow__controls-zoomin', 'Zoom in'],
    ['.vue-flow__controls-zoomout', 'Zoom out'],
    ['.vue-flow__controls-fitview', 'Fit view'],
    ['.vue-flow__controls-interactive', 'Toggle interactivity'],
  ]
  for (const [selector, label] of controlsMap) {
    const btn = wrap.value?.querySelector<HTMLButtonElement>(selector)
    if (btn && !btn.getAttribute('aria-label')) {
      btn.setAttribute('aria-label', label)
      btn.setAttribute('title', label)
    }
  }
}

onMounted(() => {
  labelFlowControls()
  setTimeout(() => {
    labelFlowControls()
    d.viewport?.fit()
  }, 50)
})

function miniColor(n: { type?: string }) {
  return n.type === 'note' ? '#f4d35e' : '#8a8fb8'
}
</script>

<template>
  <div
    ref="wrap"
    class="canvas-wrap"
    data-testid="canvas"
    @dragover.prevent
    @drop.prevent="onDrop"
  >
    <VueFlow
      v-model:nodes="d.nodes"
      v-model:edges="d.edges"
      :connection-mode="ConnectionMode.Loose"
      :is-valid-connection="isValid"
      :delete-key-code="null"
      :multi-selection-key-code="['Meta', 'Control']"
      selection-key-code="Shift"
      :min-zoom="0.2"
      :max-zoom="2"
      :snap-to-grid="true"
      :snap-grid="[10, 10]"
      :connection-radius="28"
      :default-edge-options="{ type: 'typed' }"
      :elevate-edges-on-select="true"
      @connect="onConnect"
      @connect-start="onConnectStart"
      @connect-end="onConnectEnd"
      @node-drag-stop="onNodeDragStop"
      @pane-click="() => (d.panel === 'link' ? d.closePanel() : undefined)"
    >
      <template #node-component="p"><NodeCard v-bind="p" /></template>
      <template #node-note="p"><NoteNode v-bind="p" /></template>
      <template #edge-typed="p"><TypedEdge v-bind="p" /></template>
      <Background :gap="22" :size="1.6" pattern-color="var(--grid-dot)" />
      <Controls position="bottom-left" :show-interactive="false" />
      <MiniMap
        pannable
        zoomable
        :node-color="miniColor"
        :node-stroke-width="2"
        mask-color="var(--minimap-mask)"
      />
    </VueFlow>
    <div v-if="d.nodes.length === 0" class="empty-hint" data-testid="empty-hint">
      <strong>Start your scenario</strong>
      <span>
        Press <kbd>N</kbd> or <kbd>Tab</kbd>, click <em>Add node</em>, or pick a template.
      </span>
    </div>
    <div
      v-if="connecting"
      class="connect-banner"
      :class="{ refused: d.refusal }"
      data-testid="connect-banner"
    >
      {{ d.refusal ? `Not allowed: ${d.refusal}` : 'Drop on a compatible port to connect.' }}
    </div>
  </div>
</template>
