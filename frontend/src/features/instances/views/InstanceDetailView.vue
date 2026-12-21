<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  createIdempotencyKey,
  useAuth,
  useConfirm,
  useLiveStream,
  useToasts,
} from '../../../shell'
import { downloadTextFile, toDatetimeLocalValue } from '../../scenarios/utils'
import { instancesApi } from '../api'
import ComponentStageInspector from '../components/ComponentStageInspector.vue'
import ExpiryCountdownBadge from '../components/ExpiryCountdownBadge.vue'
import ProvisioningStagePipeline from '../components/ProvisioningStagePipeline.vue'
import {
  type AccessView,
  type ComponentStatusView,
  type ExecutionView,
  type GrantView,
  INSTANCE_STREAM_EVENT_TYPES,
  type InstanceCustomizationsResponse,
  type InstanceEventView,
  type InstanceStatusView,
  type InstanceView,
  type RenderedConfigView,
  type StageProgressView,
  type StepView,
} from '../types'
import {
  type ComponentFilterKind,
  DEFAULT_EXPIRY_WARNING_MINUTES,
  assertSafeVpnConfig,
  canDownloadVpnConfig,
  canExtendInstance,
  canForceCleanupInstance,
  canManageInstanceSharing,
  canOperateRangeState,
  canRequestVpnGrant,
  canRevokeVpnGrant,
  canTeardownInstance,
  computeOverallProgress,
  filterComponents,
  filterTimelineSteps,
  formatComponentKindLabel,
  formatDurationSeconds,
  formatInstanceTimestamp,
  formatStageLabel,
  preferredVpnRequesterRole,
  resolveDisplayedComponents,
  sanitizeCredentialRef,
} from '../utils'

const route = useRoute()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const uid = useId()
const extendEndId = `cr-ins-ext-end-${uid}`
const vpnProtocolId = `cr-ins-vpn-proto-${uid}`
const vpnTargetId = `cr-ins-vpn-tgt-${uid}`
const shareUserId = `cr-ins-share-usr-${uid}`
const vpnConfigTextId = `cr-ins-vpn-cfg-${uid}`
const thresholdId = `cr-ins-det-thresh-${uid}`
const tlCompFilterId = `cr-ins-tl-comp-${uid}`
const tlStageFilterId = `cr-ins-tl-stage-${uid}`
const tlStatusFilterId = `cr-ins-tl-status-${uid}`

const instance = ref<InstanceView | null>(null)
const statusView = ref<InstanceStatusView | null>(null)
const executions = ref<ExecutionView[]>([])
const accessDetails = ref<AccessView | null>(null)
const accessDeniedMessage = ref<string | null>(null)
const customizationReports = ref<InstanceCustomizationsResponse['items']>([])

const loading = ref(true)
const notFound = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)
const opBusy = ref(false)

const warningThresholdMinutes = ref<number>(DEFAULT_EXPIRY_WARNING_MINUTES)
const nowMs = ref(Date.now())
let clockTimer: ReturnType<typeof setInterval> | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null

// Extend modal
const extendModalOpen = ref(false)
const extendEndLocal = ref('')

// VPN grant issue controls
const vpnProtocol = ref<'wireguard' | 'openvpn'>('wireguard')
const vpnTarget = ref<string>('')
const vpnBusy = ref(false)

// Rendered VPN Config modal
const vpnConfigModalOpen = ref(false)
const renderedVpnConfig = ref<RenderedConfigView | null>(null)

// Sharing input
const newShareUser = ref('')
const shareBusy = ref(false)

// Topology component stage monitoring state
const componentFilter = ref<ComponentFilterKind>('all')
const selectedStageFilter = ref<string | null>(null)
const inspectedComponentId = ref<string | null>(null)
const timelineComponentFilter = ref<string>('')
const timelineStatusFilter = ref<string>('')

const instanceId = computed(() => String(route.params.id ?? ''))

const stream = useLiveStream<InstanceEventView>({
  path: () => {
    if (!instanceId.value || notFound.value || instance.value?.state === 'archived') {
      return null
    }
    return `/instances/${encodeURIComponent(instanceId.value)}/stream`
  },
  eventTypes: INSTANCE_STREAM_EVENT_TYPES,
  immediate: false,
  reconnectMs: 2500,
  onEvent: () => {
    void refreshDynamicData()
  },
})

const canExtend = computed(() => (instance.value ? canExtendInstance(auth, instance.value) : false))
const canOperate = computed(() =>
  instance.value ? canOperateRangeState(auth, instance.value) : false,
)
const canTeardown = computed(() =>
  instance.value ? canTeardownInstance(auth, instance.value) : false,
)
const canForceCleanup = computed(() =>
  instance.value ? canForceCleanupInstance(auth, instance.value) : false,
)
const canIssueVpn = computed(() =>
  instance.value ? canRequestVpnGrant(auth, instance.value) : false,
)
const canRevoke = computed(() => canRevokeVpnGrant(auth))
const canShare = computed(() =>
  instance.value ? canManageInstanceSharing(auth, instance.value) : false,
)

const displayedComponents = computed<ComponentStatusView[]>(() =>
  resolveDisplayedComponents(statusView.value, instance.value),
)

const workflowStages = computed<StageProgressView[]>(() => statusView.value?.stages ?? [])

const overallProgress = computed(() => computeOverallProgress(statusView.value))

const componentCounts = computed(() => {
  const all = displayedComponents.value
  return {
    all: all.length,
    node: all.filter((c) => c.kind === 'node').length,
    network_platform: all.filter((c) => c.kind !== 'node').length,
    running: all.filter((c) => c.state === 'running').length,
    failed: all.filter((c) => c.state === 'failed').length,
  }
})

const filteredComponents = computed<ComponentStatusView[]>(() =>
  filterComponents(displayedComponents.value, componentFilter.value, selectedStageFilter.value),
)

const inspectedComponent = computed<ComponentStatusView | null>(() => {
  if (!inspectedComponentId.value) return null
  return displayedComponents.value.find((c) => c.id === inspectedComponentId.value) ?? null
})

const availableComponentIds = computed(() => displayedComponents.value.map((c) => c.id))

const timelineStageOptions = computed<string[]>(() => {
  const fromStages = workflowStages.value.map((s) => s.stage)
  if (fromStages.length > 0) return fromStages
  const seen = new Set<string>()
  for (const step of statusView.value?.timeline ?? []) {
    seen.add(step.stage)
  }
  return Array.from(seen)
})

const timelineStatusOptions = computed<string[]>(() => {
  const seen = new Set<string>()
  for (const step of statusView.value?.timeline ?? []) {
    seen.add(step.status)
  }
  return Array.from(seen).sort()
})

const filteredTimeline = computed<StepView[]>(() =>
  filterTimelineSteps(statusView.value?.timeline ?? [], {
    componentId: timelineComponentFilter.value || null,
    stage: selectedStageFilter.value,
    status: timelineStatusFilter.value || null,
  }),
)

const hasActiveTimelineFilters = computed(
  () =>
    Boolean(timelineComponentFilter.value) ||
    Boolean(selectedStageFilter.value) ||
    Boolean(timelineStatusFilter.value),
)

function openComponentInspector(componentId: string) {
  inspectedComponentId.value = componentId
}

function closeComponentInspector() {
  inspectedComponentId.value = null
}

function onSelectStageFilter(stage: string | null) {
  selectedStageFilter.value = stage
}

function clearTimelineFilters() {
  timelineComponentFilter.value = ''
  selectedStageFilter.value = null
  timelineStatusFilter.value = ''
}

function canRedeployComponent(comp: ComponentStatusView): boolean {
  if (comp.kind !== 'node' || !instance.value) return false
  return (
    canOperate.value &&
    (instance.value.state === 'active' ||
      instance.value.state === 'degraded' ||
      comp.state === 'failed')
  )
}

const vpnCandidateTargets = computed<string[]>(() => {
  const jumps = accessDetails.value?.jump_hosts ?? []
  if (jumps.length > 0) return jumps
  return instance.value?.nodes ?? []
})

const callerActiveGrant = computed<GrantView | null>(() => {
  const myId = auth.state.user?.id
  if (!myId || !accessDetails.value) return null
  return (
    accessDetails.value.grants.find((g) => g.identity === myId && g.status === 'active') ?? null
  )
})

async function loadCustomizationsSilently(id: string) {
  try {
    const res = await instancesApi.getCustomizations(id)
    customizationReports.value = res.items
  } catch {
    customizationReports.value = []
  }
}

async function loadAccessSilently(id: string) {
  try {
    accessDetails.value = await instancesApi.getAccess(id)
    accessDeniedMessage.value = null
    if (!vpnTarget.value && accessDetails.value.jump_hosts.length > 0) {
      vpnTarget.value = accessDetails.value.jump_hosts[0]
    }
  } catch (err) {
    accessDetails.value = null
    if (err instanceof ApiError && err.status === 403) {
      accessDeniedMessage.value = err.message
    }
  }
}

async function refreshDynamicData() {
  const id = instanceId.value
  if (!id || notFound.value) return
  try {
    const [freshInstance, freshStatus, freshExecs] = await Promise.all([
      instancesApi.getInstance(id),
      instancesApi.getStatus(id),
      instancesApi.listExecutions(id, { limit: 100 }),
    ])
    instance.value = freshInstance
    statusView.value = freshStatus
    executions.value = freshExecs.items
    if (!vpnTarget.value && freshInstance.nodes.length > 0) {
      vpnTarget.value = freshInstance.nodes[0]
    }
    await Promise.all([loadAccessSilently(id), loadCustomizationsSilently(id)])
    if (freshInstance.state === 'archived') {
      stream.stop()
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
      instance.value = null
      stream.stop()
    }
  }
}

async function loadInitial() {
  const id = instanceId.value
  if (!id) return
  loading.value = true
  notFound.value = false
  pageError.value = null
  actionError.value = null
  stream.stop()

  try {
    const freshInstance = await instancesApi.getInstance(id)
    instance.value = freshInstance
    const [freshStatus, freshExecs] = await Promise.all([
      instancesApi.getStatus(id),
      instancesApi.listExecutions(id, { limit: 100 }),
    ])
    statusView.value = freshStatus
    executions.value = freshExecs.items
    await Promise.all([loadAccessSilently(id), loadCustomizationsSilently(id)])
    if (!vpnTarget.value) {
      vpnTarget.value =
        accessDetails.value?.jump_hosts[0] ?? freshInstance.nodes[0] ?? ''
    }
    if (freshInstance.state !== 'archived') {
      stream.start()
    }
  } catch (err) {
    instance.value = null
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else if (err instanceof ApiError) {
      pageError.value = err
    } else if (err instanceof Error) {
      pageError.value = { code: 'instance_load_failed', message: err.message }
    }
  } finally {
    loading.value = false
  }
}

function openExtendModal() {
  if (!instance.value) return
  const baseMs = instance.value.window_end
    ? Date.parse(instance.value.window_end)
    : Date.now() + 3600_000
  const plusOneHour = new Date((Number.isFinite(baseMs) ? baseMs : Date.now()) + 3600_000)
  extendEndLocal.value = toDatetimeLocalValue(plusOneHour)
  extendModalOpen.value = true
}

function bumpExtendHours(hours: number) {
  if (!instance.value) return
  const baseMs = instance.value.window_end
    ? Date.parse(instance.value.window_end)
    : Date.now()
  const target = new Date((Number.isFinite(baseMs) ? baseMs : Date.now()) + hours * 3600_000)
  extendEndLocal.value = toDatetimeLocalValue(target)
}

async function onSubmitExtend() {
  if (!instance.value) return
  const parsedMs = Date.parse(extendEndLocal.value)
  if (!Number.isFinite(parsedMs)) {
    actionError.value = { code: 'invalid_window_end', message: 'Choose a valid new window end timestamp.' }
    return
  }
  const newEndIso = new Date(parsedMs).toISOString()
  extendModalOpen.value = false

  const decision = await confirm({
    title: `Extend reservation window for "${instance.value.title}"?`,
    message: `Extend the reservation window end to ${formatInstanceTimestamp(newEndIso)}. Capacity conflicts fail closed.`,
    confirmLabel: 'Extend window',
    tone: 'primary',
  })
  if (!decision.confirmed) return

  opBusy.value = true
  actionError.value = null
  try {
    const key = createIdempotencyKey('ins-extend')
    instance.value = await instancesApi.extendInstance(instance.value.id, newEndIso, key)
    toasts.success('Extended instance reservation window.')
    await refreshDynamicData()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not extend instance window.')
  } finally {
    opBusy.value = false
  }
}

async function runLifecycleJob(
  actionName: string,
  confirmTitle: string,
  confirmMessage: string,
  confirmLabel: string,
  tone: 'primary' | 'danger',
  trigger: (idempotencyKey: string) => Promise<{ job: { id: string } }>,
) {
  if (!instance.value) return
  const decision = await confirm({
    title: confirmTitle,
    message: confirmMessage,
    confirmLabel,
    tone,
  })
  if (!decision.confirmed) return

  opBusy.value = true
  actionError.value = null
  try {
    const key = createIdempotencyKey(`ins-${actionName}`)
    const accepted = await trigger(key)
    const finished = await instancesApi.waitForJob(accepted.job.id)
    await refreshDynamicData()
    if (finished.status === 'failed' && finished.error) {
      actionError.value = {
        code: finished.error.code,
        message: finished.error.detail,
      }
      toasts.error(finished.error.detail, finished.error.code)
    } else {
      toasts.success(`${confirmLabel} completed.`)
    }
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, `${confirmLabel} failed.`)
  } finally {
    opBusy.value = false
  }
}

function onSuspend() {
  if (!instance.value) return
  return runLifecycleJob(
    'suspend',
    `Suspend instance "${instance.value.title}"?`,
    'Suspending powers down compute workloads while preserving allocated IP addresses and VPN bindings.',
    'Suspend instance',
    'primary',
    (key) => instancesApi.suspendInstance(instance.value!.id, key),
  )
}

function onResume() {
  if (!instance.value) return
  return runLifecycleJob(
    'resume',
    `Resume instance "${instance.value.title}"?`,
    'Resuming restores suspended workloads to Active state with their existing addresses.',
    'Resume instance',
    'primary',
    (key) => instancesApi.resumeInstance(instance.value!.id, key),
  )
}

function onReset() {
  if (!instance.value) return
  return runLifecycleJob(
    'reset',
    `Reset instance "${instance.value.title}" to baseline checkpoint?`,
    'Reset reverts every range VM to its post-readiness checkpoint. In-guest changes since provisioning will be discarded.',
    'Reset instance',
    'danger',
    (key) => instancesApi.resetInstance(instance.value!.id, key),
  )
}

function onRedeployNode(nodeId: string, state: string) {
  if (!instance.value) return
  const label = state === 'failed' ? `Redeploy failed node ${nodeId}` : `Redeploy node ${nodeId}`
  return runLifecycleJob(
    'redeploy',
    `${label}?`,
    `Removes and recreates only the recorded resources of node "${nodeId}" without disturbing other range nodes.`,
    label,
    state === 'failed' ? 'danger' : 'primary',
    (key) => instancesApi.redeployNode(instance.value!.id, nodeId, key),
  )
}

function onTeardown() {
  if (!instance.value) return
  return runLifecycleJob(
    'teardown',
    `Tear down instance "${instance.value.title}"?`,
    'Teardown revokes VPN sessions first, removes recorded workloads and networks, releases IP/VLAN allocations, and archives the instance.',
    'Tear down instance',
    'danger',
    (key) => instancesApi.teardownInstance(instance.value!.id, 'closeout', key),
  )
}

async function onForceCleanup() {
  if (!instance.value) return
  const targetId = instance.value.id
  const decision = await confirm({
    title: `Force clean-up stuck instance "${instance.value.title}"?`,
    message:
      'Operator force clean-up acts only on resources recorded in receipts for this reservation. Enter an audit reason and type the exact instance ID to confirm.',
    confirmLabel: 'Force clean-up',
    tone: 'danger',
    requireReason: true,
    requireText: targetId,
  })
  if (!decision.confirmed) return

  opBusy.value = true
  actionError.value = null
  try {
    const key = createIdempotencyKey('ins-force')
    const accepted = await instancesApi.forceCleanupInstance(
      targetId,
      decision.reason || 'operator force cleanup',
      targetId,
      key,
    )
    const finished = await instancesApi.waitForJob(accepted.job.id)
    await refreshDynamicData()
    if (finished.status === 'failed' && finished.error) {
      actionError.value = { code: finished.error.code, message: finished.error.detail }
    } else {
      toasts.success('Force clean-up completed and archived instance.')
    }
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Force clean-up failed.')
  } finally {
    opBusy.value = false
  }
}

async function copyValue(label: string, text: string) {
  try {
    await navigator.clipboard.writeText(text)
    toasts.success(`Copied ${label} to clipboard.`)
  } catch {
    toasts.info(`${label}: ${text}`)
  }
}

async function onIssueVpnGrant() {
  if (!instance.value || !vpnTarget.value) return
  vpnBusy.value = true
  actionError.value = null
  try {
    const role = preferredVpnRequesterRole(auth)
    await instancesApi.issueVpnGrant(instance.value.reservation_id, {
      protocol: vpnProtocol.value,
      role,
      targets: [vpnTarget.value],
    })
    toasts.success(`Issued ${vpnProtocol.value} VPN grant for ${vpnTarget.value}.`)
    await loadAccessSilently(instance.value.id)
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not issue VPN grant.')
  } finally {
    vpnBusy.value = false
  }
}

async function onOpenVpnConfig(grant: GrantView) {
  actionError.value = null
  try {
    const cfg = await instancesApi.renderVpnConfig(grant.id)
    assertSafeVpnConfig(cfg.client_config)
    renderedVpnConfig.value = cfg
    vpnConfigModalOpen.value = true
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not render VPN client configuration.')
  }
}

function downloadRenderedVpnConfig() {
  if (!renderedVpnConfig.value) return
  const safeText = assertSafeVpnConfig(renderedVpnConfig.value.client_config)
  downloadTextFile(renderedVpnConfig.value.filename, safeText, 'text/plain')
  toasts.success(`Downloaded ${renderedVpnConfig.value.filename}.`)
}

async function onRevokeGrant(grant: GrantView) {
  if (!instance.value) return
  const decision = await confirm({
    title: `Revoke VPN grant ${grant.id}?`,
    message: `Active VPN sessions for ${grant.identity} will terminate immediately before revoking credentials.`,
    confirmLabel: 'Revoke grant',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  actionError.value = null
  try {
    await instancesApi.revokeGrant(instance.value.id, grant.id, 'revoked from instance workspace')
    toasts.success(`Revoked VPN grant ${grant.id}.`)
    await loadAccessSilently(instance.value.id)
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not revoke VPN grant.')
  }
}

async function onAddSharedUser() {
  if (!instance.value) return
  const candidate = newShareUser.value.trim()
  if (!candidate) return
  const nextUsers = Array.from(new Set([...instance.value.shared_with, candidate]))
  shareBusy.value = true
  actionError.value = null
  try {
    const updated = await instancesApi.updateSharing(instance.value.id, nextUsers)
    instance.value = updated.instance
    newShareUser.value = ''
    toasts.success(`Shared instance with ${candidate}.`)
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not update instance sharing.')
  } finally {
    shareBusy.value = false
  }
}

async function onRemoveSharedUser(userId: string) {
  if (!instance.value) return
  const decision = await confirm({
    title: `Remove shared viewer ${userId}?`,
    message: `User ${userId} will no longer have shared visibility on this instance.`,
    confirmLabel: 'Remove access',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  const nextUsers = instance.value.shared_with.filter((u) => u !== userId)
  shareBusy.value = true
  actionError.value = null
  try {
    const updated = await instancesApi.updateSharing(instance.value.id, nextUsers)
    instance.value = updated.instance
    toasts.success(`Removed ${userId} from shared viewers.`)
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not update instance sharing.')
  } finally {
    shareBusy.value = false
  }
}

watch(instanceId, () => {
  void loadInitial()
}, { immediate: true })

onMounted(() => {
  clockTimer = setInterval(() => {
    nowMs.value = Date.now()
  }, 1000)
  pollTimer = setInterval(() => {
    if (instance.value && instance.value.state !== 'archived') {
      void refreshDynamicData()
    }
  }, 3000)
})

onBeforeUnmount(() => {
  stream.stop()
  if (clockTimer !== null) clearInterval(clockTimer)
  if (pollTimer !== null) clearInterval(pollTimer)
})
</script>

<template>
  <div data-testid="instance-detail-view">
    <div style="margin-bottom: 14px">
      <RouterLink to="/instances" class="cr-btn cr-btn-sm cr-btn-ghost" data-testid="instance-back-link">
        <ShellIcon name="chevron-left" :size="15" />
        <span>Back to Instances</span>
      </RouterLink>
    </div>

    <LoadingState v-if="loading" label="Loading instance workspace…" />

    <EmptyState
      v-else-if="notFound"
      title="Instance not found"
      description="This instance does not exist or is outside your tenant and reservation visibility."
      icon="instances"
      data-testid="instance-not-found"
    >
      <template #actions>
        <RouterLink to="/instances" class="cr-btn cr-btn-primary">Return to Instances</RouterLink>
      </template>
    </EmptyState>

    <ErrorBanner
      v-else-if="pageError"
      :error="pageError"
      retryable
      @retry="loadInitial"
    />

    <template v-else-if="instance">
      <!-- Page Header -->
      <div class="cr-page-header">
        <div>
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h1 style="margin: 0" data-testid="instance-detail-title">{{ instance.title }}</h1>
            <StatusBadge :status="instance.state" data-testid="instance-detail-state" />
            <span class="cr-meta-code">{{ instance.id }}</span>
          </div>
          <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 8px; font-size: 13px; color: var(--cr-ink-secondary)">
            <span>
              Scenario:
              <RouterLink
                v-if="auth.hasPermission('topology.view')"
                :to="`/scenarios/${instance.scenario_id}`"
                class="cr-inline-link"
              >
                {{ instance.scenario_id }}
              </RouterLink>
              <code v-else>{{ instance.scenario_id }}</code>
            </span>
            <span>Revision: <code>{{ instance.revision_id }}</code></span>
            <span>Reservation: <code>{{ instance.reservation_id }}</code></span>
            <span v-if="instance.range_id">Range: <code>{{ instance.range_id }}</code></span>
          </div>
        </div>

        <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
          <ExpiryCountdownBadge
            :expires-at="instance.expires_at"
            :instance-state="instance.state"
            :now-ms="nowMs"
            :warning-threshold-minutes="warningThresholdMinutes"
          />
          <label :for="thresholdId" style="display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--cr-ink-muted)">
            <span>Warn ≤</span>
            <select
              :id="thresholdId"
              v-model.number="warningThresholdMinutes"
              class="cr-select"
              style="padding: 4px 7px; font-size: 12px; width: auto"
              aria-label="Expiry warning threshold"
              data-testid="instance-detail-warning-threshold"
            >
              <option :value="15">15m</option>
              <option :value="60">60m</option>
              <option :value="240">4h</option>
              <option :value="1440">24h</option>
            </select>
          </label>
        </div>
      </div>

      <!-- Pre-flight integration warnings -->
      <div
        v-if="instance.warnings.length > 0"
        class="cr-banner cr-banner-warning"
        style="margin-bottom: 16px"
        data-testid="instance-preflight-warnings"
      >
        <div>
          <strong>Pre-flight warnings:</strong> {{ instance.warnings.join('; ') }}
        </div>
      </div>

      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        style="margin-bottom: 16px"
        dismissible
        @dismiss="actionError = null"
      />

      <!-- Confirmed Lifecycle Operations Bar -->
      <section class="cr-card" style="margin-bottom: 18px" aria-label="Instance lifecycle controls" data-testid="instance-lifecycle-bar">
        <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px">
          <div style="font-size: 13px; color: var(--cr-ink-secondary)">
            <div>
              <strong>Window:</strong>
              {{ formatInstanceTimestamp(instance.window_start) }} → {{ formatInstanceTimestamp(instance.window_end) }}
              <span v-if="instance.extensions > 0" class="cr-meta-code" style="margin-left: 6px" data-testid="instance-extensions-count">
                Extended ×{{ instance.extensions }}
              </span>
            </div>
          </div>

          <div style="display: flex; flex-wrap: wrap; gap: 8px">
            <button
              v-if="canExtend"
              type="button"
              class="cr-btn cr-btn-sm"
              :disabled="opBusy"
              data-testid="instance-extend-btn"
              @click="openExtendModal"
            >
              Extend Window
            </button>

            <button
              v-if="canOperate && instance.state === 'active'"
              type="button"
              class="cr-btn cr-btn-sm"
              :disabled="opBusy"
              data-testid="instance-suspend-btn"
              @click="onSuspend"
            >
              Suspend
            </button>

            <button
              v-if="canOperate && instance.state === 'suspended'"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-primary"
              :disabled="opBusy"
              data-testid="instance-resume-btn"
              @click="onResume"
            >
              Resume
            </button>

            <button
              v-if="canOperate && instance.state === 'active'"
              type="button"
              class="cr-btn cr-btn-sm"
              :disabled="opBusy"
              data-testid="instance-reset-btn"
              @click="onReset"
            >
              Reset
            </button>

            <button
              v-if="canTeardown"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              :disabled="opBusy"
              data-testid="instance-teardown-btn"
              @click="onTeardown"
            >
              Tear Down
            </button>

            <button
              v-if="canForceCleanup"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              :disabled="opBusy"
              data-testid="instance-force-cleanup-btn"
              @click="onForceCleanup"
            >
              Force Clean-up
            </button>
          </div>
        </div>
      </section>

      <!-- Topology Provisioning Stage Pipeline & Per-Component Monitor -->
      <section class="cr-card" style="margin-bottom: 18px" aria-label="Topology provisioning and per-component monitoring" data-testid="instance-nodes-section">
        <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 12px">
          <div>
            <h2 class="cr-section-title" style="margin-bottom: 2px">Topology Provisioning &amp; Component Monitor</h2>
            <p class="cr-field-desc">
              Live status and detailed provisioning stages for every topology node, network segment, link, access grant, and readiness check. Select any component to inspect its stage-by-stage progress.
            </p>
          </div>
          <span v-if="statusView?.workflow" class="cr-meta-code" data-testid="instance-workflow-ref">
            Workflow: {{ statusView.workflow.kind }} ({{ statusView.workflow.status }})
          </span>
        </div>

        <ProvisioningStagePipeline
          v-if="workflowStages.length > 0 || overallProgress.total > 0"
          :stages="workflowStages"
          :workflow="statusView?.workflow ?? null"
          :progress="overallProgress"
          :selected-stage="selectedStageFilter"
          @select-stage="onSelectStageFilter"
        />

        <!-- Component Category Filter Bar -->
        <div
          class="cr-comp-filter-bar"
          role="group"
          aria-label="Filter topology components"
          data-testid="instance-component-filters"
        >
          <button
            type="button"
            class="cr-filter-chip"
            :class="{ 'is-active': componentFilter === 'all' }"
            :aria-pressed="componentFilter === 'all'"
            data-testid="component-filter-all"
            @click="componentFilter = 'all'"
          >
            All Components ({{ componentCounts.all }})
          </button>
          <button
            type="button"
            class="cr-filter-chip"
            :class="{ 'is-active': componentFilter === 'node' }"
            :aria-pressed="componentFilter === 'node'"
            data-testid="component-filter-node"
            @click="componentFilter = 'node'"
          >
            Topology Nodes ({{ componentCounts.node }})
          </button>
          <button
            v-if="componentCounts.network_platform > 0"
            type="button"
            class="cr-filter-chip"
            :class="{ 'is-active': componentFilter === 'network_platform' }"
            :aria-pressed="componentFilter === 'network_platform'"
            data-testid="component-filter-network_platform"
            @click="componentFilter = 'network_platform'"
          >
            Network &amp; Platform ({{ componentCounts.network_platform }})
          </button>
          <button
            v-if="componentCounts.running > 0"
            type="button"
            class="cr-filter-chip"
            :class="{ 'is-active': componentFilter === 'running' }"
            :aria-pressed="componentFilter === 'running'"
            data-testid="component-filter-running"
            @click="componentFilter = 'running'"
          >
            In Progress ({{ componentCounts.running }})
          </button>
          <button
            v-if="componentCounts.failed > 0"
            type="button"
            class="cr-filter-chip is-danger"
            :class="{ 'is-active': componentFilter === 'failed' }"
            :aria-pressed="componentFilter === 'failed'"
            data-testid="component-filter-failed"
            @click="componentFilter = 'failed'"
          >
            Failed ({{ componentCounts.failed }})
          </button>
        </div>

        <p v-if="filteredComponents.length === 0" class="cr-field-desc" data-testid="instance-components-empty">
          No topology components match the active filter.
        </p>

        <div v-else class="cr-nodes-grid">
          <article
            v-for="comp in filteredComponents"
            :key="comp.id"
            class="cr-node-card"
            :class="[`is-${comp.state}`, { 'is-selected': inspectedComponentId === comp.id }]"
            :data-testid="comp.kind === 'node' ? `instance-node-card-${comp.id}` : `instance-component-card-${comp.id}`"
          >
            <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 8px">
              <div style="min-width: 0">
                <div class="cr-comp-card-name">{{ comp.name }}</div>
                <code v-if="comp.name !== comp.id" class="cr-comp-card-id">{{ comp.id }}</code>
              </div>
              <StatusBadge
                :status="comp.state"
                :data-testid="comp.kind === 'node' ? `instance-node-state-${comp.id}` : `instance-component-state-${comp.id}`"
              />
            </div>

            <!-- Metadata chips (kind, node_type, role, plane) -->
            <div class="cr-comp-tags">
              <span class="cr-comp-tag">{{ formatComponentKindLabel(comp.kind) }}</span>
              <span v-if="comp.node_type" class="cr-comp-tag">{{ comp.node_type }}</span>
              <span v-if="comp.role" class="cr-comp-tag">{{ comp.role }}</span>
              <span v-if="comp.plane" class="cr-comp-tag">{{ comp.plane }}</span>
            </div>

            <!-- Current Stage & Active Operation -->
            <div
              v-if="comp.current_stage || comp.current_operation"
              class="cr-comp-stage-line"
              :data-testid="`component-current-stage-${comp.id}`"
            >
              <span class="cr-comp-stage-label">Stage:</span>
              <strong>{{ formatStageLabel(comp.current_stage) }}</strong>
              <code v-if="comp.current_operation" class="cr-comp-op-code">{{ comp.current_operation }}</code>
            </div>

            <!-- Per-component mini stage strip -->
            <div
              v-if="comp.stages.length > 0"
              class="cr-mini-stage-strip"
              :aria-label="`Provisioning stages for ${comp.name}`"
              :data-testid="`component-stage-strip-${comp.id}`"
            >
              <span
                v-for="st in comp.stages"
                :key="st.stage"
                class="cr-mini-stage-pill"
                :class="`is-${st.status}`"
                :title="`${formatStageLabel(st.stage)}: ${st.status} (${st.succeeded}/${st.steps})`"
              >
                {{ formatStageLabel(st.stage) }}
              </span>
            </div>

            <!-- Progress bar & step counts -->
            <div class="cr-comp-progress-track" aria-hidden="true">
              <div
                class="cr-comp-progress-fill"
                :class="`is-${comp.state}`"
                :style="{ width: `${comp.progress_percent}%` }"
              />
            </div>

            <div style="display: flex; align-items: center; justify-content: space-between; gap: 6px; font-size: 12px; color: var(--cr-ink-secondary)">
              <span>
                Steps: {{ comp.succeeded }} / {{ comp.steps }} succeeded
                <span v-if="comp.failed > 0" style="color: var(--cr-danger-ink); font-weight: 600">
                  · {{ comp.failed }} failed
                </span>
              </span>
              <span v-if="comp.duration_seconds !== null" style="font-family: var(--cr-mono); font-size: 11px">
                {{ formatDurationSeconds(comp.duration_seconds) }}
              </span>
            </div>

            <div v-if="comp.error_code" class="cr-comp-error-row">
              <code class="cr-error-code">{{ comp.error_code }}</code>
            </div>

            <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: auto; padding-top: 4px">
              <button
                type="button"
                class="cr-btn cr-btn-sm"
                :aria-label="`Inspect stages for ${comp.name}`"
                :data-testid="`instance-inspect-${comp.id}`"
                @click="openComponentInspector(comp.id)"
              >
                Inspect Stages
              </button>
              <button
                v-if="canRedeployComponent(comp)"
                type="button"
                class="cr-btn cr-btn-sm"
                :class="comp.state === 'failed' ? 'cr-btn-danger' : ''"
                :disabled="opBusy"
                :aria-label="
                  comp.state === 'failed'
                    ? `Redeploy Failed Node ${comp.id}`
                    : `Redeploy Node ${comp.id}`
                "
                :data-testid="`instance-redeploy-${comp.id}`"
                @click="onRedeployNode(comp.id, comp.state)"
              >
                {{ comp.state === 'failed' ? 'Redeploy Failed Node' : 'Redeploy Node' }}
              </button>
            </div>
          </article>
        </div>
      </section>

      <!-- Access Details & VPN Configuration Panel (Zero Raw Secrets) -->
      <section class="cr-card" style="margin-bottom: 18px" aria-label="Access details and VPN configuration" data-testid="instance-access-section">
        <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 12px">
          <div>
            <h2 class="cr-section-title" style="margin-bottom: 2px">Access Details &amp; VPN Configuration</h2>
            <p class="cr-field-desc">
              Jump hosts, allocated addresses, console references, and WireGuard/OpenVPN client configs. Credentials stay write-only (<code>secret://</code> references only).
            </p>
          </div>
        </div>

        <!-- Issue Own VPN Grant Form -->
        <div
          v-if="canIssueVpn && !callerActiveGrant && vpnCandidateTargets.length > 0"
          class="cr-subpanel"
          style="margin-bottom: 14px"
          data-testid="instance-issue-vpn-panel"
        >
          <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px">
            <div>
              <label class="cr-field-label" :for="vpnProtocolId">VPN protocol</label>
              <select
                :id="vpnProtocolId"
                v-model="vpnProtocol"
                class="cr-select"
                style="min-width: 150px"
                data-testid="instance-vpn-protocol"
              >
                <option value="wireguard">WireGuard</option>
                <option value="openvpn">OpenVPN</option>
              </select>
            </div>
            <div>
              <label class="cr-field-label" :for="vpnTargetId">Target jump host / segment</label>
              <select
                :id="vpnTargetId"
                v-model="vpnTarget"
                class="cr-select"
                style="min-width: 180px"
                data-testid="instance-vpn-target"
              >
                <option v-for="t in vpnCandidateTargets" :key="t" :value="t">
                  {{ t }}
                </option>
              </select>
            </div>
            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="vpnBusy || !vpnTarget"
              data-testid="instance-issue-vpn-btn"
              @click="onIssueVpnGrant"
            >
              <ShellIcon name="vpn" :size="15" />
              <span>{{ vpnBusy ? 'Issuing…' : 'Request VPN Access' }}</span>
            </button>
          </div>
        </div>

        <div v-if="accessDeniedMessage && !accessDetails" class="cr-banner cr-banner-info">
          <span>{{ accessDeniedMessage }}</span>
        </div>

        <template v-else-if="accessDetails">
          <!-- VPN Grants -->
          <div style="margin-bottom: 16px">
            <h3 class="cr-subsection-title">VPN Access Grants ({{ accessDetails.grants.length }})</h3>
            <p v-if="accessDetails.grants.length === 0" class="cr-field-desc">
              No VPN access grants issued yet for this instance.
            </p>
            <div v-else style="display: flex; flex-direction: column; gap: 8px">
              <div
                v-for="grant in accessDetails.grants"
                :key="grant.id"
                class="cr-subpanel"
                :data-testid="`vpn-grant-row-${grant.id}`"
              >
                <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px">
                  <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
                    <code>{{ grant.id }}</code>
                    <StatusBadge :status="grant.status" />
                    <span class="cr-meta-code">{{ grant.protocol.toUpperCase() }}</span>
                    <span style="font-size: 12.5px">
                      User <code>{{ grant.identity }}</code> ({{ grant.role }}) · Client IP <code>{{ grant.client_address }}</code>
                    </span>
                  </div>

                  <div style="display: flex; gap: 6px; flex-wrap: wrap">
                    <button
                      type="button"
                      class="cr-btn cr-btn-sm"
                      :aria-label="`Copy IP ${grant.client_address}`"
                      :data-testid="`copy-grant-ip-${grant.id}`"
                      @click="copyValue('VPN client address', grant.client_address)"
                    >
                      Copy IP
                    </button>
                    <button
                      v-if="grant.status === 'active' && canDownloadVpnConfig(auth, grant.identity)"
                      type="button"
                      class="cr-btn cr-btn-sm cr-btn-primary"
                      :data-testid="`grant-download-config-${grant.id}`"
                      @click="onOpenVpnConfig(grant)"
                    >
                      Download VPN Config
                    </button>
                    <button
                      v-if="grant.status === 'active' && canRevoke"
                      type="button"
                      class="cr-btn cr-btn-sm cr-btn-danger"
                      :data-testid="`grant-revoke-${grant.id}`"
                      @click="onRevokeGrant(grant)"
                    >
                      Revoke
                    </button>
                  </div>
                </div>

                <div style="display: flex; flex-wrap: wrap; gap: 12px; margin-top: 8px; font-size: 12px; color: var(--cr-ink-secondary)">
                  <span>
                    <strong>Allowed routes:</strong>
                    <code v-for="(rt, rIdx) in grant.routes" :key="rIdx" style="margin-left: 4px">
                      {{ rt.target }} → {{ rt.prefix }}
                    </code>
                  </span>
                  <span v-if="Object.keys(grant.credential_refs).length > 0" :data-testid="`grant-secret-refs-${grant.id}`">
                    <strong>Credential refs (write-only):</strong>
                    <code
                      v-for="(refVal, refKey) in grant.credential_refs"
                      :key="refKey"
                      class="cr-meta-code"
                      style="margin-left: 4px"
                    >
                      {{ refKey }}: {{ sanitizeCredentialRef(refVal) }}
                    </code>
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- Jump Hosts, Consoles & Node Addresses -->
          <div class="cr-access-columns">
            <div>
              <h3 class="cr-subsection-title">Jump Hosts &amp; Consoles</h3>
              <div v-if="accessDetails.jump_hosts.length === 0 && accessDetails.consoles.length === 0" class="cr-field-desc">
                No jump hosts or console endpoints recorded.
              </div>
              <div v-else class="cr-mini-list">
                <div
                  v-for="jh in accessDetails.jump_hosts"
                  :key="`jh-${jh}`"
                  class="cr-mini-item"
                >
                  <div>
                    <span class="cr-meta-code">Jump Host</span>
                    <code style="margin-left: 6px; font-weight: 650">{{ jh }}</code>
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :aria-label="`Copy jump host ${jh}`"
                    :data-testid="`copy-jump-${jh}`"
                    @click="copyValue('jump host', jh)"
                  >
                    Copy
                  </button>
                </div>

                <div
                  v-for="con in accessDetails.consoles"
                  :key="`con-${con.node}`"
                  class="cr-mini-item"
                >
                  <div>
                    <span class="cr-meta-code">Console · {{ con.node }}</span>
                    <code style="margin-left: 6px">{{ con.reference }}</code>
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :aria-label="`Copy console reference for ${con.node}`"
                    :data-testid="`copy-console-${con.node}`"
                    @click="copyValue(`console ${con.node}`, con.reference)"
                  >
                    Copy
                  </button>
                </div>
              </div>
            </div>

            <div>
              <h3 class="cr-subsection-title">Allocated Node &amp; Segment Addresses ({{ accessDetails.addresses.length }})</h3>
              <div v-if="accessDetails.addresses.length === 0" class="cr-field-desc">
                Addresses visible to instance managers.
              </div>
              <div v-else class="cr-mini-list">
                <div
                  v-for="(addr, idx) in accessDetails.addresses"
                  :key="`${addr.purpose}-${addr.value}-${idx}`"
                  class="cr-mini-item"
                >
                  <div style="min-width: 0">
                    <code style="font-weight: 650">{{ addr.value }}</code>
                    <span style="margin-left: 6px; font-size: 12px; color: var(--cr-ink-muted)">
                      {{ addr.purpose }} ({{ addr.kind }}{{ addr.plane ? ` · ${addr.plane}` : '' }})
                    </span>
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :aria-label="`Copy address ${addr.value}`"
                    :data-testid="`copy-address-${idx}`"
                    @click="copyValue(addr.purpose, addr.value)"
                  >
                    Copy
                  </button>
                </div>
              </div>
            </div>
          </div>
        </template>
      </section>

      <!-- Step Execution Timeline & Executions History -->
      <div class="cr-detail-grid" style="margin-bottom: 18px">
        <section class="cr-card" aria-label="Workflow step timeline" data-testid="instance-timeline-section">
          <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 10px">
            <h2 class="cr-section-title" style="margin-bottom: 0">Step Execution Timeline</h2>
            <span v-if="statusView && statusView.timeline.length > 0" class="cr-meta-code">
              {{ filteredTimeline.length }} / {{ statusView.timeline.length }} steps
            </span>
          </div>

          <div
            v-if="statusView && statusView.timeline.length > 0"
            class="cr-timeline-filters"
            data-testid="instance-timeline-filters"
          >
            <div class="cr-tl-filter-field">
              <label :for="tlCompFilterId" class="cr-sr-only">Filter timeline by component</label>
              <select
                :id="tlCompFilterId"
                v-model="timelineComponentFilter"
                class="cr-select cr-select-compact"
                aria-label="Filter timeline by component"
                data-testid="timeline-filter-component"
              >
                <option value="">All components</option>
                <option v-for="comp in displayedComponents" :key="comp.id" :value="comp.id">
                  {{ comp.name }} ({{ comp.id }})
                </option>
              </select>
            </div>

            <div class="cr-tl-filter-field">
              <label :for="tlStageFilterId" class="cr-sr-only">Filter timeline by stage</label>
              <select
                :id="tlStageFilterId"
                :value="selectedStageFilter ?? ''"
                class="cr-select cr-select-compact"
                aria-label="Filter timeline by stage"
                data-testid="timeline-filter-stage"
                @change="onSelectStageFilter(($event.target as HTMLSelectElement).value || null)"
              >
                <option value="">All stages</option>
                <option v-for="st in timelineStageOptions" :key="st" :value="st">
                  {{ formatStageLabel(st) }}
                </option>
              </select>
            </div>

            <div class="cr-tl-filter-field">
              <label :for="tlStatusFilterId" class="cr-sr-only">Filter timeline by status</label>
              <select
                :id="tlStatusFilterId"
                v-model="timelineStatusFilter"
                class="cr-select cr-select-compact"
                aria-label="Filter timeline by status"
                data-testid="timeline-filter-status"
              >
                <option value="">All statuses</option>
                <option v-for="st in timelineStatusOptions" :key="st" :value="st">
                  {{ st }}
                </option>
              </select>
            </div>

            <button
              v-if="hasActiveTimelineFilters"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-ghost"
              data-testid="timeline-filter-clear"
              @click="clearTimelineFilters"
            >
              Reset
            </button>
          </div>

          <p v-if="!statusView || statusView.timeline.length === 0" class="cr-field-desc">
            No workflow steps recorded yet.
          </p>
          <p v-else-if="filteredTimeline.length === 0" class="cr-field-desc" data-testid="instance-timeline-empty">
            No workflow steps match the selected filters.
          </p>
          <div v-else class="cr-table-scroll" tabindex="0" role="region" aria-label="Step execution timeline table">
            <table class="cr-table" data-testid="instance-timeline-table">
              <caption>Instance workflow step timeline</caption>
              <thead>
                <tr>
                  <th scope="col">Stage / Op</th>
                  <th scope="col">Component / Target</th>
                  <th scope="col">Status</th>
                  <th scope="col">Duration</th>
                  <th scope="col">Attempts</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="step in filteredTimeline" :key="step.step_id">
                  <td>
                    <div style="display: flex; flex-direction: column">
                      <strong style="font-size: 12.5px">{{ formatStageLabel(step.stage) }}</strong>
                      <code style="font-size: 11.5px; color: var(--cr-ink-muted)">{{ step.operation }}</code>
                    </div>
                  </td>
                  <td>
                    <div style="display: flex; flex-direction: column; gap: 2px">
                      <button
                        v-if="step.component_id && availableComponentIds.includes(step.component_id)"
                        type="button"
                        class="cr-comp-link-btn"
                        :data-testid="`timeline-inspect-${step.step_id}`"
                        @click="openComponentInspector(step.component_id)"
                      >
                        <code>{{ step.component_id }}</code>
                      </button>
                      <code style="font-size: 11.5px; color: var(--cr-ink-secondary)">{{ step.target ?? '—' }}</code>
                    </div>
                  </td>
                  <td>
                    <StatusBadge :status="step.status" />
                    <code v-if="step.error_code" class="cr-error-code" style="margin-left: 4px">
                      {{ step.error_code }}
                    </code>
                  </td>
                  <td style="font-family: var(--cr-mono); font-size: 12px">
                    {{ formatDurationSeconds(step.duration_seconds) }}
                  </td>
                  <td style="font-family: var(--cr-mono); font-size: 12px">{{ step.attempts }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="cr-card" aria-label="Executions history" data-testid="instance-executions-section">
          <h2 class="cr-section-title">Executions History</h2>
          <p v-if="executions.length === 0" class="cr-field-desc">
            No lifecycle executions recorded yet.
          </p>
          <div v-else class="cr-table-scroll" tabindex="0" role="region" aria-label="Executions history table">
            <table class="cr-table" data-testid="instance-executions-table">
              <caption>Instance lifecycle executions history</caption>
              <thead>
                <tr>
                  <th scope="col">Operation</th>
                  <th scope="col">Outcome</th>
                  <th scope="col">Duration</th>
                  <th scope="col">Steps</th>
                  <th scope="col">Started</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="exec in executions"
                  :key="exec.id"
                  :data-testid="`execution-row-${exec.kind}`"
                >
                  <td>
                    <div style="display: flex; flex-direction: column">
                      <strong style="font-size: 12.5px">{{ exec.kind }}</strong>
                      <code style="font-size: 11px; color: var(--cr-ink-muted)">{{ exec.actor }}</code>
                    </div>
                  </td>
                  <td>
                    <StatusBadge :status="exec.outcome" />
                    <code v-if="exec.error_code" class="cr-error-code" style="margin-left: 4px">
                      {{ exec.error_code }}
                    </code>
                  </td>
                  <td style="font-family: var(--cr-mono); font-size: 12px">
                    {{ formatDurationSeconds(exec.duration_seconds) }}
                  </td>
                  <td style="font-family: var(--cr-mono); font-size: 12px">{{ exec.steps }}</td>
                  <td style="font-size: 12px">{{ formatInstanceTimestamp(exec.started_at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <!-- Instance Sharing Management -->
      <section class="cr-card" aria-label="Instance sharing" data-testid="instance-sharing-section">
        <h2 class="cr-section-title">Shared Visibility</h2>
        <p class="cr-field-desc" style="margin-bottom: 10px">
          Owner <code>{{ instance.owner }}</code> may grant read visibility on this instance to active members of tenant <code>{{ instance.tenant }}</code>.
        </p>

        <div style="display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px">
          <span v-if="instance.shared_with.length === 0" style="font-size: 13px; color: var(--cr-ink-muted)">
            Private to owner and range managers.
          </span>
          <span
            v-for="usr in instance.shared_with"
            :key="usr"
            class="cr-share-pill"
            :data-testid="`shared-user-${usr}`"
          >
            <code>{{ usr }}</code>
            <button
              v-if="canShare"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-ghost"
              style="padding: 1px 4px"
              :aria-label="`Remove shared user ${usr}`"
              @click="onRemoveSharedUser(usr)"
            >
              <ShellIcon name="close" :size="13" />
            </button>
          </span>
        </div>

        <form
          v-if="canShare"
          style="display: flex; flex-wrap: wrap; gap: 8px; max-width: 440px"
          @submit.prevent="onAddSharedUser"
        >
          <label :for="shareUserId" class="cr-sr-only">Share with user ID</label>
          <input
            :id="shareUserId"
            v-model="newShareUser"
            type="text"
            class="cr-input"
            style="flex: 1; min-width: 200px"
            placeholder="Tenant user ID (usr_…)"
            aria-label="Share with user ID"
            data-testid="instance-share-input"
          />
          <button
            type="submit"
            class="cr-btn"
            :disabled="shareBusy || !newShareUser.trim()"
            data-testid="instance-share-add-btn"
          >
            Share
          </button>
        </form>
      </section>

      <!-- Component Stage Detail Inspector Drawer -->
      <ComponentStageInspector
        :open="inspectedComponent !== null"
        :component="inspectedComponent"
        :timeline="statusView?.timeline ?? []"
        :access-details="accessDetails"
        :customization-report="
          inspectedComponent
            ? customizationReports.find((r) => r.node_id === inspectedComponent?.id) ?? null
            : null
        "
        :can-redeploy="inspectedComponent ? canRedeployComponent(inspectedComponent) : false"
        :op-busy="opBusy"
        :available-component-ids="availableComponentIds"
        @close="closeComponentInspector"
        @select-component="openComponentInspector"
        @redeploy="(nodeId) => onRedeployNode(nodeId, inspectedComponent?.state ?? 'active')"
        @copy="(label, value) => copyValue(label, value)"
      />

      <!-- Extend Window Modal -->
      <ModalDialog
        :open="extendModalOpen"
        title="Extend Instance Reservation Window"
        test-id="extend-instance-dialog"
        @close="extendModalOpen = false"
      >
        <form id="cr-extend-instance-form" novalidate @submit.prevent="onSubmitExtend">
          <div style="display: flex; gap: 8px; margin-bottom: 12px; flex-wrap: wrap">
            <button type="button" class="cr-btn cr-btn-sm" data-testid="extend-preset-1h" @click="bumpExtendHours(1)">
              +1 hour
            </button>
            <button type="button" class="cr-btn cr-btn-sm" data-testid="extend-preset-2h" @click="bumpExtendHours(2)">
              +2 hours
            </button>
            <button type="button" class="cr-btn cr-btn-sm" data-testid="extend-preset-4h" @click="bumpExtendHours(4)">
              +4 hours
            </button>
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="extendEndId">
              New window end <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="extendEndId"
              v-model="extendEndLocal"
              type="datetime-local"
              class="cr-input"
              required
              data-testid="extend-new-end-input"
            />
          </div>
        </form>
        <template #footer>
          <button type="button" class="cr-btn" @click="extendModalOpen = false">Cancel</button>
          <button
            type="submit"
            form="cr-extend-instance-form"
            class="cr-btn cr-btn-primary"
            data-testid="extend-submit-btn"
          >
            Continue to Confirmation
          </button>
        </template>
      </ModalDialog>

      <!-- VPN Client Configuration Modal -->
      <ModalDialog
        :open="vpnConfigModalOpen"
        title="VPN Client Configuration"
        wide
        test-id="vpn-config-dialog"
        @close="vpnConfigModalOpen = false"
      >
        <div v-if="renderedVpnConfig" style="display: flex; flex-direction: column; gap: 10px">
          <div style="display: flex; flex-wrap: wrap; gap: 10px; font-size: 12.5px; color: var(--cr-ink-secondary)">
            <span>File: <code>{{ renderedVpnConfig.filename }}</code></span>
            <span>Protocol: <code>{{ renderedVpnConfig.protocol }}</code></span>
            <span>Routes: <code>{{ renderedVpnConfig.routes.join(', ') }}</code></span>
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="vpnConfigTextId">
              Rendered client configuration (private keys never embedded)
            </label>
            <textarea
              :id="vpnConfigTextId"
              :value="renderedVpnConfig.client_config"
              readonly
              class="cr-textarea"
              style="font-family: var(--cr-mono); font-size: 12px"
              rows="10"
              data-testid="vpn-config-textarea"
            />
          </div>
        </div>
        <template #footer>
          <button
            v-if="renderedVpnConfig"
            type="button"
            class="cr-btn"
            data-testid="vpn-config-copy-btn"
            @click="copyValue('VPN configuration', renderedVpnConfig.client_config)"
          >
            Copy Config
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-primary"
            data-testid="vpn-config-download-btn"
            @click="downloadRenderedVpnConfig"
          >
            Download File
          </button>
        </template>
      </ModalDialog>
    </template>
  </div>
</template>

<style scoped>
.cr-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
.cr-section-title {
  font-size: 15.5px;
  font-weight: 700;
  margin: 0 0 12px;
  color: var(--cr-ink);
}
.cr-subsection-title {
  font-size: 13.5px;
  font-weight: 650;
  margin: 0 0 8px;
  color: var(--cr-ink);
}
.cr-meta-code {
  font-family: var(--cr-mono);
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
.cr-inline-link {
  color: var(--cr-ink);
  font-weight: 600;
  font-family: var(--cr-mono);
  text-decoration: underline;
}
.cr-inline-link:hover {
  color: var(--cr-primary);
}
.cr-nodes-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}
.cr-node-card {
  padding: 12px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 7px;
  transition: border-color 0.15s ease;
}
.cr-node-card.is-succeeded {
  border-left: 3px solid var(--cr-success-ink);
}
.cr-node-card.is-running {
  border-left: 3px solid var(--cr-info-ink);
}
.cr-node-card.is-failed {
  border-left: 3px solid var(--cr-danger-ink);
}
.cr-node-card.is-selected {
  border-color: var(--cr-primary);
  box-shadow: 0 0 0 1px var(--cr-primary);
}
.cr-comp-filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 12px;
}
.cr-filter-chip {
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  color: var(--cr-ink-secondary);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.cr-filter-chip:hover {
  background: var(--cr-surface-hover);
  color: var(--cr-ink);
}
.cr-filter-chip:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
.cr-filter-chip.is-active {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
  color: var(--cr-primary-ink);
}
.cr-filter-chip.is-danger:not(.is-active) {
  border-color: var(--cr-danger-border);
  color: var(--cr-danger-ink);
  background: var(--cr-danger-bg);
}
.cr-comp-card-name {
  font-weight: 700;
  font-size: 13px;
  color: var(--cr-ink);
  word-break: break-word;
}
.cr-comp-card-id {
  font-size: 11px;
  color: var(--cr-ink-muted);
}
.cr-comp-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.cr-comp-tag {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
.cr-comp-stage-line {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 5px;
  font-size: 12px;
  color: var(--cr-ink);
}
.cr-comp-stage-label {
  color: var(--cr-ink-muted);
}
.cr-comp-op-code {
  font-size: 11px;
  color: var(--cr-ink-secondary);
}
.cr-mini-stage-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.cr-mini-stage-pill {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  border: 1px solid var(--cr-neutral-border);
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}
.cr-mini-stage-pill.is-succeeded {
  background: var(--cr-success-bg);
  color: var(--cr-success-ink);
  border-color: var(--cr-success-border);
}
.cr-mini-stage-pill.is-running {
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  border-color: var(--cr-info-border);
}
.cr-mini-stage-pill.is-failed {
  background: var(--cr-danger-bg);
  color: var(--cr-danger-ink);
  border-color: var(--cr-danger-border);
}
.cr-comp-progress-track {
  width: 100%;
  height: 5px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  overflow: hidden;
}
.cr-comp-progress-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.2s ease;
}
.cr-comp-progress-fill.is-succeeded {
  background: var(--cr-success-ink);
}
.cr-comp-progress-fill.is-running {
  background: var(--cr-info-ink);
}
.cr-comp-progress-fill.is-failed {
  background: var(--cr-danger-ink);
}
.cr-comp-progress-fill.is-pending {
  background: var(--cr-neutral-ink);
}
.cr-comp-error-row {
  font-size: 11.5px;
}
.cr-timeline-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.cr-tl-filter-field {
  flex: 1 1 130px;
  min-width: 120px;
}
.cr-select-compact {
  padding: 5px 8px;
  font-size: 12px;
  width: 100%;
}
.cr-comp-link-btn {
  background: none;
  border: none;
  padding: 0;
  text-align: left;
  color: var(--cr-ink);
  font-weight: 650;
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
}
.cr-comp-link-btn:hover {
  color: var(--cr-focus-ring);
}
.cr-comp-link-btn:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
  border-radius: 3px;
}
.cr-subpanel {
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
.cr-access-columns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 16px;
}
.cr-detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
  gap: 16px;
}
.cr-mini-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-mini-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 12.5px;
}
.cr-share-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 12px;
}
</style>
