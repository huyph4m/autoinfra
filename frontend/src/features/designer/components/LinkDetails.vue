<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { LINK_TYPES, PLANES } from '../model/types'
import type { LinkType, Plane } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const link = computed(() => d.topoLinks.find((l) => l.id === d.linkId))
const diags = computed(() => (link.value ? d.diagIndex.byLink.get(link.value.id) ?? [] : []))
const error = ref<string | null>(null)
watch(() => d.linkId, () => (error.value = null))

const portTypes = computed(() =>
  (link.value?.endpoints ?? []).map((ep) => {
    const p = d.topoNodes.find((n) => n.id === ep.node)?.ports.find((x) => x.id === ep.port)
    return `${ep.node}:${ep.port}${p ? ` (${p.type})` : ''}`
  }),
)

function patch(change: (l: NonNullable<typeof link.value>) => void) {
  if (!link.value) return
  error.value = d.updateLink(link.value.id, change)
}
const num = (raw: string) => (raw === '' ? null : Number(raw))
</script>

<template>
  <aside v-if="link" class="side-panel details" data-testid="link-details" aria-label="Link details">
    <header>
      <span class="chip" :class="`lt-${link.type}`" />
      <div class="htext">
        <h2>Link {{ link.id }}</h2>
        <span class="muted">{{ portTypes.join('  ↔  ') }}</span>
      </div>
      <button type="button" class="icon-btn" title="Close (Esc)" aria-label="Close link details" @click="d.closePanel()"><Icon name="close" /></button>
    </header>
    <div class="scroll">
      <ul v-if="diags.length" class="diag-list">
        <li v-for="(x, i) in diags" :key="i" :class="`sev-${x.severity}`">{{ x.message }}</li>
      </ul>
      <p v-if="error" class="err" data-testid="link-error">{{ error }}</p>
      <section>
        <h3>Connection</h3>
        <label>
          Link type
          <select :value="link.type" data-testid="link-type" @change="patch((l) => void (l.type = ($event.target as HTMLSelectElement).value as LinkType))">
            <option v-for="t in LINK_TYPES" :key="t" :value="t">{{ t.replace(/_/g, ' ') }}</option>
          </select>
        </label>
        <label>
          Zone (plane)
          <select :value="link.plane" data-testid="link-plane" @change="patch((l) => void (l.plane = ($event.target as HTMLSelectElement).value as Plane))">
            <option v-for="p in PLANES" :key="p" :value="p">{{ p.replace(/_/g, ' ') }}</option>
          </select>
        </label>
        <label>Bandwidth (Mbps)<input type="number" min="1" :value="link.bandwidth_mbps ?? ''" data-testid="link-bandwidth" @change="patch((l) => void (l.bandwidth_mbps = num(($event.target as HTMLInputElement).value)))" /></label>
        <label>Subnet<input :value="link.subnet ?? ''" placeholder="10.0.0.0/24" @change="patch((l) => void (l.subnet = ($event.target as HTMLInputElement).value || null))" /></label>
        <label>VLAN<input type="number" min="1" max="4094" :value="link.vlan ?? ''" @change="patch((l) => void (l.vlan = num(($event.target as HTMLInputElement).value)))" /></label>
        <label class="check"><input type="checkbox" :checked="Boolean(link.inspection_required)" @change="patch((l) => void (l.inspection_required = ($event.target as HTMLInputElement).checked))" />Traffic must be inspected</label>
        <label>Description<input :value="link.description ?? ''" @change="patch((l) => void (l.description = ($event.target as HTMLInputElement).value))" /></label>
      </section>
      <button type="button" class="btn danger" data-testid="delete-link" @click="d.removeLink(link.id)"><Icon name="trash" :size="15" /> Delete link</button>
    </div>
  </aside>
</template>
