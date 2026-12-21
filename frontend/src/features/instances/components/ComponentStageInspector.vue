<script setup lang="ts">
import { computed } from 'vue'
import { SlideDrawer, StatusBadge } from '../../../shell'
import type {
  AccessView,
  ComponentStatusView,
  InstanceCustomizationsResponse,
  StepView,
} from '../types'
import {
  formatComponentKindLabel,
  formatDurationSeconds,
  formatInstanceTimestamp,
  formatStageLabel,
} from '../utils'

const props = withDefaults(
  defineProps<{
    open: boolean
    component: ComponentStatusView | null
    timeline: StepView[]
    accessDetails?: AccessView | null
    customizationReport?: InstanceCustomizationsResponse['items'][number] | null
    canRedeploy?: boolean
    opBusy?: boolean
    availableComponentIds?: string[]
  }>(),
  {
    accessDetails: null,
    customizationReport: null,
    canRedeploy: false,
    opBusy: false,
    availableComponentIds: () => [],
  },
)

const emit = defineEmits<{
  close: []
  'select-component': [componentId: string]
  redeploy: [nodeId: string]
  copy: [label: string, value: string]
}>()

const componentSteps = computed<StepView[]>(() => {
  const comp = props.component
  if (!comp) return []
  const byId = new Set(comp.step_ids)
  if (byId.size > 0) {
    return props.timeline.filter((s) => byId.has(s.step_id))
  }
  return props.timeline.filter(
    (s) =>
      s.component_id === comp.id ||
      s.target === comp.id ||
      (s.target !== null && s.target.startsWith(`${comp.id}:`)),
  )
})

const stepsByStage = computed<Map<string, StepView[]>>(() => {
  const map = new Map<string, StepView[]>()
  for (const step of componentSteps.value) {
    const list = map.get(step.stage) ?? []
    list.push(step)
    map.set(step.stage, list)
  }
  return map
})

const matchingAddresses = computed(() => {
  const comp = props.component
  if (!comp || !props.accessDetails) return []
  return props.accessDetails.addresses.filter(
    (addr) => addr.purpose === comp.id || addr.purpose.startsWith(`${comp.id}:`),
  )
})

const matchingConsole = computed(() => {
  const comp = props.component
  if (!comp || !props.accessDetails) return null
  return props.accessDetails.consoles.find((c) => c.node === comp.id) ?? null
})

const selectablePeers = computed(() => {
  const comp = props.component
  if (!comp) return []
  const avail = new Set(props.availableComponentIds)
  return comp.connected_to.map((peer) => ({
    id: peer,
    clickable: avail.has(peer),
  }))
})

const drawerSubtitle = computed(() => {
  const comp = props.component
  if (!comp) return ''
  const parts = [formatComponentKindLabel(comp.kind)]
  if (comp.node_type) parts.push(comp.node_type)
  if (comp.role) parts.push(comp.role)
  if (comp.plane) parts.push(`plane: ${comp.plane}`)
  return parts.join(' · ')
})
</script>

<template>
  <SlideDrawer
    :open="open && component !== null"
    :title="component ? component.name : 'Component Details'"
    :subtitle="drawerSubtitle"
    test-id="component-stage-drawer"
    @close="emit('close')"
  >
    <div v-if="component" class="cr-comp-inspector">
      <!-- Top State & Progress Summary -->
      <section class="cr-inspector-block" aria-label="Component provisioning summary">
        <div class="cr-inspector-head">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <code class="cr-comp-id">{{ component.id }}</code>
            <StatusBadge
              :status="component.state"
              data-testid="inspector-component-state"
            />
          </div>
          <span class="cr-mono-meta">
            {{ component.succeeded }} / {{ component.steps }} steps ({{ component.progress_percent }}%)
          </span>
        </div>

        <div
          class="cr-inspector-progress-track"
          role="progressbar"
          :aria-label="`${component.name} provisioning progress`"
          :aria-valuenow="component.progress_percent"
          aria-valuemin="0"
          aria-valuemax="100"
        >
          <div
            class="cr-inspector-progress-fill"
            :class="`is-${component.state}`"
            :style="{ width: `${component.progress_percent}%` }"
          />
        </div>

        <dl class="cr-meta-grid">
          <div>
            <dt>Current Stage</dt>
            <dd data-testid="inspector-current-stage">
              {{ formatStageLabel(component.current_stage) }}
            </dd>
          </div>
          <div>
            <dt>Active / Last Operation</dt>
            <dd>
              <code v-if="component.current_operation">{{ component.current_operation }}</code>
              <span v-else>—</span>
            </dd>
          </div>
          <div>
            <dt>Duration</dt>
            <dd>{{ formatDurationSeconds(component.duration_seconds) }}</dd>
          </div>
          <div v-if="component.image">
            <dt>Image / Component</dt>
            <dd><code>{{ component.image }}</code></dd>
          </div>
          <div v-if="component.definition_id">
            <dt>Pinned Definition</dt>
            <dd>
              <code>{{ component.definition_id }}@{{ component.definition_version ?? 'latest' }}</code>
            </dd>
          </div>
          <div v-if="component.started_at">
            <dt>Started</dt>
            <dd>{{ formatInstanceTimestamp(component.started_at) }}</dd>
          </div>
          <div v-if="component.updated_at">
            <dt>Last Updated</dt>
            <dd>{{ formatInstanceTimestamp(component.updated_at) }}</dd>
          </div>
        </dl>

        <div
          v-if="component.error_code || component.operator_action"
          class="cr-banner cr-banner-danger"
          style="margin-top: 10px"
          data-testid="inspector-error-banner"
        >
          <div>
            <strong v-if="component.error_code">Error: <code>{{ component.error_code }}</code></strong>
            <div v-if="component.operator_action" style="margin-top: 4px">
              Operator action: {{ component.operator_action }}
            </div>
          </div>
        </div>
      </section>

      <!-- Connected Neighbors -->
      <section
        v-if="selectablePeers.length > 0"
        class="cr-inspector-block"
        aria-label="Connected topology components"
      >
        <h3 class="cr-inspector-title">Connected Topology Peers</h3>
        <div style="display: flex; flex-wrap: wrap; gap: 6px">
          <template v-for="peer in selectablePeers" :key="peer.id">
            <button
              v-if="peer.clickable"
              type="button"
              class="cr-peer-chip"
              :data-testid="`inspector-peer-${peer.id}`"
              @click="emit('select-component', peer.id)"
            >
              <code>{{ peer.id }}</code>
            </button>
            <span v-else class="cr-peer-chip is-static">
              <code>{{ peer.id }}</code>
            </span>
          </template>
        </div>
      </section>

      <!-- Ordered Per-Stage Breakdown -->
      <section
        class="cr-inspector-block"
        aria-label="Component stage breakdown"
        data-testid="component-stages-list"
      >
        <h3 class="cr-inspector-title">Stage-by-Stage Progression</h3>
        <p v-if="component.stages.length === 0" class="cr-field-desc">
          No workflow stages have been scheduled for this component yet.
        </p>
        <ol v-else class="cr-stage-cards">
          <li
            v-for="st in component.stages"
            :key="st.stage"
            class="cr-stage-detail-card"
            :class="`is-${st.status}`"
            :data-testid="`inspector-stage-${st.stage}`"
          >
            <div class="cr-stage-detail-head">
              <div style="display: flex; align-items: center; gap: 8px">
                <span class="cr-stage-num">{{ st.order }}</span>
                <strong style="font-size: 13px">{{ formatStageLabel(st.stage) }}</strong>
                <code style="font-size: 11px; color: var(--cr-ink-muted)">{{ st.stage }}</code>
              </div>
              <div style="display: flex; align-items: center; gap: 8px">
                <span class="cr-mono-meta">
                  {{ st.succeeded }}/{{ st.steps }}
                  <template v-if="st.duration_seconds !== null">
                    · {{ formatDurationSeconds(st.duration_seconds) }}
                  </template>
                </span>
                <StatusBadge :status="st.status" />
              </div>
            </div>

            <div class="cr-stage-steps">
              <div
                v-for="step in stepsByStage.get(st.stage) ?? []"
                :key="step.step_id"
                class="cr-step-row"
                :data-testid="`component-step-${step.step_id}`"
              >
                <div class="cr-step-main">
                  <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
                    <code class="cr-step-op">{{ step.operation }}</code>
                    <span v-if="step.family" class="cr-step-family">{{ step.family }}</span>
                  </div>
                  <div class="cr-step-sub">
                    <span>Target: <code>{{ step.target ?? '—' }}</code></span>
                    <span>Attempts: {{ step.attempts }}</span>
                    <span v-if="step.duration_seconds !== null && step.duration_seconds !== undefined">
                      Duration: {{ formatDurationSeconds(step.duration_seconds) }}
                    </span>
                    <span v-if="step.started_at">
                      Started: {{ formatInstanceTimestamp(step.started_at) }}
                    </span>
                  </div>
                  <div v-if="step.error_code || step.operator_action" class="cr-step-err">
                    <code v-if="step.error_code" class="cr-error-code">{{ step.error_code }}</code>
                    <span v-if="step.operator_action">{{ step.operator_action }}</span>
                  </div>
                </div>
                <StatusBadge :status="step.status" />
              </div>
            </div>
          </li>
        </ol>
      </section>

      <!-- In-OS Customization Execution Report (Option 1 Pre-Script / Option 2 AI Agent) -->
      <section
        v-if="customizationReport"
        class="cr-inspector-block"
        aria-label="In-OS customization execution"
        data-testid="inspector-os-customization"
      >
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px">
          <h3 class="cr-inspector-title" style="margin: 0">
            In-OS Customization ({{ customizationReport.mode === 'ai_agent' ? 'Option 2: AI Agent' : 'Option 1: Pre-Script' }})
          </h3>
          <StatusBadge :status="customizationReport.status" />
        </div>
        <p style="margin: 0 0 8px; font-size: 12.5px; color: var(--cr-ink-secondary)">
          {{ customizationReport.summary }}
        </p>
        <div style="display: flex; flex-wrap: wrap; gap: 10px; font-size: 11.5px; color: var(--cr-ink-muted); margin-bottom: 8px">
          <span>OS: <code>{{ customizationReport.os_family }}</code></span>
          <span>Transport: <code>{{ customizationReport.transport }}</code></span>
          <span v-if="customizationReport.interpreter">Interpreter: <code>{{ customizationReport.interpreter }}</code></span>
          <span v-if="customizationReport.ai_model">Agent: <code>{{ customizationReport.ai_model }}</code></span>
          <span>Duration: {{ customizationReport.duration_ms }} ms</span>
        </div>

        <div v-if="customizationReport.ai_turns.length > 0" style="margin-bottom: 8px">
          <div style="font-size: 11.5px; font-weight: 650; margin-bottom: 4px">AI Agent Turns</div>
          <div class="cr-stage-steps">
            <div
              v-for="turn in customizationReport.ai_turns"
              :key="`${turn.iteration}-${turn.phase}`"
              class="cr-step-row"
            >
              <div class="cr-step-main">
                <strong style="font-size: 12px">Iter {{ turn.iteration }} · {{ turn.phase.toUpperCase() }}</strong>
                <span style="font-size: 12px; color: var(--cr-ink-secondary)">{{ turn.summary }}</span>
              </div>
              <StatusBadge :status="turn.status" :dot="false" />
            </div>
          </div>
        </div>

        <div class="cr-stage-steps">
          <div
            v-for="cs in customizationReport.steps"
            :key="cs.step_id"
            class="cr-step-row"
          >
            <div class="cr-step-main">
              <strong style="font-size: 12px">{{ cs.title }}</strong>
              <pre
                v-if="cs.stdout"
                style="margin: 4px 0 0; font-size: 11px; white-space: pre-wrap; font-family: var(--cr-mono); color: var(--cr-ink-secondary)"
              >{{ cs.stdout }}</pre>
              <pre
                v-if="cs.stderr"
                style="margin: 4px 0 0; font-size: 11px; white-space: pre-wrap; font-family: var(--cr-mono); color: var(--cr-danger)"
              >{{ cs.stderr }}</pre>
            </div>
            <StatusBadge :status="cs.status" :dot="false" />
          </div>
        </div>
      </section>

      <!-- Live Addresses & Console for Nodes -->
      <section
        v-if="matchingAddresses.length > 0 || matchingConsole"
        class="cr-inspector-block"
        aria-label="Component network addresses and console"
      >
        <h3 class="cr-inspector-title">Allocated Addresses &amp; Console</h3>
        <div class="cr-addr-list">
          <div
            v-for="(addr, idx) in matchingAddresses"
            :key="`${addr.purpose}-${addr.value}-${idx}`"
            class="cr-addr-row"
          >
            <div>
              <code style="font-weight: 650">{{ addr.value }}</code>
              <span style="margin-left: 6px; font-size: 12px; color: var(--cr-ink-muted)">
                {{ addr.kind }}{{ addr.plane ? ` · ${addr.plane}` : '' }}
              </span>
            </div>
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              @click="emit('copy', addr.purpose, addr.value)"
            >
              Copy
            </button>
          </div>
          <div v-if="matchingConsole" class="cr-addr-row">
            <div>
              <span style="font-size: 12px; color: var(--cr-ink-muted); margin-right: 6px">Console:</span>
              <code>{{ matchingConsole.reference }}</code>
            </div>
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              @click="emit('copy', `${matchingConsole.node} console`, matchingConsole.reference)"
            >
              Copy
            </button>
          </div>
        </div>
      </section>
    </div>

    <template #footer>
      <button type="button" class="cr-btn" @click="emit('close')">Close</button>
      <button
        v-if="component && component.kind === 'node' && canRedeploy"
        type="button"
        class="cr-btn"
        :class="component.state === 'failed' ? 'cr-btn-danger' : 'cr-btn-primary'"
        :disabled="opBusy"
        data-testid="inspector-redeploy-btn"
        @click="emit('redeploy', component.id)"
      >
        {{ component.state === 'failed' ? 'Redeploy Failed Node' : 'Redeploy Node' }}
      </button>
    </template>
  </SlideDrawer>
</template>

<style scoped>
.cr-comp-inspector {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.cr-inspector-block {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
.cr-inspector-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}
.cr-comp-id {
  font-size: 13px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-mono-meta {
  font-family: var(--cr-mono);
  font-size: 11.5px;
  color: var(--cr-ink-secondary);
}
.cr-inspector-title {
  margin: 0 0 10px;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-inspector-progress-track {
  width: 100%;
  height: 7px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  overflow: hidden;
  border: 1px solid var(--cr-border);
  margin-bottom: 12px;
}
.cr-inspector-progress-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.2s ease;
}
.cr-inspector-progress-fill.is-succeeded {
  background: var(--cr-success-ink);
}
.cr-inspector-progress-fill.is-running {
  background: var(--cr-info-ink);
}
.cr-inspector-progress-fill.is-failed {
  background: var(--cr-danger-ink);
}
.cr-inspector-progress-fill.is-pending {
  background: var(--cr-neutral-ink);
}
.cr-meta-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  gap: 8px 12px;
  margin: 0;
}
.cr-meta-grid dt {
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  color: var(--cr-ink-muted);
  margin-bottom: 2px;
}
.cr-meta-grid dd {
  margin: 0;
  font-size: 12.5px;
  color: var(--cr-ink);
  word-break: break-word;
}
.cr-peer-chip {
  padding: 4px 8px;
  border-radius: 6px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  color: var(--cr-ink);
  font-size: 12px;
  cursor: pointer;
}
.cr-peer-chip:hover:not(.is-static) {
  border-color: var(--cr-primary);
  background: var(--cr-surface-hover);
}
.cr-peer-chip:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
.cr-peer-chip.is-static {
  cursor: default;
}
.cr-stage-cards {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.cr-stage-detail-card {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cr-stage-detail-card.is-succeeded {
  border-left: 3px solid var(--cr-success-ink);
}
.cr-stage-detail-card.is-running {
  border-left: 3px solid var(--cr-info-ink);
}
.cr-stage-detail-card.is-failed {
  border-left: 3px solid var(--cr-danger-ink);
}
.cr-stage-detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.cr-stage-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  font-family: var(--cr-mono);
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}
.cr-stage-steps {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-step-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
.cr-step-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}
.cr-step-op {
  font-size: 12px;
  font-weight: 650;
  color: var(--cr-ink);
}
.cr-step-family {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
.cr-step-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  font-size: 11.5px;
  color: var(--cr-ink-secondary);
}
.cr-step-err {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--cr-danger-ink);
}
.cr-addr-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-addr-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  font-size: 12.5px;
}
</style>
