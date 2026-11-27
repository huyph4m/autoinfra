<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NODE_ROLES, PLANES, PORT_TYPES } from '../model/types'
import type { ParamSpec, PortType, TopoNode } from '../model/types'
import { paramProblem } from '../model/params'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const node = computed<TopoNode | undefined>(() => d.topoNodes.find((n) => n.id === d.detailsId))
const entry = computed(() => (node.value?.component ? d.paletteById.get(node.value.component) : undefined))
const schema = computed<Record<string, ParamSpec>>(() => entry.value?.config_schema ?? {})
const idDraft = ref('')
const idError = ref<string | null>(null)
const fieldErrors = ref<Record<string, string>>({})
const portError = ref<string | null>(null)
const diags = computed(() => (node.value ? d.diagIndex.byNode.get(node.value.id) ?? [] : []))

watch(
  () => d.detailsId,
  () => {
    idDraft.value = d.detailsId ?? ''
    idError.value = null
    fieldErrors.value = {}
    portError.value = null
  },
  { immediate: true },
)

function setId() {
  if (!node.value || idDraft.value === node.value.id) return
  idError.value = d.renameNode(node.value.id, idDraft.value)
}
function setField(field: 'label' | 'role' | 'plane' | 'os', value: string) {
  if (!node.value) return
  d.updateNode(node.value.id, (n) => {
    if (field === 'os') n.os = value === '' ? null : value
    else (n as Record<string, unknown>)[field] = value
  })
}
function setImage(part: 'name' | 'version', value: string) {
  if (!node.value) return
  d.updateNode(node.value.id, (n) => {
    const img = n.image ?? { name: '', version: '' }
    n.image = { ...img, [part]: value }
    if (!n.image.name && !n.image.version) n.image = null
  })
}
function setRangeOwned(v: boolean) {
  if (node.value) d.updateNode(node.value.id, (n) => void (n.range_owned = v))
}
function setParam(key: string, spec: ParamSpec, raw: string | boolean) {
  if (!node.value) return
  const value = spec.type === 'integer' ? (raw === '' ? NaN : Number(raw)) : raw
  const problem = paramProblem(spec, value)
  if (problem) {
    fieldErrors.value = { ...fieldErrors.value, [key]: problem }
    return
  }
  const { [key]: _gone, ...rest } = fieldErrors.value
  void _gone
  fieldErrors.value = rest
  d.updateNode(node.value.id, (n) => void (n.config = { ...(n.config ?? {}), [key]: value }))
}
function setPort(portId: string, field: 'id' | 'type' | 'address' | 'vlan' | 'speed_mbps', raw: string) {
  if (!node.value) return
  portError.value = null
  if (field === 'id') {
    if (raw !== portId) portError.value = d.renamePort(node.value.id, portId, raw)
    return
  }
  d.updateNode(node.value.id, (n) => {
    n.ports = n.ports.map((p) => {
      if (p.id !== portId) return p
      if (field === 'type') return { ...p, type: raw as PortType }
      if (field === 'address') return { ...p, address: raw === '' ? null : raw }
      return { ...p, [field]: raw === '' ? null : Number(raw) }
    })
  })
}
const portLinks = (portId: string) =>
  d.topoLinks.some((l) => l.endpoints.some((e) => e.node === node.value?.id && e.port === portId))
const newPortType = ref<PortType>('data')
</script>

<template>
  <aside v-if="node" class="side-panel details" data-testid="node-details" aria-label="Node details">
    <header>
      <span class="icon"><Icon :name="node.type" :size="22" /></span>
      <div class="htext">
        <h2>{{ node.label || node.id }}</h2>
        <span class="muted">{{ entry?.display_name ?? node.component ?? node.type }}</span>
      </div>
      <button class="icon-btn" title="Close (Esc)" aria-label="Close details" @click="d.closePanel()"><Icon name="close" /></button>
    </header>
    <div class="scroll">
      <ul v-if="diags.length" class="diag-list">
        <li v-for="(x, i) in diags" :key="i" :class="`sev-${x.severity}`">{{ x.message }}</li>
      </ul>

      <section>
        <h3>General</h3>
        <label>Name<input :value="node.label ?? ''" data-testid="field-label" @change="setField('label', ($event.target as HTMLInputElement).value)" /></label>
        <label>
          Node id
          <input v-model="idDraft" data-testid="field-id" :class="{ bad: idError }" @change="setId" />
          <small v-if="idError" class="err">{{ idError }}</small>
        </label>
        <label>
          Role
          <select :value="node.role" data-testid="field-role" @change="setField('role', ($event.target as HTMLSelectElement).value)">
            <option v-for="r in NODE_ROLES" :key="r" :value="r">{{ r.replace(/_/g, ' ') }}</option>
          </select>
        </label>
        <label>
          Zone (plane)
          <select :value="node.plane" data-testid="field-plane" @change="setField('plane', ($event.target as HTMLSelectElement).value)">
            <option v-for="p in PLANES" :key="p" :value="p">{{ p.replace(/_/g, ' ') }}</option>
          </select>
        </label>
        <label>OS family<input :value="node.os ?? ''" placeholder="linux, windows…" @change="setField('os', ($event.target as HTMLInputElement).value)" /></label>
        <label class="check"><input type="checkbox" :checked="Boolean(node.range_owned)" @change="setRangeOwned(($event.target as HTMLInputElement).checked)" />Owned by the range (valid stimulus target)</label>
      </section>

      <section>
        <h3>Image</h3>
        <div class="row2">
          <label>Name<input :value="node.image?.name ?? ''" @change="setImage('name', ($event.target as HTMLInputElement).value)" /></label>
          <label>Version<input :value="node.image?.version ?? ''" @change="setImage('version', ($event.target as HTMLInputElement).value)" /></label>
        </div>
        <small class="muted">Images are checked against the approved catalog on validation.</small>
      </section>

      <section v-if="Object.keys(schema).length">
        <h3>Parameters</h3>
        <label v-for="(spec, key) in schema" :key="key">
          {{ String(key).replace(/_/g, ' ') }}<span v-if="spec.unit" class="muted"> ({{ spec.unit }})</span>
          <select
            v-if="spec.type === 'enum'"
            :value="String(node.config?.[key] ?? spec.default)"
            :data-testid="`param-${key}`"
            @change="setParam(String(key), spec, ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="a in spec.allowed ?? []" :key="String(a)" :value="a">{{ a }}</option>
          </select>
          <input
            v-else-if="spec.type === 'boolean'"
            type="checkbox"
            :checked="Boolean(node.config?.[key] ?? spec.default)"
            :data-testid="`param-${key}`"
            @change="setParam(String(key), spec, ($event.target as HTMLInputElement).checked)"
          />
          <input
            v-else
            type="number"
            :min="spec.min ?? undefined"
            :max="spec.max ?? undefined"
            :value="Number(node.config?.[key] ?? spec.default)"
            :class="{ bad: fieldErrors[String(key)] }"
            :data-testid="`param-${key}`"
            @change="setParam(String(key), spec, ($event.target as HTMLInputElement).value)"
          />
          <small v-if="fieldErrors[String(key)]" class="err">{{ fieldErrors[String(key)] }}</small>
          <small v-else-if="spec.description" class="muted">{{ spec.description }}</small>
        </label>
      </section>
      <section v-else>
        <h3>Parameters</h3>
        <p class="muted">This component has no configurable parameters.</p>
      </section>

      <section>
        <h3>Ports and addressing</h3>
        <p v-if="portError" class="err">{{ portError }}</p>
        <div v-for="p in node.ports" :key="p.id" class="port-edit" :data-testid="`port-${p.id}`">
          <input :value="p.id" aria-label="Port name" class="pid" @change="setPort(p.id, 'id', ($event.target as HTMLInputElement).value)" />
          <select :value="p.type" aria-label="Port type" @change="setPort(p.id, 'type', ($event.target as HTMLSelectElement).value)">
            <option v-for="t in PORT_TYPES" :key="t" :value="t">{{ t }}</option>
          </select>
          <input :value="p.address ?? ''" placeholder="10.0.0.1/24" aria-label="Address" :data-testid="`port-address-${p.id}`" @change="setPort(p.id, 'address', ($event.target as HTMLInputElement).value)" />
          <input :value="p.vlan ?? ''" type="number" min="1" max="4094" placeholder="VLAN" aria-label="VLAN" @change="setPort(p.id, 'vlan', ($event.target as HTMLInputElement).value)" />
          <input :value="p.speed_mbps ?? ''" type="number" min="1" placeholder="Mbps" aria-label="Speed in Mbps" @change="setPort(p.id, 'speed_mbps', ($event.target as HTMLInputElement).value)" />
          <button class="icon-btn" :title="portLinks(p.id) ? 'Removes the link on this port too' : 'Remove port'" :aria-label="`Remove port ${p.id}`" @click="d.removePort(node.id, p.id)"><Icon name="trash" :size="15" /></button>
        </div>
        <div class="add-port">
          <select v-model="newPortType" aria-label="New port type"><option v-for="t in PORT_TYPES" :key="t" :value="t">{{ t }}</option></select>
          <button class="btn small" data-testid="add-port" @click="d.addPort(node.id, newPortType)">Add port</button>
        </div>
      </section>

      <section>
        <h3>Placement hints</h3>
        <div class="row2">
          <label>Site<input :value="(node.placement?.site as string) ?? ''" @change="d.updateNode(node.id, (n) => void (n.placement = { ...(n.placement ?? {}), site: ($event.target as HTMLInputElement).value || null }))" /></label>
          <label>vCPU<input type="number" min="1" :value="(node.placement?.vcpu as number) ?? ''" @change="d.updateNode(node.id, (n) => void (n.placement = { ...(n.placement ?? {}), vcpu: ($event.target as HTMLInputElement).value ? Number(($event.target as HTMLInputElement).value) : null }))" /></label>
        </div>
      </section>
    </div>
  </aside>
</template>
