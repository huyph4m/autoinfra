<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  usePolling,
  useToasts,
} from '../../../shell'
import { operationsApi } from '../api'
import type {
  EvidenceRecoverView,
  JobStatusView,
  PhaseRecordData,
  QuarantineState,
  RunView,
  TimelineView,
} from '../types'
import {
  CANONICAL_RUN_PHASES,
  RUN_APPROVER_ROLES,
  canApproveRun,
  canEmergencyDisconnect,
  canEmergencyStopRun,
  canLiftQuarantine,
  canRecoverEvidence,
  canStartRun,
  canViewEvidence,
  canViewRuns,
  eligibleRunApproverRoles,
  formatOpsDuration,
  formatOpsTimestamp,
  isPocCharterBoundError,
  runApprovalDisabledReason,
  sanitizeOperationsText,
} from '../utils'

const route = useRoute()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()
const uid = useId()

const approveRoleSelectId = `cr-run-app-role-${uid}`
const directApproveRoleId = `cr-run-dir-role-${uid}`
const directApproveHashId = `cr-run-dir-hash-${uid}`

const runId = computed(() => String(route.params.id ?? ''))

const run = ref<RunView | null>(null)
const timeline = ref<TimelineView | null>(null)
const quarantine = ref<QuarantineState | null>(null)
const activeJob = ref<JobStatusView | null>(null)
const recoverResult = ref<EvidenceRecoverView | null>(null)
const lastRecoverReason = ref('')

const loading = ref(true)
const notFound = ref(false)
const approverOnlyMode = ref(false)
const directManifestHash = ref('')
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)
const recoverError = ref<ApiError | { code: string; message: string } | null>(null)
const pocStartNotice = ref<ApiError | null>(null)
const busyAction = ref<string | null>(null)
const selectedApproveRole = ref('')

const heldApproverRoles = computed(() =>
  auth.activeRoles.value.filter((r) => RUN_APPROVER_ROLES.includes(r)),
)
const mayViewRun = computed(() => canViewRuns(auth))
const mayApproveRun = computed(() => canApproveRun(auth))

const eligibleRoles = computed(() => (run.value ? eligibleRunApproverRoles(auth, run.value) : []))
const approveDisabledReason = computed(() =>
  run.value ? runApprovalDisabledReason(auth, run.value) : null,
)
const mayStart = computed(() => canStartRun(auth))
const mayStop = computed(() => canEmergencyStopRun(auth))
const mayRecover = computed(() => canRecoverEvidence(auth))
const mayDisconnect = computed(() => canEmergencyDisconnect(auth))
const mayLiftQuarantine = computed(() => canLiftQuarantine(auth))
const mayViewEvidence = computed(() => canViewEvidence(auth))

const shouldPoll = computed(() => {
  if (!mayViewRun.value || approverOnlyMode.value || !run.value || notFound.value) return false
  if (activeJob.value && (activeJob.value.status === 'queued' || activeJob.value.status === 'running')) {
    return true
  }
  return run.value.state !== 'closed' && run.value.state !== 'draft'
})

const phaseTimelineRows = computed(() => {
  const byPhase = new Map<string, PhaseRecordData>()
  for (const p of timeline.value?.phases ?? []) {
    byPhase.set(p.phase, p)
  }
  return CANONICAL_RUN_PHASES.map((meta) => {
    const rec = byPhase.get(meta.phase) ?? null
    let status = 'pending'
    if (rec?.executed && rec?.note) status = 'warning'
    else if (rec?.executed) status = 'succeeded'
    else if (rec?.started_at && !rec?.ended_at) status = 'running'
    else if (run.value?.state === 'closed' && !rec?.executed) status = 'skipped'
    return {
      ...meta,
      record: rec,
      status,
    }
  })
})

function syncSelectedApproveRole() {
  if (eligibleRoles.value.length > 0 && !eligibleRoles.value.includes(selectedApproveRole.value)) {
    selectedApproveRole.value = eligibleRoles.value[0]
  } else if (
    eligibleRoles.value.length === 0 &&
    run.value?.approval_required_roles.length &&
    !selectedApproveRole.value
  ) {
    selectedApproveRole.value = run.value.approval_required_roles[0]
  }
}

async function loadQuarantine(reservationId: string) {
  try {
    quarantine.value = await operationsApi.getQuarantineState(reservationId)
  } catch {
    // Caller may not hold range.view on reservation; omit silently
    quarantine.value = null
  }
}

async function loadRunWorkspace(silent = false) {
  if (!runId.value) return
  if (!silent) loading.value = true
  pageError.value = null
  try {
    const [runRes, tlRes] = await Promise.all([
      operationsApi.getRun(runId.value),
      operationsApi.getRunTimeline(runId.value),
    ])
    run.value = runRes
    timeline.value = tlRes
    notFound.value = false
    approverOnlyMode.value = false
    syncSelectedApproveRole()
    await loadQuarantine(runRes.reservation_id)
    if (activeJob.value && (activeJob.value.status === 'queued' || activeJob.value.status === 'running')) {
      try {
        activeJob.value = await operationsApi.getJob(activeJob.value.id)
      } catch {
        /* ignore transient job lookup failure */
      }
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
      approverOnlyMode.value = false
      run.value = null
      timeline.value = null
    } else if (err instanceof ApiError && err.status === 403 && mayApproveRun.value) {
      // Pure approver role (e.g. template_owner / test_owner / network_approver) without run.view
      approverOnlyMode.value = true
      notFound.value = false
      if (typeof route.query.manifestHash === 'string' && !directManifestHash.value) {
        directManifestHash.value = route.query.manifestHash.trim()
      }
      if (
        typeof route.query.role === 'string' &&
        heldApproverRoles.value.includes(route.query.role)
      ) {
        selectedApproveRole.value = route.query.role
      } else if (!selectedApproveRole.value && heldApproverRoles.value.length > 0) {
        selectedApproveRole.value = heldApproverRoles.value[0]
      }
    } else if (err instanceof ApiError) {
      pageError.value = err
    } else {
      pageError.value = { code: 'run_load_failed', message: 'Failed to load run details.' }
    }
  } finally {
    if (!silent) loading.value = false
  }
}

const poller = usePolling({
  fetcher: () => loadRunWorkspace(true),
  intervalMs: 1500,
  immediate: false,
})

watch(
  shouldPoll,
  (live) => {
    if (live) poller.start()
    else poller.stop()
  },
  { immediate: true },
)

async function onCopyManifestHash() {
  if (!run.value) return
  try {
    await navigator.clipboard?.writeText(run.value.manifest_hash)
    toasts.info('Copied manifest SHA-256 hash.')
  } catch {
    toasts.info(run.value.manifest_hash)
  }
}

async function onDirectApproveManifest() {
  const role = selectedApproveRole.value || heldApproverRoles.value[0]
  const hash = directManifestHash.value.trim()
  if (!role || !hash) {
    actionError.value = {
      code: 'manifest_hash_required',
      message: 'Select an approver role and enter the exact sha256:... manifest hash to approve.',
    }
    return
  }
  busyAction.value = 'approve'
  actionError.value = null
  try {
    const updated = await operationsApi.approveRun(runId.value, {
      role,
      manifest_hash: hash,
    })
    run.value = updated
    approverOnlyMode.value = false
    syncSelectedApproveRole()
    toasts.success(
      updated.signed
        ? `Manifest approved as ${role} and cryptographically signed!`
        : `Recorded ${role} approval on manifest.`,
    )
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'approve_failed', message: 'Failed to approve run manifest.' }
  } finally {
    busyAction.value = null
  }
}

async function onApproveManifest() {
  if (!run.value || approveDisabledReason.value) return
  const role = selectedApproveRole.value || eligibleRoles.value[0]
  if (!role) return
  busyAction.value = 'approve'
  actionError.value = null
  try {
    const updated = await operationsApi.approveRun(run.value.id, {
      role,
      manifest_hash: run.value.manifest_hash,
    })
    run.value = updated
    syncSelectedApproveRole()
    toasts.success(
      updated.signed
        ? `Manifest approved as ${role} and cryptographically signed!`
        : `Recorded ${role} approval on manifest.`,
    )
    await loadRunWorkspace(true)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'approve_failed', message: 'Failed to approve run manifest.' }
  } finally {
    busyAction.value = null
  }
}

async function onStartRun(viaPocSession = false) {
  if (!run.value) return
  busyAction.value = 'start'
  actionError.value = null
  pocStartNotice.value = null
  try {
    const job = viaPocSession
      ? await operationsApi.startPocRun(run.value.id)
      : await operationsApi.startRun(run.value.id)
    activeJob.value = job
    if (job.status === 'failed' && job.error) {
      actionError.value = {
        code: job.error.code,
        message: job.error.detail || job.error.title,
      }
    } else {
      toasts.success(`Run ${run.value.id} started (job ${job.id}: ${job.status}).`)
    }
    await loadRunWorkspace(true)
  } catch (err) {
    if (!viaPocSession && isPocCharterBoundError(err)) {
      pocStartNotice.value = err
    } else if (err instanceof ApiError) {
      actionError.value = err
    } else {
      actionError.value = { code: 'run_start_failed', message: 'Failed to start run.' }
    }
  } finally {
    busyAction.value = null
  }
}

async function onEmergencyStop() {
  if (!run.value) return
  const decision = await confirm({
    title: `Emergency Stop Run ${run.value.id}?`,
    message:
      'Synchronous emergency stop immediately halts every attached stimulus engine, records an immutable stop receipt, transitions the run to Stopped, and qualifies evidence as INVALID (never pass/fail).',
    confirmLabel: 'Trigger Emergency Stop',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Emergency stop reason',
    reasonPlaceholder: 'State why this run is being emergency-stopped…',
  })
  if (!decision.confirmed) return

  busyAction.value = 'stop'
  actionError.value = null
  try {
    const stopped = await operationsApi.emergencyStopRun(run.value.id, decision.reason)
    run.value = stopped
    toasts.warning(`Run ${stopped.id} halted synchronously (state: ${stopped.state}).`)
    await loadRunWorkspace(true)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'emergency_stop_failed', message: 'Emergency stop failed.' }
  } finally {
    busyAction.value = null
  }
}

async function executeRecoverEvidence(reason: string) {
  if (!run.value) return
  busyAction.value = 'recover'
  recoverError.value = null
  lastRecoverReason.value = reason
  try {
    const res = await operationsApi.recoverEvidence(run.value.id, reason)
    recoverResult.value = res
    toasts.success(
      `Evidence recovery finished: ${res.recovered.length} recovered, ${res.already_present.length} already present.`,
    )
    await loadRunWorkspace(true)
  } catch (err) {
    recoverError.value =
      err instanceof ApiError
        ? err
        : { code: 'evidence_recover_failed', message: 'Evidence recovery failed.' }
  } finally {
    busyAction.value = null
  }
}

async function onConfirmRecoverEvidence() {
  if (!run.value) return
  const decision = await confirm({
    title: `Recover Evidence Store Artifacts for ${run.value.id}?`,
    message:
      'Re-ingests verified package artifacts that the evidence store refused during this closed run. Recovery restores storage durability only — it never upgrades an INVALID run to valid.',
    confirmLabel: 'Recover Evidence',
    tone: 'primary',
    requireReason: true,
    reasonLabel: 'Audit reason for evidence recovery',
    reasonPlaceholder: 'e.g. Artifact store restored after transient outage…',
  })
  if (!decision.confirmed) return
  await executeRecoverEvidence(decision.reason)
}

async function onRetryRecoverEvidence() {
  if (!lastRecoverReason.value) {
    await onConfirmRecoverEvidence()
    return
  }
  await executeRecoverEvidence(lastRecoverReason.value)
}

async function onEmergencyDisconnect() {
  if (!run.value) return
  const resId = run.value.reservation_id
  const decision = await confirm({
    title: `Emergency Disconnect & Quarantine Reservation ${resId}?`,
    message:
      'Immediately ends all active VPN sessions, revokes every user access grant on this reservation, and places access under quarantine until lifted by a security approver or tenant admin.',
    confirmLabel: 'Disconnect & Quarantine',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Containment reason',
    reasonPlaceholder: 'e.g. Suspected containment breach on lab segment…',
  })
  if (!decision.confirmed) return

  busyAction.value = 'disconnect'
  actionError.value = null
  try {
    const res = await operationsApi.emergencyDisconnect(resId, decision.reason, true)
    quarantine.value = {
      reservation_id: res.reservation_id,
      quarantined: res.quarantined,
      quarantine: res.quarantine,
    }
    toasts.warning(
      `Reservation ${resId} quarantined (${res.revoked_grants.length} grant(s) revoked).`,
    )
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'emergency_disconnect_failed', message: 'Emergency disconnect failed.' }
  } finally {
    busyAction.value = null
  }
}

async function onLiftQuarantine() {
  if (!run.value) return
  const resId = run.value.reservation_id
  const decision = await confirm({
    title: `Lift Access Quarantine on ${resId}?`,
    message:
      'Clears the emergency access quarantine on this reservation. No revoked VPN grant is restored automatically — users must request fresh grants.',
    confirmLabel: 'Lift Quarantine',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Change-control lift reason',
    reasonPlaceholder: 'e.g. Security review completed; segment verified clean…',
  })
  if (!decision.confirmed) return

  busyAction.value = 'lift'
  actionError.value = null
  try {
    const lifted = await operationsApi.liftQuarantine(resId, decision.reason)
    quarantine.value = {
      reservation_id: lifted.reservation_id,
      quarantined: lifted.quarantined,
      quarantine: null,
    }
    toasts.success(`Quarantine lifted on reservation ${resId}.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'quarantine_lift_failed', message: 'Failed to lift quarantine.' }
  } finally {
    busyAction.value = null
  }
}

watch(runId, () => {
  void loadRunWorkspace()
})

onMounted(() => {
  void loadRunWorkspace()
})
</script>

<template>
  <div class="cr-ops-page" data-testid="run-detail-view">
    <div style="margin-bottom: 12px">
      <RouterLink
        to="/operations/runs"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        data-testid="run-back-link"
      >
        <ShellIcon name="chevron-left" :size="15" />
        <span>Back to Evaluation Runs</span>
      </RouterLink>
    </div>

    <LoadingState v-if="loading" label="Loading run manifest and phase timeline…" />

    <EmptyState
      v-else-if="notFound"
      title="Evaluation run not found"
      description="The requested run does not exist or belongs to a tenant/reservation outside your scope."
      data-testid="run-not-found"
    >
      <RouterLink to="/operations/runs" class="cr-btn cr-btn-primary">
        Return to Evaluation Runs
      </RouterLink>
    </EmptyState>

    <ErrorBanner v-else-if="pageError" :error="pageError" retryable @retry="loadRunWorkspace()" />

    <!-- Direct Manifest Pin Approval Gate for approver-only roles without reservation run.view -->
    <section
      v-else-if="approverOnlyMode"
      class="cr-card"
      data-testid="run-approver-only-card"
    >
      <div class="cr-page-header" style="margin-bottom: 12px">
        <div>
          <h1 style="margin: 0" data-testid="run-detail-id">{{ runId }}</h1>
          <p style="margin-top: 6px">
            Manifest Pin Approval Gate — your account holds <code>run.approve</code> without
            reservation <code>run.view</code>. Confirm the exact pinned <code>sha256:...</code>
            manifest hash supplied by the run requester (Safety Invariant 11).
          </p>
        </div>
      </div>

      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        dismissible
        style="margin-bottom: 12px"
        @dismiss="actionError = null"
      />

      <form
        style="display: flex; flex-direction: column; gap: 12px; max-width: 620px"
        @submit.prevent="onDirectApproveManifest"
      >
        <div class="cr-field">
          <label class="cr-field-label" :for="directApproveRoleId">Approver Role</label>
          <select
            :id="directApproveRoleId"
            v-model="selectedApproveRole"
            class="cr-select"
            data-testid="run-approve-role-select"
          >
            <option v-for="r in heldApproverRoles" :key="r" :value="r">{{ r }}</option>
          </select>
        </div>

        <div class="cr-field">
          <label class="cr-field-label" :for="directApproveHashId">
            Pinned Manifest Content Hash (<code>sha256:...</code>)
          </label>
          <input
            :id="directApproveHashId"
            v-model="directManifestHash"
            type="text"
            class="cr-input"
            placeholder="sha256:..."
            data-testid="run-approve-hash-input"
          />
        </div>

        <div>
          <button
            type="submit"
            class="cr-btn cr-btn-primary"
            :disabled="busyAction !== null || !directManifestHash.trim() || !selectedApproveRole"
            data-testid="run-approve-btn"
          >
            {{ busyAction === 'approve' ? 'Signing Approval…' : 'Approve Manifest Hash' }}
          </button>
        </div>
      </form>
    </section>

    <template v-else-if="run">
      <div class="cr-page-header">
        <div>
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h1 style="margin: 0" data-testid="run-detail-id">{{ run.id }}</h1>
            <StatusBadge :status="run.state" data-testid="run-state-badge" />
            <StatusBadge :status="run.safety_class" />
            <StatusBadge
              v-if="run.signed"
              status="approved"
              label="Signed Manifest"
              :dot="false"
            />
            <StatusBadge
              v-else
              status="waiting_for_approval"
              label="Unsigned Draft"
              :dot="false"
            />
            <StatusBadge
              v-if="run.result?.validity"
              :status="run.result.validity"
              :label="`Evidence: ${run.result.validity.toUpperCase()}`"
            />
          </div>
          <p style="margin-top: 6px">
            Test Case:
            <code>{{ run.test_case.test_case_id ?? '—' }}</code>
            <span v-if="run.test_case.variant_id">({{ run.test_case.variant_id }})</span> ·
            Range: <code>{{ run.range_id ?? '—' }}</code> · Reservation:
            <code>{{ run.reservation_id }}</code> · Requested by:
            <code>{{ run.requested_by }}</code>
          </p>
        </div>

        <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center">
          <button
            type="button"
            class="cr-btn"
            data-testid="run-detail-refresh-btn"
            @click="loadRunWorkspace()"
          >
            <ShellIcon name="refresh" :size="15" />
            <span>Refresh</span>
          </button>

          <RouterLink
            v-if="mayViewEvidence && run.state === 'closed'"
            :to="`/operations/evidence/${run.id}`"
            class="cr-btn cr-btn-primary"
            data-testid="run-inspect-evidence-link"
          >
            <ShellIcon name="evidence" :size="15" />
            <span>Inspect Evidence &amp; Scorecard</span>
          </RouterLink>

          <button
            v-if="mayStart && run.state === 'approved'"
            type="button"
            class="cr-btn cr-btn-primary"
            :disabled="busyAction !== null"
            data-testid="run-start-btn"
            @click="onStartRun(false)"
          >
            <ShellIcon name="runs" :size="15" />
            <span>{{ busyAction === 'start' ? 'Starting…' : 'Start Run' }}</span>
          </button>

          <button
            v-if="mayStop && run.state !== 'closed' && !run.stop"
            type="button"
            class="cr-btn cr-btn-danger"
            :disabled="busyAction !== null"
            data-testid="run-emergency-stop-btn"
            @click="onEmergencyStop"
          >
            <ShellIcon name="warning" :size="15" />
            <span>Emergency Stop</span>
          </button>
        </div>
      </div>

      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        dismissible
        style="margin-bottom: 16px"
        @dismiss="actionError = null"
      />

      <!-- Charter-bound start notice if POC run was opened in generic run console -->
      <div
        v-if="pocStartNotice"
        class="cr-banner cr-banner-warning"
        role="alert"
        style="margin-bottom: 16px"
        data-testid="poc-start-guidance"
      >
        <ShellIcon name="warning" :size="18" />
        <div style="flex: 1">
          <code class="cr-error-code">{{ pocStartNotice.code }}</code>
          <span style="margin-left: 8px">{{ pocStartNotice.message }}</span>
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-sm cr-btn-primary"
          data-testid="run-start-via-poc-btn"
          @click="onStartRun(true)"
        >
          Start via POC Session Service
        </button>
      </div>

      <!-- Stop Banner if Emergency Stopped -->
      <div
        v-if="run.stop || timeline?.stop"
        class="cr-banner cr-banner-danger"
        style="margin-bottom: 16px"
        data-testid="run-stopped-banner"
      >
        <ShellIcon name="error" :size="19" />
        <div style="flex: 1">
          <strong>Emergency Stop Recorded</strong>
          (source: <code>{{ (run.stop ?? timeline?.stop)?.source }}</code> · by:
          <code>{{ (run.stop ?? timeline?.stop)?.requested_by }}</code> · at:
          {{ formatOpsTimestamp((run.stop ?? timeline?.stop)?.at) }})
          <div style="margin-top: 4px">
            Reason: <strong>{{ sanitizeOperationsText((run.stop ?? timeline?.stop)?.reason) }}</strong>
            <span v-if="(run.stop ?? timeline?.stop)?.halted_engines?.length">
              · Halted engines: {{ (run.stop ?? timeline?.stop)?.halted_engines?.join(', ') }}
            </span>
          </div>
        </div>
      </div>

      <!-- Top 2-column grid: Signed Manifest & Multi-Role Approval | Emergency & Quarantine Controls -->
      <div class="cr-ops-two-col" style="margin-bottom: 18px">
        <!-- Signed Manifest & Approval Gate -->
        <section class="cr-card" data-testid="run-manifest-card">
          <h2 class="cr-ops-card-h2">Signed Run Manifest &amp; Approval Gate</h2>
          <dl class="cr-ops-kv-grid" style="margin-bottom: 12px">
            <div style="grid-column: 1 / -1">
              <dt>Manifest Content Hash (Approval Binding)</dt>
              <dd style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                <code
                  class="cr-format-tag"
                  style="word-break: break-all"
                  data-testid="run-manifest-hash"
                >
                  {{ run.manifest_hash }}
                </code>
                <button
                  type="button"
                  class="cr-btn cr-btn-sm"
                  data-testid="copy-manifest-hash-btn"
                  @click="onCopyManifestHash"
                >
                  Copy
                </button>
              </dd>
            </div>
            <div>
              <dt>Signature State</dt>
              <dd>{{ run.signed ? 'HMAC-Signed (Immutable)' : 'Unsigned (Awaiting Approvals)' }}</dd>
            </div>
            <div>
              <dt>Missing Approver Roles</dt>
              <dd data-testid="run-missing-roles">
                <span v-if="run.approval_required_roles.length === 0">None — Ready</span>
                <span v-else>{{ run.approval_required_roles.join(', ') }}</span>
              </dd>
            </div>
          </dl>

          <div v-if="run.approvals.length > 0" style="margin-bottom: 12px">
            <strong style="font-size: 12.5px">Recorded Manifest Approvals:</strong>
            <ul class="cr-ops-compact-list" data-testid="run-approvals-list">
              <li v-for="(ap, idx) in run.approvals" :key="idx">
                <code>{{ ap.approver_role ?? ap.role }}</code> by
                <code>{{ ap.approver_id }}</code>
                <span v-if="ap.approved_at">({{ formatOpsTimestamp(ap.approved_at) }})</span>
              </li>
            </ul>
          </div>

          <div
            v-if="run.state === 'draft'"
            class="cr-ops-subcard"
            data-testid="run-approval-panel"
          >
            <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px">
              <div style="flex: 1; min-width: 180px">
                <label class="cr-field-label" :for="approveRoleSelectId">
                  Approve Manifest Hash As Role
                </label>
                <select
                  :id="approveRoleSelectId"
                  v-model="selectedApproveRole"
                  class="cr-select"
                  :disabled="eligibleRoles.length === 0"
                  data-testid="run-approve-role-select"
                >
                  <option
                    v-for="r in eligibleRoles.length > 0 ? eligibleRoles : run.approval_required_roles"
                    :key="r"
                    :value="r"
                  >
                    {{ r }}
                  </option>
                </select>
              </div>
              <button
                type="button"
                class="cr-btn cr-btn-primary"
                :disabled="Boolean(approveDisabledReason) || busyAction !== null"
                data-testid="run-approve-btn"
                @click="onApproveManifest"
              >
                {{ busyAction === 'approve' ? 'Approving…' : 'Approve Manifest' }}
              </button>
            </div>
            <p
              v-if="approveDisabledReason"
              class="cr-field-desc"
              style="margin-top: 8px; color: var(--cr-warning-ink)"
              data-testid="run-approve-disabled-reason"
            >
              {{ approveDisabledReason }}
            </p>
          </div>
        </section>

        <!-- Emergency Containment, Quarantine & Evidence Recovery -->
        <section class="cr-card" data-testid="run-emergency-panel">
          <h2 class="cr-ops-card-h2">Emergency Containment &amp; Recovery</h2>

          <!-- Range Access Quarantine subpanel -->
          <div class="cr-ops-subcard" style="margin-bottom: 12px" data-testid="quarantine-panel">
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap">
              <div>
                <strong style="font-size: 13px">Reservation Access State:</strong>
                <span style="margin-left: 8px">
                  <StatusBadge
                    v-if="quarantine?.quarantined"
                    status="quarantined"
                    label="Quarantined"
                    data-testid="quarantine-status-badge"
                  />
                  <StatusBadge
                    v-else
                    status="active"
                    label="Normal Access"
                    data-testid="quarantine-status-badge"
                  />
                </span>
              </div>
              <div style="display: flex; gap: 6px; flex-wrap: wrap">
                <button
                  v-if="mayDisconnect"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  :disabled="busyAction !== null"
                  data-testid="emergency-disconnect-btn"
                  @click="onEmergencyDisconnect"
                >
                  Emergency Disconnect &amp; Quarantine
                </button>
                <button
                  v-if="mayLiftQuarantine && quarantine?.quarantined"
                  type="button"
                  class="cr-btn cr-btn-sm"
                  :disabled="busyAction !== null"
                  data-testid="quarantine-lift-btn"
                  @click="onLiftQuarantine"
                >
                  Lift Quarantine
                </button>
              </div>
            </div>

            <div
              v-if="quarantine?.quarantined && quarantine.quarantine"
              class="cr-field-desc"
              style="margin-top: 8px"
              data-testid="quarantine-detail"
            >
              Quarantined by <code>{{ quarantine.quarantine.actor }}</code> at
              {{ formatOpsTimestamp(quarantine.quarantine.quarantined_at) }} — Reason:
              <strong>{{ sanitizeOperationsText(quarantine.quarantine.reason) }}</strong>
              <div v-if="!mayLiftQuarantine" style="margin-top: 4px">
                <em>
                  Only a <code>security_approver</code> or <code>tenant_admin</code> may lift an
                  emergency quarantine (never the contained reservation trainer).
                </em>
              </div>
            </div>
          </div>

          <!-- Evidence Store Recovery subpanel -->
          <div class="cr-ops-subcard" data-testid="evidence-recover-panel">
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap">
              <div>
                <strong style="font-size: 13px">Evidence Store Recovery</strong>
                <p class="cr-field-desc" style="margin-top: 2px">
                  Re-ingest unstored package artifacts after an artifact-store outage (closed runs
                  only; preserves <code>invalid</code> qualification).
                </p>
              </div>
              <button
                v-if="mayRecover"
                type="button"
                class="cr-btn cr-btn-sm"
                :disabled="run.state !== 'closed' || busyAction !== null"
                data-testid="evidence-recover-btn"
                @click="onConfirmRecoverEvidence"
              >
                {{ busyAction === 'recover' ? 'Recovering…' : 'Recover Evidence' }}
              </button>
            </div>

            <ErrorBanner
              v-if="recoverError"
              :error="recoverError"
              retryable
              dismissible
              style="margin-top: 10px"
              @retry="onRetryRecoverEvidence"
              @dismiss="recoverError = null"
            />

            <div
              v-if="recoverResult"
              class="cr-field-desc"
              style="margin-top: 8px"
              data-testid="evidence-recover-result"
            >
              Package <code>{{ recoverResult.package_id }}</code>: recovered
              <strong>{{ recoverResult.recovered.length }}</strong> artifact(s), already present
              <strong>{{ recoverResult.already_present.length }}</strong>.
            </div>
          </div>
        </section>
      </div>

      <!-- Synchronized Five-Phase Execution Timeline -->
      <section class="cr-card" style="margin-bottom: 18px" data-testid="run-phase-timeline">
        <h2 class="cr-ops-card-h2">
          Synchronized Phase Timeline (Dry Check → Baseline → Stimulus → Recovery → Cooldown)
        </h2>

        <div class="cr-ops-phase-grid">
          <div
            v-for="(step, idx) in phaseTimelineRows"
            :key="step.phase"
            class="cr-ops-phase-card"
            :data-testid="`phase-step-${step.phase}`"
          >
            <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px">
              <span style="font-weight: 700; font-size: 13px">
                {{ idx + 1 }}. {{ step.label }}
              </span>
              <StatusBadge :status="step.status" :dot="step.status === 'running'" />
            </div>
            <code class="cr-format-tag" style="align-self: flex-start">{{ step.phase }}</code>
            <p class="cr-field-desc">{{ step.description }}</p>
            <div v-if="step.record" style="font-size: 12px; margin-top: auto">
              <div>Planned: <strong>{{ formatOpsDuration(step.record.planned_seconds) }}</strong></div>
              <div v-if="step.record.started_at">
                Started: {{ formatOpsTimestamp(step.record.started_at) }}
              </div>
              <div v-if="step.record.ended_at">
                Ended: {{ formatOpsTimestamp(step.record.ended_at) }}
              </div>
              <div
                v-if="step.record.note"
                style="color: var(--cr-warning-ink); font-weight: 600; margin-top: 3px"
              >
                {{ sanitizeOperationsText(step.record.note) }}
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- Attached Engines, Safety Monitor Triggers, Failures & Transitions -->
      <div class="cr-ops-two-col">
        <section class="cr-card" data-testid="run-monitors-card">
          <h2 class="cr-ops-card-h2">Safety Monitor Triggers &amp; Attached Engines</h2>

          <div v-if="run.engines.length > 0" style="margin-bottom: 14px">
            <strong style="font-size: 12.5px">Attached Stimulus Engines ({{ run.engines.length }}):</strong>
            <div style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
              <div
                v-for="eng in run.engines"
                :key="eng.name"
                class="cr-ops-subcard"
                :data-testid="`run-engine-${eng.name}`"
              >
                <strong>{{ eng.adapter }}</strong> · <code>{{ eng.name }}</code> ({{ eng.input_kind }})
                · Targets: <code>{{ eng.targets.join(', ') }}</code> · Duration:
                {{ formatOpsDuration(eng.duration_seconds) }}
              </div>
            </div>
          </div>

          <div>
            <strong style="font-size: 12.5px">
              Safety Monitor Events ({{ timeline?.monitor_events.length ?? 0 }}):
            </strong>
            <p
              v-if="!timeline?.monitor_events.length"
              class="cr-field-desc"
              style="margin-top: 4px"
            >
              No safety monitor violations (path, target health, telemetry loss, clock/config drift,
              or evidence store) triggered.
            </p>
            <div v-else style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
              <div
                v-for="ev in timeline.monitor_events"
                :key="ev.sequence"
                class="cr-ops-subcard"
                :data-testid="`monitor-event-${ev.sequence}`"
              >
                <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                  <StatusBadge
                    :status="ev.resolved ? 'resolved' : 'warning'"
                    :label="ev.kind"
                    :tone="ev.resolved ? 'info' : 'danger'"
                  />
                  <code class="cr-format-tag">{{ ev.behaviour }}</code>
                  <span class="cr-format-tag">phase: {{ ev.phase }}</span>
                  <span class="cr-field-desc">{{ formatOpsTimestamp(ev.at) }}</span>
                </div>
                <p v-if="ev.detail" style="margin: 4px 0 0; font-size: 12.5px">
                  {{ sanitizeOperationsText(ev.detail) }}
                </p>
              </div>
            </div>
          </div>

          <div v-if="run.failures.length > 0" style="margin-top: 12px">
            <strong style="font-size: 12.5px">Recorded Step Failures:</strong>
            <ul class="cr-ops-compact-list">
              <li v-for="(f, idx) in run.failures" :key="idx">
                <code class="cr-format-tag">{{ f.step }}</code> ·
                <code class="cr-error-code">{{ f.code }}</code>:
                {{ sanitizeOperationsText(f.message) }}
              </li>
            </ul>
          </div>
        </section>

        <section class="cr-card" data-testid="run-transitions-card">
          <h2 class="cr-ops-card-h2">
            State Transition History ({{ timeline?.transitions.length ?? 0 }})
          </h2>
          <p v-if="!timeline?.transitions.length" class="cr-field-desc">
            Run is in initial <code>{{ run.state }}</code> state with no transitions yet.
          </p>
          <div v-else class="cr-table-scroll">
            <table class="cr-table">
              <caption>Run state transition log</caption>
              <thead>
                <tr>
                  <th scope="col">Transition</th>
                  <th scope="col">Actor</th>
                  <th scope="col">Reason</th>
                  <th scope="col">Timestamp</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="(tr, idx) in timeline.transitions"
                  :key="idx"
                  :data-testid="`run-transition-${tr.to_state}`"
                >
                  <td>
                    <span v-if="tr.from_state">
                      <code>{{ tr.from_state }}</code> →
                    </span>
                    <StatusBadge :status="tr.to_state" :dot="false" />
                  </td>
                  <td><code>{{ tr.actor ?? 'system' }}</code></td>
                  <td>{{ sanitizeOperationsText(tr.reason) || '—' }}</td>
                  <td style="font-size: 12px">{{ formatOpsTimestamp(tr.at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.cr-ops-two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
  gap: 16px;
}
.cr-ops-card-h2 {
  font-size: 15.5px;
  font-weight: 700;
  margin: 0 0 12px;
  color: var(--cr-ink);
}
.cr-ops-subcard {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 11px 13px;
}
.cr-ops-kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 8px 14px;
  margin: 0;
}
.cr-ops-kv-grid dt {
  font-size: 11.5px;
  font-weight: 650;
  color: var(--cr-ink-secondary);
}
.cr-ops-kv-grid dd {
  margin: 3px 0 0;
  font-size: 13px;
  color: var(--cr-ink);
}
.cr-ops-compact-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--cr-ink);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-ops-phase-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}
.cr-ops-phase-card {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-field-desc,
.cr-field-label,
label {
  color: var(--cr-ink-secondary);
}
</style>
