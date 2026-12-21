import {
  type AuthStore,
  type BadgeTone,
  isSecretRefString,
  looksLikeSecretMaterial,
} from '../../shell'
import type {
  ComponentStatusView,
  InstanceStatusView,
  InstanceView,
  NodeStatusView,
  StepView,
} from './types'

export const DEFAULT_EXPIRY_WARNING_MINUTES = 60

export interface ExpiryCountdownState {
  status: 'none' | 'archived' | 'normal' | 'warning' | 'expired'
  remainingMs: number | null
  label: string
  warningBadge: boolean
  tone: BadgeTone
}

/**
 * Compute deterministic expiry countdown state and threshold warning flag (T60 Criterion 6).
 */
export function computeExpiryCountdown(
  expiresAtIso: string | null | undefined,
  instanceState: string,
  nowMs: number,
  warningThresholdMinutes = DEFAULT_EXPIRY_WARNING_MINUTES,
): ExpiryCountdownState {
  if (instanceState === 'archived') {
    return {
      status: 'archived',
      remainingMs: null,
      label: 'Archived',
      warningBadge: false,
      tone: 'neutral',
    }
  }
  if (!expiresAtIso) {
    return {
      status: 'none',
      remainingMs: null,
      label: '—',
      warningBadge: false,
      tone: 'neutral',
    }
  }
  const expiryMs = Date.parse(expiresAtIso)
  if (!Number.isFinite(expiryMs)) {
    return {
      status: 'none',
      remainingMs: null,
      label: '—',
      warningBadge: false,
      tone: 'neutral',
    }
  }
  const diffMs = expiryMs - nowMs
  if (diffMs <= 0) {
    return {
      status: 'expired',
      remainingMs: 0,
      label: 'Expired',
      warningBadge: true,
      tone: 'danger',
    }
  }

  const formatted = formatRemainingDuration(diffMs)
  const thresholdMs = Math.max(1, warningThresholdMinutes) * 60_000
  const isWarning = diffMs <= thresholdMs || instanceState === 'expiring'

  return {
    status: isWarning ? 'warning' : 'normal',
    remainingMs: diffMs,
    label: formatted,
    warningBadge: isWarning,
    tone: isWarning ? 'warning' : 'neutral',
  }
}

export function formatRemainingDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000))
  const days = Math.floor(totalSeconds / 86400)
  const hours = Math.floor((totalSeconds % 86400) / 3600)
  const minutes = Math.floor((totalSeconds % 3600) / 60)
  const seconds = totalSeconds % 60

  if (days > 0) {
    return `${days}d ${hours}h ${minutes}m`
  }
  if (hours > 0) {
    return `${hours}h ${minutes}m ${seconds}s`
  }
  if (minutes > 0) {
    return `${minutes}m ${seconds}s`
  }
  return `${seconds}s`
}

export function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`
  if (seconds < 60) return `${seconds.toFixed(2)}s`
  const mins = Math.floor(seconds / 60)
  const rem = Math.round(seconds % 60)
  return `${mins}m ${rem}s`
}

export function formatInstanceTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const ms = Date.parse(iso)
  if (!Number.isFinite(ms)) return iso
  return new Date(ms).toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

/**
 * Sanitize credential references for UI display (Invariants 8 & 13):
 * ONLY opaque `secret://` references may be rendered; raw secret material is redacted.
 */
export function sanitizeCredentialRef(raw: string): string {
  if (isSecretRefString(raw)) return raw
  if (looksLikeSecretMaterial(raw)) return '[REDACTED SECRET MATERIAL]'
  return '[REDACTED NON-REFERENCE CREDENTIAL]'
}

/**
 * Sanitize rendered VPN client config before display or download (Invariants 8 & 13).
 * Refuses to render or download if raw private key material ever appeared.
 */
export function assertSafeVpnConfig(clientConfig: string): string {
  if (looksLikeSecretMaterial(clientConfig)) {
    throw new Error('Refused to display or download VPN configuration containing raw key material.')
  }
  return clientConfig
}

export function canPerformOrConditional(auth: AuthStore, permission: string): boolean {
  return auth.hasPermission(permission) || auth.state.conditionalPermissions.includes(permission)
}

export function canExtendInstance(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state === 'archived' || instance.state === 'teardown') return false
  return auth.hasPermission('reservation.extend')
}

export function canOperateRangeState(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state === 'archived' || instance.state === 'launching') return false
  return canPerformOrConditional(auth, 'range.reset')
}

export function canTeardownInstance(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state === 'archived') return false
  return auth.hasPermission('range.teardown')
}

export function canForceCleanupInstance(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state === 'archived') return false
  return auth.hasPermission('range.teardown') && auth.hasPermission('reservation.approve')
}

export function canRequestVpnGrant(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state !== 'active') return false
  return canPerformOrConditional(auth, 'access.request')
}

export function canDownloadVpnConfig(auth: AuthStore, grantIdentity: string): boolean {
  if (auth.state.user?.id !== grantIdentity) return false
  return canPerformOrConditional(auth, 'range.connect')
}

export function canRevokeVpnGrant(auth: AuthStore): boolean {
  return auth.hasPermission('access.revoke')
}

export function canManageInstanceSharing(auth: AuthStore, instance: InstanceView): boolean {
  if (instance.state === 'archived') return false
  return auth.isPlatformAdmin.value || auth.state.user?.id === instance.owner
}

export function preferredVpnRequesterRole(
  auth: AuthStore,
): 'trainer' | 'evaluator' | 'trainee' | undefined {
  const roles = auth.activeRoles.value
  const eligible = (['trainer', 'evaluator', 'trainee'] as const).filter((r) => roles.includes(r))
  return eligible[0]
}

const STAGE_LABELS: Record<string, string> = {
  reserve: 'Reserve',
  segments: 'Segments',
  compute: 'Compute',
  appliances: 'Appliances',
  access_and_tools: 'Access & Tools',
  telemetry: 'Telemetry',
  bootstrap: 'Bootstrap',
  readiness: 'Readiness',
  stop_stimuli: 'Stop Stimuli',
  revoke_access: 'Revoke Access',
  collect_evidence: 'Collect Evidence',
  detach_tools: 'Detach Tools',
  remove_workloads: 'Remove Workloads',
  release_networks: 'Release Networks',
  revoke_secrets: 'Revoke Secrets',
  reconcile: 'Reconcile',
}

const COMPONENT_KIND_LABELS: Record<string, string> = {
  node: 'Topology Node',
  link: 'Network / Link',
  access: 'VPN Access',
  telemetry: 'Telemetry',
  readiness: 'Readiness',
  platform: 'Platform',
}

export function formatStageLabel(stage: string | null | undefined): string {
  if (!stage) return '—'
  if (STAGE_LABELS[stage]) return STAGE_LABELS[stage]
  return stage
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export function formatComponentKindLabel(kind: string): string {
  return COMPONENT_KIND_LABELS[kind] ?? formatStageLabel(kind)
}

export type ComponentFilterKind = 'all' | 'node' | 'network_platform' | 'running' | 'failed'

export interface OverallProgressSummary {
  total: number
  succeeded: number
  running: number
  failed: number
  pending: number
  percent: number
}

export function computeOverallProgress(status: InstanceStatusView | null): OverallProgressSummary {
  if (!status) {
    return { total: 0, succeeded: 0, running: 0, failed: 0, pending: 0, percent: 0 }
  }
  const stages = status.stages ?? []
  if (stages.length > 0) {
    const total = stages.reduce((acc, s) => acc + s.steps, 0)
    const succeeded = stages.reduce((acc, s) => acc + s.succeeded, 0)
    const running = stages.reduce((acc, s) => acc + s.running, 0)
    const failed = stages.reduce((acc, s) => acc + s.failed, 0)
    const pending = stages.reduce((acc, s) => acc + s.pending, 0)
    const percent = total > 0 ? Math.round((succeeded / total) * 100) : 0
    return { total, succeeded, running, failed, pending, percent }
  }
  const timeline = status.timeline ?? []
  const total = timeline.length
  const succeeded = timeline.filter((s) => s.status === 'succeeded').length
  const running = timeline.filter((s) => s.status === 'running').length
  const failed = timeline.filter((s) =>
    ['failed', 'timed_out', 'compensated', 'compensation_failed'].includes(s.status),
  ).length
  const pending = timeline.filter((s) => s.status === 'pending').length
  const percent = total > 0 ? Math.round((succeeded / total) * 100) : 0
  return { total, succeeded, running, failed, pending, percent }
}

/**
 * Fallback synthesis when an older status payload does not carry `components[]`.
 */
export function resolveDisplayedComponents(
  status: InstanceStatusView | null,
  instance: InstanceView | null,
): ComponentStatusView[] {
  if (status?.components && status.components.length > 0) {
    return status.components
  }
  const nodes: NodeStatusView[] =
    status && status.nodes.length > 0
      ? status.nodes
      : (instance?.nodes ?? []).map((n) => ({
          node: n,
          state: instance?.state === 'active' ? 'succeeded' : 'pending',
          steps: 0,
          succeeded: 0,
          failed: 0,
        }))
  return nodes.map((n) => ({
    id: n.node,
    name: n.node,
    kind: 'node',
    state: n.state,
    node_type: n.node_type ?? null,
    role: n.role ?? null,
    plane: n.plane ?? null,
    image: null,
    definition_id: null,
    definition_version: null,
    current_stage: n.current_stage ?? null,
    current_operation: n.current_operation ?? null,
    steps: n.steps,
    succeeded: n.succeeded,
    running: n.state === 'running' ? Math.max(1, n.steps - n.succeeded - n.failed) : 0,
    failed: n.failed,
    pending: n.state === 'pending' ? Math.max(0, n.steps - n.succeeded - n.failed) : 0,
    progress_percent: n.steps > 0 ? Math.round((n.succeeded / n.steps) * 100) : 0,
    started_at: null,
    updated_at: null,
    duration_seconds: null,
    error_code: n.error_code ?? null,
    operator_action: null,
    stages: [],
    step_ids: [],
    connected_to: [],
  }))
}

export function filterComponents(
  components: ComponentStatusView[],
  filter: ComponentFilterKind,
  stageFilter: string | null = null,
): ComponentStatusView[] {
  return components.filter((c) => {
    if (filter === 'node' && c.kind !== 'node') return false
    if (filter === 'network_platform' && c.kind === 'node') return false
    if (filter === 'failed' && c.state !== 'failed') return false
    if (filter === 'running' && c.state !== 'running') return false
    if (stageFilter) {
      const inStage =
        c.stages.some((st) => st.stage === stageFilter) || c.current_stage === stageFilter
      if (!inStage) return false
    }
    return true
  })
}

export function filterTimelineSteps(
  timeline: StepView[],
  opts: { componentId?: string | null; stage?: string | null; status?: string | null },
): StepView[] {
  return timeline.filter((step) => {
    if (opts.componentId) {
      const matched =
        step.component_id === opts.componentId ||
        step.target === opts.componentId ||
        (step.target !== null && step.target.startsWith(`${opts.componentId}:`))
      if (!matched) return false
    }
    if (opts.stage && step.stage !== opts.stage) return false
    if (opts.status && step.status !== opts.status) return false
    return true
  })
}
