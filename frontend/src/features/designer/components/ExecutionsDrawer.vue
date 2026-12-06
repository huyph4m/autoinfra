<script setup lang="ts">
import { computed, useId } from 'vue'
import { EmptyState, SlideDrawer, StatusBadge } from '../../../shell'
import { formatDurationSeconds, nodeOfTarget } from '../model/execution'
import { useDesigner } from '../state/designer'
import Icon from './Icon.vue'

const d = useDesigner()
const uid = useId()
const filterSelectId = `dsg-exec-filter-${uid}`

const KIND_LABELS: Record<string, string> = {
  provision: 'Launch / Provision',
  suspend: 'Suspend',
  resume: 'Resume',
  extend: 'Extend window',
  reset: 'Reset to checkpoint',
  redeploy: 'Redeploy node',
  teardown: 'Tear down',
  force_cleanup: 'Force clean-up',
}

const detail = computed(() => d.selectedExecutionDetail)
const knownNodeIds = computed(() => new Set(d.topoNodes.map((n) => n.id)))

function formatKind(kind: string): string {
  return KIND_LABELS[kind] ?? kind.replace(/_/g, ' ')
}

function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '—'
  const ms = Date.parse(iso)
  if (!Number.isFinite(ms)) return iso
  return new Date(ms).toLocaleString(undefined, {
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

async function triggerNodeRedeployFromDrawer(instanceId: string, nodeId: string) {
  if (d.activeInstanceId !== instanceId) {
    await d.selectInstance(instanceId)
  }
  if (d.nodeOverlays[nodeId]?.canRedeploy) {
    d.promptLifecycleConfirm('redeploy', nodeId)
  }
}

async function triggerInstanceActionFromDrawer(
  instanceId: string,
  kind: 'reset' | 'teardown' | 'force_cleanup',
) {
  if (d.activeInstanceId !== instanceId) {
    await d.selectInstance(instanceId)
  }
  d.promptLifecycleConfirm(kind)
}

function targetNodeForFailedStep(stepId: string): string | null {
  const fs = detail.value?.steps.find((s) => s.step_id === stepId)
  if (!fs) return null
  return nodeOfTarget(fs.target, knownNodeIds.value)
}
</script>

<template>
  <SlideDrawer
    :open="d.executionsOpen"
    title="Scenario Executions"
    subtitle="Past launches, day-two operations, teardowns, step timelines, and compensation receipts"
    test-id="executions-drawer"
    @close="d.toggleExecutions(false)"
  >
    <div class="exec-drawer-body">
      <div class="exec-toolbar">
        <div class="exec-filter-wrap">
          <label :for="filterSelectId" class="cr-field-label" style="margin: 0">Instance</label>
          <select
            :id="filterSelectId"
            v-model="d.executionsInstanceFilter"
            class="cr-select"
            style="min-width: 190px; padding: 5px 10px; font-size: 12.5px"
            data-testid="executions-instance-filter"
          >
            <option value="all">All scenario instances ({{ d.scenarioInstances.length }})</option>
            <option v-for="inst in d.scenarioInstances" :key="inst.id" :value="inst.id">
              {{ inst.title }} ({{ inst.id }} · {{ inst.state }})
            </option>
          </select>
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="executions-refresh"
          @click="d.refreshLive()"
        >
          <Icon name="refresh" :size="14" /> Refresh
        </button>
      </div>

      <EmptyState
        v-if="d.filteredScenarioExecutions.length === 0"
        title="No executions recorded yet"
        description="Launch an approved revision of this scenario from the canvas to record live provisioning steps and operations."
        data-testid="executions-empty"
      />

      <template v-else>
        <ul class="exec-list" aria-label="Execution history" data-testid="executions-list">
          <li
            v-for="rec in d.filteredScenarioExecutions"
            :key="rec.key"
            class="exec-list-li"
          >
            <button
              type="button"
              class="exec-list-item"
              :class="{ active: d.selectedExecutionRecord?.key === rec.key }"
              :data-testid="`execution-item-${rec.execution.id}`"
              :data-execution-kind="rec.execution.kind"
              @click="d.selectExecution(rec.key)"
            >
              <div class="exec-item-top">
                <strong>{{ formatKind(rec.execution.kind) }}</strong>
                <StatusBadge :status="rec.execution.status" />
              </div>
              <div class="exec-item-meta">
                <span>{{ rec.instanceTitle }} ({{ rec.instanceId }})</span>
                <span>· {{ formatWhen(rec.execution.started_at) }}</span>
                <span :data-testid="`execution-duration-${rec.execution.id}`">
                  · {{ formatDurationSeconds(rec.execution.duration_seconds) }}
                </span>
              </div>
              <div class="exec-item-sub">
                <span>Actor: {{ rec.execution.actor }}</span>
                <span>{{ rec.execution.steps }} step(s)</span>
                <code v-if="rec.execution.error_code" class="exec-err-code">
                  {{ rec.execution.error_code }}
                </code>
              </div>
            </button>
          </li>
        </ul>

        <section
          v-if="detail"
          class="exec-detail-panel"
          aria-label="Selected execution details"
          data-testid="execution-detail"
        >
          <header class="exec-detail-head">
            <div>
              <h3 style="margin: 0; font-size: 14px">
                {{ formatKind(detail.record.execution.kind) }}
                <code class="instance-exec-id">{{ detail.record.execution.id }}</code>
              </h3>
              <p class="cr-field-desc" style="margin: 2px 0 0">
                Instance {{ detail.record.instanceTitle }} ({{ detail.record.instanceId }} ·
                {{ detail.record.instanceState }}) · Duration
                <strong>{{ formatDurationSeconds(detail.record.execution.duration_seconds) }}</strong>
              </p>
            </div>
            <button
              v-if="d.activeInstanceId !== detail.record.instanceId"
              type="button"
              class="cr-btn cr-btn-sm"
              data-testid="execution-focus-instance"
              @click="d.selectInstance(detail.record.instanceId)"
            >
              Show on canvas
            </button>
          </header>

          <!-- Safe Parameters -->
          <div
            v-if="Object.keys(detail.safeParameters).length > 0"
            class="exec-section"
            data-testid="execution-parameters"
          >
            <h4>Parameters</h4>
            <dl class="exec-kv-grid">
              <template v-for="(val, key) in detail.safeParameters" :key="key">
                <dt>{{ key }}</dt>
                <dd><code>{{ val }}</code></dd>
              </template>
            </dl>
          </div>

          <!-- Per-node States -->
          <div class="exec-section" data-testid="execution-nodes">
            <h4>Per-node step states</h4>
            <div class="exec-node-grid">
              <div
                v-for="ns in detail.nodes"
                :key="ns.node"
                class="exec-node-row"
                :data-testid="`execution-node-${ns.node}`"
              >
                <div>
                  <strong>{{ ns.node }}</strong>
                  <span class="exec-node-counts">
                    ({{ ns.succeeded }}/{{ ns.steps }} succeeded<template v-if="ns.failed > 0">, {{ ns.failed }} failed</template>)
                  </span>
                </div>
                <div style="display: flex; align-items: center; gap: 6px">
                  <StatusBadge :status="ns.state" />
                  <button
                    v-if="
                      ns.state === 'failed' &&
                      detail.record.instanceState !== 'archived' &&
                      (d.activeInstanceId !== detail.record.instanceId ||
                        d.nodeOverlays[ns.node]?.canRedeploy)
                    "
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-danger"
                    :data-testid="`execution-redeploy-${ns.node}`"
                    @click="triggerNodeRedeployFromDrawer(detail.record.instanceId, ns.node)"
                  >
                    Redeploy
                  </button>
                </div>
              </div>
            </div>
          </div>

          <!-- Compensation & Reconciliation Summary -->
          <div class="exec-section" data-testid="execution-compensation">
            <div class="exec-subhead">
              <h4>Compensation &amp; reconciliation</h4>
              <StatusBadge :status="detail.compensation.workflowStatus" />
            </div>
            <p class="exec-comp-headline" data-testid="execution-compensation-headline">
              {{ detail.compensation.headline }}
            </p>
            <ul v-if="detail.compensation.compensatedSteps.length > 0" class="exec-bullet-list">
              <li v-for="cs in detail.compensation.compensatedSteps" :key="cs.step_id">
                Rolled back <code>{{ cs.step_id }}</code> ({{ cs.operation }}<template v-if="cs.target"> · {{ cs.target }}</template>)
              </li>
            </ul>
            <ul v-if="detail.compensation.failedCompensations.length > 0" class="exec-bullet-list is-danger">
              <li v-for="fc in detail.compensation.failedCompensations" :key="fc.step_id">
                Compensation failed on <code>{{ fc.step_id }}</code> ({{ fc.operation }})
                <code v-if="fc.error_code">[{{ fc.error_code }}]</code>
              </li>
            </ul>
            <div
              v-if="detail.compensation.residualResources.length > 0"
              class="exec-residual-box"
              data-testid="execution-residual-resources"
            >
              <strong>Residual resources:</strong>
              <code>{{ detail.compensation.residualResources.join(', ') }}</code>
            </div>
            <p v-if="detail.compensation.alreadyAbsent.length > 0" class="cr-field-desc" style="margin: 4px 0 0">
              Already absent during teardown: {{ detail.compensation.alreadyAbsent.length }} item(s).
            </p>
          </div>

          <!-- Operator Actions for Failed Steps -->
          <div
            v-if="detail.operatorActions.length > 0"
            class="exec-section"
            data-testid="execution-operator-actions"
          >
            <h4>Operator actions</h4>
            <div
              v-for="(act, idx) in detail.operatorActions"
              :key="`${act.step_id}-${idx}`"
              class="exec-op-action-card"
              :data-testid="`operator-action-${idx}`"
            >
              <div class="exec-item-top">
                <strong>{{ act.operation }} (<code>{{ act.step_id }}</code>)</strong>
                <code class="exec-err-code">{{ act.code }}</code>
              </div>
              <p style="margin: 4px 0 8px; font-size: 12.5px">{{ act.detail }}</p>
              <div v-if="act.resource_ids && act.resource_ids.length > 0" class="cr-field-desc" style="margin-bottom: 8px">
                Resources: <code>{{ act.resource_ids.join(', ') }}</code>
              </div>
              <div
                v-if="detail.record.instanceState !== 'archived'"
                class="exec-op-buttons"
              >
                <button
                  v-if="targetNodeForFailedStep(act.step_id)"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-primary"
                  :data-testid="`operator-redeploy-${targetNodeForFailedStep(act.step_id)}`"
                  @click="
                    triggerNodeRedeployFromDrawer(
                      detail.record.instanceId,
                      targetNodeForFailedStep(act.step_id)!,
                    )
                  "
                >
                  Redeploy {{ targetNodeForFailedStep(act.step_id) }}
                </button>
                <button
                  v-if="d.instanceActions.reset.enabled"
                  type="button"
                  class="cr-btn cr-btn-sm"
                  data-testid="operator-reset-instance"
                  @click="triggerInstanceActionFromDrawer(detail.record.instanceId, 'reset')"
                >
                  Reset instance
                </button>
                <button
                  v-if="d.instanceActions.teardown.enabled"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  data-testid="operator-teardown-instance"
                  @click="triggerInstanceActionFromDrawer(detail.record.instanceId, 'teardown')"
                >
                  Tear down
                </button>
                <button
                  v-if="d.instanceActions.forceCleanup.enabled"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  data-testid="operator-force-cleanup"
                  @click="triggerInstanceActionFromDrawer(detail.record.instanceId, 'force_cleanup')"
                >
                  Force clean-up
                </button>
              </div>
            </div>
          </div>

          <!-- Step Timeline -->
          <div v-if="detail.steps.length > 0" class="exec-section" data-testid="execution-steps">
            <h4>Step timeline ({{ detail.steps.length }})</h4>
            <table class="exec-steps-table">
              <thead>
                <tr>
                  <th scope="col">Step</th>
                  <th scope="col">Operation</th>
                  <th scope="col">Target</th>
                  <th scope="col">Status</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="step in detail.steps" :key="step.step_id" :data-testid="`execution-step-${step.step_id}`">
                  <td><code>{{ step.step_id }}</code></td>
                  <td>{{ step.operation }}</td>
                  <td><code>{{ step.target ?? '—' }}</code></td>
                  <td>
                    <StatusBadge :status="step.status" />
                    <code v-if="step.error_code" class="exec-err-code" style="margin-left: 4px">
                      {{ step.error_code }}
                    </code>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </div>
  </SlideDrawer>
</template>
