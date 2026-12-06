<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  SchemaForm,
  StatusBadge,
  type JsonSchemaSubset,
  type SchemaValidationIssue,
  clonePlain,
  validateAgainstSchema,
} from '../../../shell'
import { legacyParamsToJsonSchema } from '../model/definitions'
import { extractSchemaDiagnosticsForNode } from '../model/diagnostics'
import { NODE_ROLES, PLANES, PORT_TYPES } from '../model/types'
import type { Diagnostic, PortType, TopoNode } from '../model/types'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const node = computed<TopoNode | undefined>(() => d.topoNodes.find((n) => n.id === d.detailsId))
const overlay = computed(() => (node.value ? (d.nodeOverlays[node.value.id] ?? null) : null))
const resolved = computed(() => (node.value ? d.resolveNodeInfo(node.value) : null))
const legacyEntry = computed(() =>
  node.value?.component ? d.legacyComponentsById.get(node.value.component) : undefined,
)

const effectiveSchema = computed<JsonSchemaSubset | null>(() => {
  if (resolved.value?.schema) return resolved.value.schema
  if (legacyEntry.value?.config_schema) {
    return legacyParamsToJsonSchema(legacyEntry.value.config_schema)
  }
  return null
})

const diags = computed<Diagnostic[]>(() =>
  node.value ? (d.diagIndex.byNode.get(node.value.id) ?? []) : [],
)

const typeDiagnostics = computed<Diagnostic[]>(() =>
  node.value ? (d.diagIndex.byNodeField.get(node.value.id)?.get('type') ?? []) : [],
)

const schemaDiagnostics = computed(() =>
  node.value
    ? extractSchemaDiagnosticsForNode(d.diagIndex, node.value.id, effectiveSchema.value)
    : { fieldErrors: {}, unmatched: [] as Diagnostic[] },
)

const idDraft = ref('')
const idError = ref<string | null>(null)
const portError = ref<string | null>(null)
const configDraft = ref<Record<string, unknown>>({})
const inlineIssues = ref<SchemaValidationIssue[]>([])
const newPortType = ref<PortType>('data')

watch(
  () => [d.detailsId, node.value ? JSON.stringify(node.value.config ?? {}) : ''] as const,
  ([nextId], prev) => {
    const prevId = prev?.[0]
    if (nextId !== prevId) {
      idDraft.value = nextId ?? ''
      idError.value = null
      portError.value = null
      inlineIssues.value = []
      configDraft.value = clonePlain(node.value?.config ?? {})
    } else if (inlineIssues.value.length === 0 && node.value) {
      configDraft.value = clonePlain(node.value.config ?? {})
    }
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

function onSchemaModelUpdate(nextVal: Record<string, unknown>) {
  if (!node.value || !effectiveSchema.value) return
  configDraft.value = clonePlain(nextVal)
  const issues = validateAgainstSchema(effectiveSchema.value, nextVal, '', { rootObject: true })
  inlineIssues.value = issues
  d.setInlineFormIssues(node.value.id, issues)
  if (issues.length === 0) {
    d.updateNode(node.value.id, (n) => {
      n.config = clonePlain(nextVal)
    })
  }
}

function onSchemaValidation(issues: SchemaValidationIssue[]) {
  if (!node.value) return
  inlineIssues.value = issues
  d.setInlineFormIssues(node.value.id, issues)
}

function pruneUndeclaredParameters() {
  if (!node.value || !effectiveSchema.value?.properties) return
  const allowedKeys = new Set(Object.keys(effectiveSchema.value.properties))
  const cleaned: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(configDraft.value)) {
    if (allowedKeys.has(k)) cleaned[k] = clonePlain(v)
  }
  configDraft.value = cleaned
  onSchemaModelUpdate(cleaned)
}

function setPort(
  portId: string,
  field: 'id' | 'type' | 'address' | 'vlan' | 'speed_mbps',
  raw: string,
) {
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

function portDiagnostics(portId: string): Diagnostic[] {
  if (!node.value) return []
  return d.diagIndex.byNodePort.get(`${node.value.id}:${portId}`) ?? []
}

const missingDeclaredPorts = computed(() => {
  if (!node.value || !resolved.value) return []
  const existing = new Set(node.value.ports.map((p) => p.id))
  return resolved.value.declaredPorts.filter((dp) => !existing.has(dp.id))
})

function restoreDeclaredPort(portId: string, portType?: PortType) {
  if (!node.value) return
  d.addPort(node.value.id, portType ?? 'data', portId)
}

const portLinks = (portId: string) =>
  d.topoLinks.some((l) => l.endpoints.some((e) => e.node === node.value?.id && e.port === portId))

const subtitleText = computed(() => {
  if (resolved.value?.pinned && resolved.value.pin) {
    return `${resolved.value.displayName} (${resolved.value.pin.id}@${resolved.value.pin.version})`
  }
  return legacyEntry.value?.display_name ?? node.value?.component ?? node.value?.type ?? ''
})
</script>

<template>
  <aside
    v-if="node"
    class="side-panel details"
    data-testid="node-details"
    aria-label="Node details"
  >
    <header>
      <span class="icon"><Icon :name="node.type" :size="22" /></span>
      <div class="htext">
        <h2>{{ node.label || node.id }}</h2>
        <span class="muted">{{ subtitleText }}</span>
      </div>
      <button
        type="button"
        class="icon-btn"
        title="Close (Esc)"
        aria-label="Close details"
        @click="d.closePanel()"
      >
        <Icon name="close" />
      </button>
    </header>
    <div class="scroll">
      <!-- Live Instance Runtime Execution Overlay (T61 Criterion 1 & 4 — strictly display-only) -->
      <section v-if="overlay" data-testid="node-runtime-section">
        <h3>Instance runtime</h3>
        <div
          class="def-pin-card"
          :class="{ 'is-bad': overlay.state === 'failed' }"
        >
          <div class="def-pin-header">
            <span>
              <strong>Step state</strong>
              <small class="muted" style="margin-left: 6px">
                ({{ overlay.succeeded }}/{{ overlay.steps }} succeeded<template v-if="overlay.failed > 0">, {{ overlay.failed }} failed</template>)
              </small>
            </span>
            <StatusBadge :status="overlay.state" data-testid="details-node-step-state" />
          </div>
          <div
            v-if="overlay.state === 'failed'"
            class="field-diag-box"
            role="alert"
            data-testid="details-node-error"
          >
            <code>{{ overlay.errorCode ?? 'step_failed' }}</code> —
            {{ overlay.errorMessage ?? 'Node execution step failed.' }}
          </div>
          <div v-if="overlay.state === 'failed'" style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-top: 4px">
            <small class="muted">{{ overlay.redeployReason }}</small>
            <button
              type="button"
              class="btn small danger"
              :disabled="!overlay.canRedeploy"
              :title="overlay.redeployReason"
              data-testid="details-redeploy-node"
              @click="d.promptLifecycleConfirm('redeploy', node.id)"
            >
              Redeploy node
            </button>
          </div>
        </div>
      </section>

      <!-- Node Definition Pin & Status (Criterion 1 & 5) -->
      <section v-if="resolved?.pinned && resolved.pin" data-testid="node-definition-pin">
        <h3>Node definition</h3>
        <div
          class="def-pin-card"
          :class="{
            'is-bad':
              resolved.status !== null &&
              resolved.status !== 'approved' &&
              resolved.status !== 'deprecated',
            'is-warn': resolved.status === 'deprecated',
          }"
        >
          <div class="def-pin-header">
            <strong>{{ resolved.displayName }}</strong>
            <StatusBadge
              :status="resolved.status ?? 'unknown'"
              :label="resolved.badgeLabel ?? 'approved'"
              data-testid="node-definition-status"
            />
          </div>
          <div class="def-pin-meta">
            {{ resolved.pin.id }} · v{{ resolved.pin.version }} ·
            {{ resolved.pin.digest.slice(0, 19) }}…
          </div>
          <p v-if="resolved.deprecationReason" class="err" style="margin: 0">
            Deprecated: {{ resolved.deprecationReason }}
          </p>
          <div
            v-for="(pd, idx) in resolved.pinDiagnostics"
            :key="idx"
            class="field-diag-box"
            role="alert"
            data-testid="field-diag-definition"
          >
            <code>{{ pd.code }}</code> — {{ pd.message }}
          </div>
          <p
            v-if="
              resolved.pinDiagnostics.length === 0 &&
              resolved.status &&
              resolved.status !== 'approved'
            "
            class="field-diag-box"
            role="alert"
            data-testid="field-diag-definition"
          >
            <code>definition_{{ resolved.status }}</code> — Pinned definition
            {{ resolved.pin.id }} {{ resolved.pin.version }} is {{ resolved.badgeLabel }}.
          </p>
        </div>
      </section>

      <!-- General Node Diagnostics Summary -->
      <ul v-if="diags.length" class="diag-list" data-testid="node-diag-list">
        <li v-for="(x, i) in diags" :key="i" :class="`sev-${x.severity}`">
          <code>[{{ x.code }}]</code> {{ x.message }}
        </li>
      </ul>

      <section>
        <h3>General</h3>
        <label>
          Name
          <input
            :value="node.label ?? ''"
            data-testid="field-label"
            @change="setField('label', ($event.target as HTMLInputElement).value)"
          />
        </label>
        <label>
          Node id
          <input
            v-model="idDraft"
            data-testid="field-id"
            :class="{ bad: idError }"
            @change="setId"
          />
          <small v-if="idError" class="err" role="alert">{{ idError }}</small>
        </label>
        <div v-if="typeDiagnostics.length" class="field-diag-box" role="alert" data-testid="field-diag-type">
          <div v-for="(td, i) in typeDiagnostics" :key="i">
            <code>{{ td.code }}</code> — {{ td.message }}
          </div>
        </div>
        <label>
          Role
          <select
            :value="node.role"
            data-testid="field-role"
            @change="setField('role', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="r in NODE_ROLES" :key="r" :value="r">
              {{ r.replace(/_/g, ' ') }}
            </option>
          </select>
        </label>
        <label>
          Zone (plane)
          <select
            :value="node.plane"
            data-testid="field-plane"
            @change="setField('plane', ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="p in PLANES" :key="p" :value="p">
              {{ p.replace(/_/g, ' ') }}
            </option>
          </select>
        </label>
        <label>
          OS family
          <input
            :value="node.os ?? ''"
            placeholder="linux, windows…"
            @change="setField('os', ($event.target as HTMLInputElement).value)"
          />
        </label>
        <label class="check">
          <input
            type="checkbox"
            :checked="Boolean(node.range_owned)"
            @change="setRangeOwned(($event.target as HTMLInputElement).checked)"
          />
          Owned by the range (valid stimulus target)
        </label>
      </section>

      <section v-if="!node.definition">
        <h3>Image</h3>
        <div class="row2">
          <label>
            Name
            <input
              :value="node.image?.name ?? ''"
              @change="setImage('name', ($event.target as HTMLInputElement).value)"
            />
          </label>
          <label>
            Version
            <input
              :value="node.image?.version ?? ''"
              @change="setImage('version', ($event.target as HTMLInputElement).value)"
            />
          </label>
        </div>
        <small class="muted">Images are checked against the approved catalog on validation.</small>
      </section>

      <!-- Parameters powered by shared T49 SchemaForm.vue (Criterion 1, 2, 3) -->
      <section data-testid="node-parameters-section">
        <h3>Parameters</h3>
        <div
          v-if="schemaDiagnostics.unmatched.length"
          class="field-diag-box"
          role="alert"
          data-testid="schema-unmatched-diagnostics"
          style="margin-bottom: 10px"
        >
          <div v-for="(ud, idx) in schemaDiagnostics.unmatched" :key="idx">
            <code>{{ ud.code }}</code>
            <span v-if="ud.field"> ({{ ud.field }})</span> — {{ ud.message }}
          </div>
          <button
            v-if="effectiveSchema?.additionalProperties === false"
            type="button"
            class="btn small"
            style="margin-top: 6px"
            data-testid="prune-undeclared-params"
            @click="pruneUndeclaredParameters"
          >
            Remove undeclared parameters
          </button>
        </div>

        <template v-if="effectiveSchema && Object.keys(effectiveSchema.properties ?? {}).length > 0">
          <SchemaForm
            :schema="effectiveSchema"
            :model-value="configDraft"
            :external-errors="schemaDiagnostics.fieldErrors"
            @update:model-value="onSchemaModelUpdate"
            @validation="onSchemaValidation"
          />
          <p
            v-if="inlineIssues.length > 0"
            class="err"
            role="alert"
            data-testid="node-inline-param-summary"
            style="margin-top: 8px"
          >
            {{ inlineIssues.length }} invalid parameter value(s) — fix inline errors before saving.
          </p>
        </template>
        <p v-else-if="resolved?.pinned && resolved.status === 'unknown'" class="muted">
          Parameter schema unavailable because definition {{ resolved.pin?.id }}
          {{ resolved.pin?.version }} is unknown.
        </p>
        <p v-else class="muted">This node has no configurable parameters.</p>
      </section>

      <!-- Ports & Addressing with per-port T44 diagnostic markers (Criterion 3) -->
      <section>
        <h3>Ports and addressing</h3>
        <p v-if="portError" class="err" role="alert">{{ portError }}</p>
        <div
          v-for="p in node.ports"
          :key="p.id"
          class="port-block"
          :class="{ 'has-diag-error': portDiagnostics(p.id).length > 0 }"
          :data-testid="`port-${p.id}`"
        >
          <div class="port-edit">
            <input
              :value="p.id"
              aria-label="Port name"
              class="pid"
              @change="setPort(p.id, 'id', ($event.target as HTMLInputElement).value)"
            />
            <select
              :value="p.type"
              aria-label="Port type"
              :data-testid="`port-type-${p.id}`"
              @change="setPort(p.id, 'type', ($event.target as HTMLSelectElement).value)"
            >
              <option v-for="t in PORT_TYPES" :key="t" :value="t">{{ t }}</option>
            </select>
            <input
              :value="p.address ?? ''"
              placeholder="10.0.0.1/24"
              aria-label="Address"
              :data-testid="`port-address-${p.id}`"
              @change="setPort(p.id, 'address', ($event.target as HTMLInputElement).value)"
            />
            <input
              :value="p.vlan ?? ''"
              type="number"
              min="1"
              max="4094"
              placeholder="VLAN"
              aria-label="VLAN"
              @change="setPort(p.id, 'vlan', ($event.target as HTMLInputElement).value)"
            />
            <input
              :value="p.speed_mbps ?? ''"
              type="number"
              min="1"
              placeholder="Mbps"
              aria-label="Speed in Mbps"
              @change="setPort(p.id, 'speed_mbps', ($event.target as HTMLInputElement).value)"
            />
            <button
              type="button"
              class="icon-btn"
              :title="portLinks(p.id) ? 'Removes the link on this port too' : 'Remove port'"
              :aria-label="`Remove port ${p.id}`"
              :data-testid="`remove-port-${p.id}`"
              @click="d.removePort(node.id, p.id)"
            >
              <Icon name="trash" :size="15" />
            </button>
          </div>
          <p
            v-for="(pd, pIdx) in portDiagnostics(p.id)"
            :key="pIdx"
            class="err port-diag-msg"
            role="alert"
            :data-testid="`port-diag-msg-${p.id}`"
          >
            <code>[{{ pd.code }}]</code> {{ pd.message }}
          </p>
        </div>

        <div v-if="missingDeclaredPorts.length" style="display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px">
          <button
            v-for="dp in missingDeclaredPorts"
            :key="dp.id"
            type="button"
            class="btn small"
            :data-testid="`restore-port-${dp.id}`"
            @click="restoreDeclaredPort(dp.id, dp.type)"
          >
            + Restore {{ dp.id }} ({{ dp.type ?? 'data' }})
          </button>
        </div>

        <div class="add-port">
          <select v-model="newPortType" aria-label="New port type">
            <option v-for="t in PORT_TYPES" :key="t" :value="t">{{ t }}</option>
          </select>
          <button
            type="button"
            class="btn small"
            data-testid="add-port"
            @click="d.addPort(node.id, newPortType)"
          >
            Add port
          </button>
        </div>
      </section>

      <section>
        <h3>Placement hints</h3>
        <div class="row2">
          <label>
            Site
            <input
              :value="(node.placement?.site as string) ?? ''"
              @change="
                d.updateNode(node.id, (n) => {
                  n.placement = {
                    ...(n.placement ?? {}),
                    site: ($event.target as HTMLInputElement).value || null,
                  }
                })
              "
            />
          </label>
          <label>
            vCPU
            <input
              type="number"
              min="1"
              :value="(node.placement?.vcpu as number) ?? ''"
              @change="
                d.updateNode(node.id, (n) => {
                  n.placement = {
                    ...(n.placement ?? {}),
                    vcpu: ($event.target as HTMLInputElement).value
                      ? Number(($event.target as HTMLInputElement).value)
                      : null,
                  }
                })
              "
            />
          </label>
        </div>
      </section>
    </div>
  </aside>
</template>
