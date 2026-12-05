<script setup lang="ts">
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
async function open(id: string) {
  d.closeDialog()
  await d.loadRevision(id)
}
</script>

<template>
  <div class="modal-backdrop" @click.self="d.closeDialog()">
    <div class="modal" role="dialog" aria-label="Open topology" data-testid="open-dialog">
      <header>
        <h2>Open a topology</h2>
        <button class="icon-btn" aria-label="Close" @click="d.closeDialog()"><Icon name="close" /></button>
      </header>
      <p v-if="d.topologies.length === 0" class="muted pad">No topologies yet.</p>
      <button v-for="t in d.topologies" :key="t.topology_id" class="open-row" :data-testid="`open-${t.topology_id}`" @click="open(t.latest_revision_id)">
        <strong>{{ t.name }}</strong>
        <span class="muted">{{ t.revisions }} revision(s) · {{ t.latest_status }}{{ t.latest_approved_number ? ` · approved r${t.latest_approved_number}` : '' }}</span>
      </button>
    </div>
  </div>
</template>
