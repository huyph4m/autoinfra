<script setup lang="ts">
import { computed } from 'vue'
import { BaseEdge, EdgeLabelRenderer, getBezierPath } from '@vue-flow/core'
import type { Position } from '@vue-flow/core'
import { counts } from '../model/diagnostics'
import type { TopoLink } from '../model/types'
import { useDesigner } from '../state/designer'

const props = defineProps<{
  id: string
  sourceX: number
  sourceY: number
  targetX: number
  targetY: number
  sourcePosition: Position
  targetPosition: Position
  data: { link: TopoLink }
  selected?: boolean
}>()
const d = useDesigner()

const path = computed(() =>
  getBezierPath({
    sourceX: props.sourceX,
    sourceY: props.sourceY,
    sourcePosition: props.sourcePosition,
    targetX: props.targetX,
    targetY: props.targetY,
    targetPosition: props.targetPosition,
    curvature: 0.35,
  }),
)
const link = computed(() => props.data.link)
const diags = computed(() => d.diagIndex.byLink.get(props.id))
const c = computed(() => counts(diags.value))
const SHORT: Record<string, string> = {
  l2_segment: 'L2',
  routed: 'routed',
  inline_forwarding: 'inline',
  tap_mirror: 'mirror',
  oob_management: 'OOB',
  encrypted_site_to_site: 'S2S',
}
</script>

<template>
  <BaseEdge
    :id="id"
    :path="path[0]"
    :interaction-width="22"
    :class="['typed-edge', `lt-${link.type}`, { selected, 'edge-error': c.error > 0 }]"
  />
  <EdgeLabelRenderer>
    <button
      type="button"
      class="edge-chip nodrag nopan"
      :class="[`lt-${link.type}`, { selected, 'edge-error': c.error > 0 }]"
      :style="{ transform: `translate(-50%, -50%) translate(${path[1]}px, ${path[2]}px)` }"
      :aria-label="`${SHORT[link.type] ?? link.type} link ${id}${c.error ? ` ${c.error} errors` : ''}${c.warning ? ` ${c.warning} warnings` : ''}`"
      :data-testid="`edge-${id}`"
      @click.stop="d.openLink(id)"
    >
      {{ SHORT[link.type] ?? link.type }}
      <span v-if="c.error" class="badge b-error" :data-testid="`edge-badge-error-${id}`">{{
        c.error
      }}</span>
      <span v-if="c.warning" class="badge b-warning" :data-testid="`edge-badge-warning-${id}`">{{
        c.warning
      }}</span>
    </button>
  </EdgeLabelRenderer>
</template>
