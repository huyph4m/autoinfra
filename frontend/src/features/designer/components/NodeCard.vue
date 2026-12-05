<script setup lang="ts">
import { computed } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { counts, worstSeverity } from '../model/diagnostics'
import type { ComponentData } from '../model/mapping'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const props = defineProps<{ id: string; data: ComponentData; selected?: boolean }>()
const d = useDesigner()

const HEAD = 62
const ROW = 26

const node = computed(() => props.data.node)
const resolved = computed(() => d.resolveNodeInfo(node.value))

const ports = computed(() =>
  node.value.ports.map((p, i) => {
    const side = i % 2 === 0 ? 'left' : 'right'
    const row = Math.floor(i / 2)
    const pDiags = d.diagIndex.byNodePort.get(`${props.id}:${p.id}`)
    const pSev = worstSeverity(pDiags)
    const pTip = pDiags?.map((x) => `[${x.code}] ${x.message}`).join('\n') ?? ''
    return {
      ...p,
      side,
      top: HEAD + row * ROW + ROW / 2,
      diagSeverity: pSev,
      diagTip: pTip,
    }
  }),
)

const rows = computed(() => Math.max(1, Math.ceil(node.value.ports.length / 2)))
const diags = computed(() => d.diagIndex.byNode.get(props.id))
const c = computed(() => counts(diags.value))
const live = computed(() => d.live[props.id])
const overlay = computed(() => d.nodeOverlays[props.id] ?? null)
const failExtra = computed(() => (overlay.value?.state === 'failed' ? 54 : 0))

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
const subtitle = computed(() => {
  const roleLabel = node.value.role.replace(/_/g, ' ')
  const planeLabel = node.value.plane.replace(/_/g, ' ')
  if (node.value.definition) {
    return `${roleLabel} · ${planeLabel} · ${node.value.definition.id}@${node.value.definition.version}`
  }
  return `${roleLabel} · ${planeLabel}`
})

const legacyUnapproved = computed(() => {
  if (node.value.definition) return false
  const entry = node.value.component ? d.legacyComponentsById.get(node.value.component) : undefined
  return entry ? !entry.selectable : false
})

const defBadge = computed(() => {
  const r = resolved.value
  if (!r.pinned || !r.status || r.status === 'approved') return null
  return {
    status: r.status,
    label: r.badgeLabel ?? r.status,
  }
})

const hasVisualError = computed(
  () =>
    c.value.error > 0 ||
    (defBadge.value !== null && defBadge.value.status !== 'deprecated'),
)
const hasVisualWarning = computed(
  () =>
    !hasVisualError.value &&
    (c.value.warning > 0 || defBadge.value?.status === 'deprecated'),
)

const tip = computed(() =>
  (diags.value ?? []).map((x) => `${x.severity} [${x.code}]: ${x.message}`).join('\n'),
)

const cardAriaLabel = computed(() => {
  const parts = [`Node ${title.value}`, subtitle.value]
  if (defBadge.value) parts.push(`definition ${defBadge.value.label}`)
  if (c.value.error > 0) parts.push(`${c.value.error} error(s)`)
  if (overlay.value) parts.push(`step state ${overlay.value.state}`)
  return parts.join(', ')
})
</script>

<template>
  <div
    class="node-card"
    tabindex="0"
    role="group"
    :aria-label="cardAriaLabel"
    :class="[
      `plane-${node.plane}`,
      {
        selected,
        'has-error': hasVisualError,
        'has-warning': hasVisualWarning,
        'has-runtime-failure': overlay?.state === 'failed',
        stale: d.diagnosticsStale,
      },
    ]"
    :style="{ height: `${HEAD + rows * ROW + 10 + failExtra}px` }"
    :data-testid="`node-${id}`"
    @dblclick.stop="d.openDetails(id)"
    @keydown.enter.self.prevent="d.openDetails(id)"
  >
    <div class="head">
      <span class="icon"><Icon :name="node.type" :size="22" /></span>
      <span class="titles">
        <span class="title" :title="title">{{ title }}</span>
        <span class="sub" :title="subtitle">{{ subtitle }}</span>
      </span>
    </div>
    <div class="badges">
      <span
        v-if="defBadge"
        class="badge"
        :class="`b-def-${defBadge.status}`"
        :title="tip || `Pinned definition is ${defBadge.label}`"
        :data-testid="`badge-def-${id}`"
      >
        {{ defBadge.label }}
      </span>
      <span
        v-if="c.error"
        class="badge b-error"
        :title="tip"
        :data-testid="`badge-error-${id}`"
      >
        {{ c.error }}
      </span>
      <span
        v-if="c.warning"
        class="badge b-warning"
        :title="tip"
        :data-testid="`badge-warning-${id}`"
      >
        {{ c.warning }}
      </span>
      <span
        v-if="overlay"
        class="badge"
        :class="`b-step-${overlay.state}`"
        :title="overlay.errorMessage ?? `Node step state: ${overlay.state}`"
        :data-testid="`node-step-state-${id}`"
      >
        {{ overlay.state }}
      </span>
      <span v-if="live" class="badge b-live" :data-testid="`live-${id}`">{{ live }}</span>
      <span v-if="legacyUnapproved" class="badge b-pending" title="Component is not approved">
        unapproved
      </span>
    </div>
    <div
      v-for="p in ports"
      :key="p.id"
      class="port-row"
      :class="[
        p.side,
        `pt-${p.type}`,
        {
          'port-has-error': p.diagSeverity === 'error',
          'port-has-warning': p.diagSeverity === 'warning',
        },
      ]"
      :style="{ top: `${p.top - ROW / 2}px` }"
      :data-testid="p.diagSeverity ? `port-diag-${id}-${p.id}` : undefined"
    >
      <span
        class="port-label"
        :title="
          p.diagTip
            ? `${p.id} (${p.type}) — ${p.diagTip}`
            : `${p.type}${p.address ? ' ' + p.address : ''}`
        "
      >
        {{ p.id }}
      </span>
    </div>
    <template v-for="p in ports" :key="`h-${p.id}`">
      <Handle
        :id="p.id"
        type="source"
        :position="p.side === 'left' ? Position.Left : Position.Right"
        :style="{ top: `${p.top}px` }"
        :class="[
          'port-handle',
          `pt-${p.type}`,
          { 'port-has-error': p.diagSeverity === 'error' },
        ]"
        :data-testid="`handle-${id}-${p.id}`"
      />
      <button
        v-if="!linked.has(p.id)"
        type="button"
        class="port-plus nodrag nopan"
        :class="p.side"
        :style="{ top: `${p.top - 9}px` }"
        :title="`Add and connect a node to ${p.id}`"
        :aria-label="`Add and connect a node to ${title} port ${p.id}`"
        :data-testid="`plus-${id}-${p.id}`"
        @mousedown.stop
        @click.stop="d.openCreator({ node: id, port: p.id })"
      >
        +
      </button>
    </template>
    <div
      v-if="overlay?.state === 'failed'"
      class="node-runtime-failure nodrag nopan"
      :style="{ top: `${HEAD + rows * ROW + 6}px` }"
      :title="overlay.errorMessage ?? undefined"
      :data-testid="`node-error-${id}`"
    >
      <span class="node-fail-code" :title="overlay.errorMessage ?? undefined">
        [{{ overlay.errorCode ?? 'step_failed' }}]
      </span>
      <button
        type="button"
        class="btn small danger node-redeploy-btn nodrag nopan"
        :disabled="!overlay.canRedeploy"
        :title="overlay.redeployReason"
        :aria-label="`Redeploy failed node ${title}`"
        :data-testid="`redeploy-node-${id}`"
        @mousedown.stop
        @click.stop="d.promptLifecycleConfirm('redeploy', id)"
      >
        Redeploy
      </button>
    </div>
  </div>
</template>
