<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError, ErrorBanner, LoadingState, SlideDrawer, StatusBadge, useAuth, useToasts } from '../../../shell'
import { scenariosApi } from '../api'
import type {
  CustomNodeDetailView,
  CustomNodeEntryView,
  CustomizationExecutionReportView,
} from '../types'

const props = defineProps<{
  open: boolean
  node: CustomNodeEntryView | null
}>()

const emit = defineEmits<{
  close: []
  updated: []
}>()

const auth = useAuth()
const toasts = useToasts()

const detail = ref<CustomNodeDetailView | null>(null)
const loading = ref(false)
const actionBusy = ref(false)
const simBusy = ref(false)
const simReport = ref<CustomizationExecutionReportView | null>(null)
const drawerError = ref<ApiError | { code: string; message: string } | null>(null)

const currentUserId = computed(() => auth.state.user?.id ?? null)
const canManage = computed(() => auth.hasPermission('definition.manage'))
const canApprove = computed(() => auth.hasPermission('definition.approve'))

const activeNode = computed(() => detail.value ?? props.node)
const customization = computed(() => activeNode.value?.os_customization ?? null)
const fullSpec = computed(() => detail.value?.os_customization_spec ?? null)

const canSubmitThis = computed(
  () => canManage.value && activeNode.value?.status === 'draft' && activeNode.value?.scope === 'tenant',
)
const canApproveThis = computed(
  () =>
    canApprove.value &&
    activeNode.value?.status === 'in_review' &&
    activeNode.value?.author !== currentUserId.value,
)
const isSelfAuthorReview = computed(
  () =>
    canApprove.value &&
    activeNode.value?.status === 'in_review' &&
    activeNode.value?.author === currentUserId.value,
)

async function loadDetail(recordId: string) {
  loading.value = true
  drawerError.value = null
  simReport.value = null
  try {
    detail.value = await scenariosApi.getCustomNode(recordId)
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'load_failed', message: err.message }
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.open, props.node?.id] as const,
  ([isOpen, nodeId]) => {
    if (isOpen && nodeId) {
      void loadDetail(nodeId)
    } else if (!isOpen) {
      detail.value = null
      simReport.value = null
      drawerError.value = null
    }
  },
  { immediate: true },
)

async function onSimulateRun() {
  if (!activeNode.value) return
  simBusy.value = true
  drawerError.value = null
  try {
    simReport.value = await scenariosApi.simulateCustomNode(
      activeNode.value.id,
      `${activeNode.value.definition_id}-sim`,
    )
    toasts.success('Simulated guest OS customization completed.')
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'simulate_failed', message: err.message }
  } finally {
    simBusy.value = false
  }
}

async function onSubmitForReview() {
  if (!activeNode.value) return
  actionBusy.value = true
  drawerError.value = null
  try {
    await scenariosApi.submitDefinition(activeNode.value.id)
    toasts.success(`Submitted ${activeNode.value.display_name} for security review.`)
    await loadDetail(activeNode.value.id)
    emit('updated')
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'submit_failed', message: err.message }
  } finally {
    actionBusy.value = false
  }
}

async function onApprove() {
  if (!activeNode.value) return
  actionBusy.value = true
  drawerError.value = null
  try {
    await scenariosApi.approveDefinition(activeNode.value.id)
    toasts.success(`Approved ${activeNode.value.display_name} — now available in Designer palette.`)
    await loadDetail(activeNode.value.id)
    emit('updated')
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'approve_failed', message: err.message }
  } finally {
    actionBusy.value = false
  }
}

function formatModeLabel(mode: string): string {
  if (mode === 'pre_script') return 'Option 1: Pre-Script'
  if (mode === 'ai_agent') return 'Option 2: AI Agent'
  return 'Base Image Only'
}
</script>

<template>
  <SlideDrawer
    :open="open && activeNode !== null"
    :title="activeNode ? activeNode.display_name : 'Node Details'"
    :subtitle="activeNode ? `${activeNode.definition_id} · v${activeNode.version}` : ''"
    test-id="custom-node-inspector-drawer"
    @close="emit('close')"
  >
    <LoadingState v-if="loading && !detail" label="Loading node details…" />

    <div v-else-if="activeNode" style="display: flex; flex-direction: column; gap: 16px">
      <div style="display: flex; flex-wrap: wrap; gap: 8px">
        <StatusBadge :status="activeNode.status" />
        <StatusBadge
          :status="customization?.mode === 'ai_agent' ? 'info' : customization?.mode === 'pre_script' ? 'approved' : 'pending'"
          :label="formatModeLabel(customization?.mode ?? 'none')"
          :dot="false"
        />
        <StatusBadge status="info" :label="(customization?.os_family ?? 'linux').toUpperCase()" :dot="false" />
        <StatusBadge status="info" :label="activeNode.scope" :dot="false" />
      </div>

      <p style="margin: 0; font-size: 13.5px; color: var(--cr-ink-secondary); line-height: 1.5">
        {{ activeNode.description || 'Reusable node definition.' }}
      </p>

      <ErrorBanner
        v-if="drawerError"
        :error="drawerError"
        dismissible
        @dismiss="drawerError = null"
      />

      <div v-if="isSelfAuthorReview" class="cr-banner cr-banner-warning">
        Two-person approval rule (Invariant 11): another reviewer with <code>definition.approve</code>
        must approve this custom node before it can run in scenarios.
      </div>

      <!-- Resources & Ports -->
      <section class="cr-card" style="padding: 12px 14px">
        <div class="cr-ni-heading">Node Resources &amp; Ports</div>
        <div style="display: flex; flex-wrap: wrap; gap: 14px; font-size: 12.5px; margin-bottom: 8px">
          <span><strong>Kind:</strong> <code>{{ activeNode.kind }}</code></span>
          <span><strong>vCPU:</strong> {{ activeNode.default_resources.vcpu ?? '—' }}</span>
          <span><strong>RAM:</strong> {{ activeNode.default_resources.memory_mb ?? '—' }} MB</span>
          <span><strong>Disk:</strong> {{ activeNode.default_resources.storage_gb ?? '—' }} GB</span>
        </div>
        <div style="display: flex; flex-wrap: wrap; gap: 6px">
          <code v-for="p in activeNode.ports" :key="p.id" class="cr-error-code">
            {{ p.id }} ({{ p.type }})
          </code>
        </div>
      </section>

      <!-- Inside-OS Customization Details -->
      <section class="cr-card" style="padding: 12px 14px" data-testid="cn-inspector-customization">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px">
          <div class="cr-ni-heading" style="margin: 0">Inside-OS Customization Mechanism</div>
          <button
            v-if="customization && customization.mode !== 'none'"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-primary"
            :disabled="simBusy"
            data-testid="cn-simulate-run-btn"
            @click="onSimulateRun"
          >
            {{ simBusy ? 'Simulating VM Boot…' : 'Simulate OS Customization' }}
          </button>
        </div>

        <p v-if="!customization || customization.mode === 'none'" class="cr-field-desc" style="margin: 0">
          This node provisions directly from its base image without guest OS customization scripts or AI
          agent actions.
        </p>

        <!-- Option 1 Details -->
        <div v-else-if="customization.mode === 'pre_script'" style="display: flex; flex-direction: column; gap: 8px">
          <div style="font-size: 12.5px; color: var(--cr-ink-secondary)">
            Runs an approved <code>{{ customization.interpreter }}</code> pre-script inside the
            <code>{{ customization.os_family }}</code> guest OS immediately after VM power-on and before
            the baseline checkpoint snapshot.
          </div>
          <template v-if="fullSpec?.pre_script">
            <div style="display: flex; flex-wrap: wrap; gap: 12px; font-size: 12px; color: var(--cr-ink-muted)">
              <span>Run as: <code>{{ fullSpec.pre_script.run_as || 'default' }}</code></span>
              <span>Timeout: {{ fullSpec.pre_script.timeout_seconds }}s</span>
              <span>Checks: {{ fullSpec.pre_script.verify_checks.length }}</span>
            </div>
            <pre class="cr-ni-code" data-testid="cn-inspector-script">{{ fullSpec.pre_script.script }}</pre>
          </template>
        </div>

        <!-- Option 2 Details -->
        <div v-else-if="customization.mode === 'ai_agent'" style="display: flex; flex-direction: column; gap: 8px">
          <div style="font-size: 12.5px; color: var(--cr-ink-secondary)">
            Uses the AI Agent (<code>{{ customization.model_hint }}</code>) in a bounded
            <strong>observe → plan → apply → verify</strong> loop on VM creation.
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 6px">
            <StatusBadge
              v-for="cap in customization.allowed_capabilities"
              :key="cap"
              status="info"
              :label="cap"
              :dot="false"
            />
          </div>
          <template v-if="fullSpec?.ai_agent">
            <div class="cr-ni-prompt" data-testid="cn-inspector-instruction">
              <strong>User Instruction:</strong> {{ fullSpec.ai_agent.instruction }}
            </div>
            <ol v-if="fullSpec.ai_agent.approved_plan" class="cr-ni-steps">
              <li
                v-for="step in fullSpec.ai_agent.approved_plan.steps"
                :key="step.step_id"
                class="cr-ni-step"
              >
                <div style="display: flex; justify-content: space-between; gap: 8px">
                  <strong>{{ step.order }}. {{ step.title }}</strong>
                  <code>{{ step.capability }}</code>
                </div>
                <pre class="cr-ni-code">{{ step.action_script }}</pre>
                <span style="font-size: 11.5px; color: var(--cr-ink-muted)">
                  Verify: <code>{{ step.verify_check.kind }}({{ step.verify_check.target }})</code>
                </span>
              </li>
            </ol>
          </template>
        </div>
      </section>

      <!-- Live Simulated Execution Report -->
      <section
        v-if="simReport"
        class="cr-card"
        style="padding: 12px 14px"
        data-testid="cn-simulation-report"
      >
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px">
          <div class="cr-ni-heading" style="margin: 0">Simulated VM Execution Report</div>
          <StatusBadge :status="simReport.status" />
        </div>
        <p class="cr-field-desc" style="margin: 0 0 8px">{{ simReport.summary }}</p>

        <div v-if="simReport.ai_turns.length > 0" style="margin-bottom: 10px">
          <div style="font-size: 12px; font-weight: 650; margin-bottom: 4px">AI Agent Loop Turns</div>
          <ol class="cr-ni-steps">
            <li v-for="turn in simReport.ai_turns" :key="`${turn.iteration}-${turn.phase}`" class="cr-ni-step">
              <div style="display: flex; justify-content: space-between; gap: 8px; font-size: 12px">
                <strong>Iter {{ turn.iteration }} · {{ turn.phase.toUpperCase() }}</strong>
                <StatusBadge :status="turn.status" :dot="false" />
              </div>
              <span style="font-size: 12px; color: var(--cr-ink-secondary)">{{ turn.summary }}</span>
            </li>
          </ol>
        </div>

        <ol class="cr-ni-steps">
          <li v-for="st in simReport.steps" :key="st.step_id" class="cr-ni-step">
            <div style="display: flex; justify-content: space-between; gap: 8px; font-size: 12px">
              <strong>{{ st.title }}</strong>
              <StatusBadge :status="st.status" :dot="false" />
            </div>
            <pre v-if="st.stdout" class="cr-ni-code">{{ st.stdout }}</pre>
            <pre v-if="st.stderr" class="cr-ni-code" style="color: var(--cr-danger)">{{ st.stderr }}</pre>
          </li>
        </ol>
      </section>
    </div>

    <template #footer>
      <button type="button" class="cr-btn" @click="emit('close')">Close</button>
      <button
        v-if="canSubmitThis"
        type="button"
        class="cr-btn cr-btn-primary"
        :disabled="actionBusy"
        data-testid="cn-submit-review-btn"
        @click="onSubmitForReview"
      >
        {{ actionBusy ? 'Submitting…' : 'Submit for Review' }}
      </button>
      <button
        v-if="canApproveThis"
        type="button"
        class="cr-btn cr-btn-primary"
        :disabled="actionBusy"
        data-testid="cn-approve-btn"
        @click="onApprove"
      >
        {{ actionBusy ? 'Approving…' : 'Approve Custom Node' }}
      </button>
    </template>
  </SlideDrawer>
</template>

<style scoped>
.cr-ni-heading {
  font-size: 13px;
  font-weight: 700;
  margin-bottom: 8px;
}
.cr-ni-prompt {
  font-size: 12.5px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  line-height: 1.5;
}
.cr-ni-code {
  margin: 0;
  padding: 8px 10px;
  border-radius: 6px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-family: var(--cr-mono);
  font-size: 11.5px;
  overflow-x: auto;
  white-space: pre-wrap;
}
.cr-ni-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cr-ni-step {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
