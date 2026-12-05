<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ModalDialog } from '../../../shell'
import { useDesigner } from '../state/designer'

const d = useDesigner()
const uid = useId()

const sourceNode = ref('')
const sourcePort = ref('')
const targetNode = ref('')
const targetPort = ref('')

const usedPortKeys = computed(() => {
  const s = new Set<string>()
  for (const link of d.topoLinks) {
    for (const ep of link.endpoints) {
      s.add(`${ep.node}:${ep.port}`)
    }
  }
  return s
})

function isPortFree(nodeId: string, portId: string): boolean {
  return !usedPortKeys.value.has(`${nodeId}:${portId}`)
}

const sourcePorts = computed(
  () => d.topoNodes.find((n) => n.id === sourceNode.value)?.ports ?? [],
)
const targetPorts = computed(
  () => d.topoNodes.find((n) => n.id === targetNode.value)?.ports ?? [],
)

function pickDefaults() {
  const all = d.topoNodes
  if (all.length === 0) return
  const preferredSrc =
    all.find((n) => d.selectedIds.includes(n.id)) ??
    all.find((n) => n.ports.some((p) => isPortFree(n.id, p.id))) ??
    all[0]
  sourceNode.value = preferredSrc.id
  const freeSrcPort =
    preferredSrc.ports.find((p) => isPortFree(preferredSrc.id, p.id)) ?? preferredSrc.ports[0]
  sourcePort.value = freeSrcPort?.id ?? ''

  const otherNodes = all.filter((n) => n.id !== preferredSrc.id)
  const preferredTgt = otherNodes[0] ?? preferredSrc
  targetNode.value = preferredTgt.id
  syncCompatibleTargetPort()
}

function syncCompatibleTargetPort() {
  const tgt = d.topoNodes.find((n) => n.id === targetNode.value)
  if (!tgt) {
    targetPort.value = ''
    return
  }
  const compatible = tgt.ports.find((tp) => {
    if (!isPortFree(tgt.id, tp.id)) return false
    return d.decide({
      source: sourceNode.value,
      sourceHandle: sourcePort.value,
      target: tgt.id,
      targetHandle: tp.id,
    }).ok
  })
  const fallback = tgt.ports.find((tp) => isPortFree(tgt.id, tp.id)) ?? tgt.ports[0]
  targetPort.value = (compatible ?? fallback)?.id ?? ''
}

watch(
  () => d.dialog === 'connect',
  (open) => {
    if (open) pickDefaults()
  },
  { immediate: true },
)

watch(sourceNode, () => {
  const src = d.topoNodes.find((n) => n.id === sourceNode.value)
  const free = src?.ports.find((p) => isPortFree(src.id, p.id)) ?? src?.ports[0]
  sourcePort.value = free?.id ?? ''
  syncCompatibleTargetPort()
})

watch([sourcePort, targetNode], () => {
  syncCompatibleTargetPort()
})

const decision = computed(() => {
  if (!sourceNode.value || !sourcePort.value || !targetNode.value || !targetPort.value) {
    return { ok: false, reason: 'Select both a source node/port and a target node/port.' }
  }
  return d.decide({
    source: sourceNode.value,
    sourceHandle: sourcePort.value,
    target: targetNode.value,
    targetHandle: targetPort.value,
  })
})

function submitConnect() {
  if (!decision.value.ok) return
  const created = d.connect({
    source: sourceNode.value,
    sourceHandle: sourcePort.value,
    target: targetNode.value,
    targetHandle: targetPort.value,
  })
  if (created) {
    d.closeDialog()
  }
}
</script>

<template>
  <ModalDialog
    :open="d.dialog === 'connect'"
    title="Connect two nodes"
    test-id="connect-dialog"
    @close="d.closeDialog()"
  >
    <p v-if="d.topoNodes.length < 2" class="muted" style="margin: 0">
      Add at least two nodes on the canvas to create a typed link between their ports.
    </p>
    <form v-else id="cr-connect-nodes-form" @submit.prevent="submitConnect">
      <div class="row2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`src-node-${uid}`">Source node</label>
          <select
            :id="`src-node-${uid}`"
            v-model="sourceNode"
            class="cr-select"
            data-testid="connect-source-node"
          >
            <option v-for="n in d.topoNodes" :key="n.id" :value="n.id">
              {{ n.label || n.id }} ({{ n.id }})
            </option>
          </select>
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="`src-port-${uid}`">Source port</label>
          <select
            :id="`src-port-${uid}`"
            v-model="sourcePort"
            class="cr-select"
            data-testid="connect-source-port"
          >
            <option v-for="p in sourcePorts" :key="p.id" :value="p.id">
              {{ p.id }} ({{ p.type }}){{ isPortFree(sourceNode, p.id) ? '' : ' · linked' }}
            </option>
          </select>
        </div>
      </div>

      <div class="row2">
        <div class="cr-field">
          <label class="cr-field-label" :for="`tgt-node-${uid}`">Target node</label>
          <select
            :id="`tgt-node-${uid}`"
            v-model="targetNode"
            class="cr-select"
            data-testid="connect-target-node"
          >
            <option v-for="n in d.topoNodes" :key="n.id" :value="n.id">
              {{ n.label || n.id }} ({{ n.id }})
            </option>
          </select>
        </div>
        <div class="cr-field">
          <label class="cr-field-label" :for="`tgt-port-${uid}`">Target port</label>
          <select
            :id="`tgt-port-${uid}`"
            v-model="targetPort"
            class="cr-select"
            data-testid="connect-target-port"
          >
            <option v-for="p in targetPorts" :key="p.id" :value="p.id">
              {{ p.id }} ({{ p.type }}){{ isPortFree(targetNode, p.id) ? '' : ' · linked' }}
            </option>
          </select>
        </div>
      </div>

      <div
        v-if="decision.ok"
        class="cr-banner cr-banner-info"
        data-testid="connect-preview"
        style="margin-top: 6px"
      >
        Will create <strong>{{ decision.linkType?.replace(/_/g, ' ') }}</strong> link in the
        <strong>{{ decision.plane?.replace(/_/g, ' ') }}</strong> plane.
      </div>
      <div
        v-else
        class="cr-banner cr-banner-error"
        role="alert"
        data-testid="connect-refusal"
        style="margin-top: 6px"
      >
        {{ decision.reason }}
      </div>
    </form>
    <template #footer>
      <button type="button" class="cr-btn" @click="d.closeDialog()">Cancel</button>
      <button
        v-if="d.topoNodes.length >= 2"
        type="submit"
        form="cr-connect-nodes-form"
        class="cr-btn cr-btn-primary"
        :disabled="!decision.ok"
        data-testid="connect-submit"
      >
        Create link
      </button>
    </template>
  </ModalDialog>
</template>
