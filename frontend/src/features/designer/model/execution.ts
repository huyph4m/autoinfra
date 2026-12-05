/**
 * Pure, deterministic helpers for in-canvas launch eligibility, variable & time-window validation,
 * T50 integration pre-flight checks, SSE per-node step state projection, execution timeline &
 * compensation reconstruction, lifecycle operation gates, and secret-safe diagnostic sanitisation
 * (T61; invariants 1, 3, 4, 8, 12, 13, 16).
 */
import { isSecretRefString, looksLikeSecretMaterial } from '../../../shell'
import type {
  ConnectionView,
  ExecutionView,
  InstanceEventView,
  InstanceStatusView,
  InstanceView,
  IntegrationView,
  NodeStatusView,
  NodeStepState,
  OperatorActionView,
  ScenarioView,
  StepView,
  TopoNode,
} from './types'

const CREDENTIAL_KEY_RE =
  /(?:^|[_.-])(secret|password|passwd|pwd|token|api[_-]?key|private[_-]?key|credential|psk|auth[_-]?key)(?:$|[_.-])/i

const NON_COMPUTE_NODE_TYPES = new Set(['network', 'switch', 'router', 'external_enclave'])

const FAILED_STEP_STATUSES = new Set([
  'failed',
  'timed_out',
  'compensated',
  'compensation_failed',
])

const HEADER_LAUNCH_ROLES = new Set([
  'range_operator',
  'trainer',
  'evaluator',
  'tenant_admin',
  'platform_admin',
])

const HEADER_RESET_ROLES = new Set(['range_operator', 'trainer'])
const HEADER_EXTEND_ROLES = new Set(['range_operator', 'tenant_admin', 'platform_admin'])
const HEADER_TEARDOWN_ROLES = new Set([
  'range_operator',
  'trainer',
  'evaluator',
  'tenant_admin',
  'platform_admin',
])
const HEADER_APPROVE_ROLES = new Set(['range_operator', 'tenant_admin'])

export interface PermissionSnapshot {
  authenticated: boolean
  nonProductionHeaderMode: boolean
  headerRoles: readonly string[]
  permissions: readonly string[]
  conditionalPermissions: readonly string[]
}

export interface LaunchGateEvaluation {
  enabled: boolean
  reason: string
  revisionId: string | null
}

export interface ActionAvailability {
  enabled: boolean
  reason: string
}

export interface InstanceActionsEvaluation {
  suspend: ActionAvailability
  resume: ActionAvailability
  extend: ActionAvailability
  reset: ActionAvailability
  teardown: ActionAvailability
  forceCleanup: ActionAvailability
}

export interface NodeRuntimeOverlay {
  nodeId: string
  state: NodeStepState
  lifecycleBadge: string
  steps: number
  succeeded: number
  failed: number
  errorCode: string | null
  errorMessage: string | null
  failedStepId: string | null
  failedOperation: string | null
  canRedeploy: boolean
  redeployReason: string
}

export interface PreflightAssessment {
  blocked: boolean
  blockReason: string | null
  warnings: string[]
  selectedStatus: string | null
}

export interface ScenarioExecutionRecord {
  key: string
  instanceId: string
  instanceTitle: string
  instanceState: string
  revisionId: string
  execution: ExecutionView
}

export interface CompensationSummary {
  workflowStatus: string
  kind: 'none' | 'compensating' | 'compensated' | 'stopped' | 'teardown_clean' | 'teardown_attention'
  headline: string
  compensatedSteps: StepView[]
  failedCompensations: StepView[]
  residualResources: string[]
  alreadyAbsent: { operation: string; target: string | null }[]
  unverifiedSteps: { operation: string; target: string | null }[]
  reservationReleased: boolean | null
  reconciliationClean: boolean | null
}

export interface ExecutionDetailProjection {
  record: ScenarioExecutionRecord
  nodes: NodeStatusView[]
  steps: StepView[]
  failedSteps: StepView[]
  compensation: CompensationSummary
  operatorActions: OperatorActionView[]
  safeParameters: Record<string, string>
}

export function isCredentialLikeKey(key: string): boolean {
  return CREDENTIAL_KEY_RE.test(key)
}

/**
 * Redact any string that resembles secret material while keeping `secret://` opaque references
 * and plain stable error codes readable (invariants 8, 12, 13).
 */
export function sanitizeRuntimeText(raw: unknown, fallback = ''): string {
  if (raw === null || raw === undefined) return fallback
  const text = String(raw).trim()
  if (!text) return fallback
  if (isSecretRefString(text)) return text
  if (looksLikeSecretMaterial(text)) {
    return '[REDACTED — credential material suppressed]'
  }
  // Redact inline assignment patterns such as `password=...`, `token: ...`, or marker secrets
  if (/(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)\s*[:=]\s*(?!secret:\/\/)\S+/i.test(text)) {
    return '[REDACTED — credential material suppressed]'
  }
  return text
}

/** Screen a key/value map for display so stored or runtime secrets never render in DOM. */
export function sanitizeDisplayMap(input: Record<string, unknown> | undefined | null): Record<string, string> {
  if (!input) return {}
  const out: Record<string, string> = {}
  for (const key of Object.keys(input).sort()) {
    const val = input[key]
    if (val === null || val === undefined) {
      out[key] = '—'
      continue
    }
    const str = typeof val === 'object' ? JSON.stringify(val) : String(val)
    if (isSecretRefString(str)) {
      out[key] = str
    } else if (isCredentialLikeKey(key) || looksLikeSecretMaterial(str)) {
      out[key] = '[redacted]'
    } else {
      out[key] = sanitizeRuntimeText(str)
    }
  }
  return out
}

export function holdsPerm(
  snap: PermissionSnapshot,
  perm: string,
  opts: { allowConditional?: boolean; headerRoleSet?: ReadonlySet<string> } = {},
): boolean {
  if (snap.authenticated) {
    if (snap.permissions.includes(perm)) return true
    if (opts.allowConditional && snap.conditionalPermissions.includes(perm)) return true
    return false
  }
  if (snap.nonProductionHeaderMode && opts.headerRoleSet) {
    return snap.headerRoles.some((r) => opts.headerRoleSet!.has(r))
  }
  return false
}

export function evaluateLaunchGate(params: {
  scenario: ScenarioView | null
  contentDirty: boolean
  inspectedApprovedRevisionId: string | null
  permissions: PermissionSnapshot
}): LaunchGateEvaluation {
  const { scenario, contentDirty, inspectedApprovedRevisionId, permissions } = params

  const canCreateRes = holdsPerm(permissions, 'reservation.create', {
    headerRoleSet: HEADER_LAUNCH_ROLES,
  })
  const canProvision = holdsPerm(permissions, 'range.provision', {
    allowConditional: true,
    headerRoleSet: HEADER_LAUNCH_ROLES,
  })

  if (!canCreateRes || !canProvision) {
    return {
      enabled: false,
      reason:
        'You do not hold permission to launch instances (requires reservation.create and range.provision).',
      revisionId: null,
    }
  }

  if (!scenario) {
    return {
      enabled: false,
      reason: 'Save and approve this scenario before launching an instance.',
      revisionId: null,
    }
  }

  if (scenario.right !== 'use' && scenario.right !== 'edit') {
    return {
      enabled: false,
      reason: 'View-only access on this scenario — launching requires the scenario use right.',
      revisionId: null,
    }
  }

  if (scenario.status === 'archived') {
    return {
      enabled: false,
      reason: 'Archived scenarios cannot be launched.',
      revisionId: null,
    }
  }

  if (!scenario.latest_approved_revision_id) {
    const detail =
      scenario.status === 'in_review'
        ? 'Scenario revision is awaiting approval — approve it before launching.'
        : 'Scenario is an unapproved draft — submit and approve a revision before launching.'
    return {
      enabled: false,
      reason: detail,
      revisionId: null,
    }
  }

  if (contentDirty) {
    return {
      enabled: false,
      reason:
        'Canvas has unsaved topology changes — save and approve a new revision (or undo) before launching.',
      revisionId: null,
    }
  }

  if (scenario.status !== 'approved' && !inspectedApprovedRevisionId) {
    return {
      enabled: false,
      reason:
        'Canvas is showing an unapproved draft — approve this revision or load an approved revision to launch.',
      revisionId: null,
    }
  }

  const targetRev = inspectedApprovedRevisionId ?? scenario.latest_approved_revision_id
  return {
    enabled: true,
    reason: `Launch approved revision (${targetRev})`,
    revisionId: targetRev,
  }
}

export function evaluateInstanceActions(
  instance: InstanceView | null,
  busy: boolean,
  permissions: PermissionSnapshot,
): InstanceActionsEvaluation {
  const unavailable = (reason: string): ActionAvailability => ({ enabled: false, reason })
  if (!instance) {
    const none = unavailable('No active instance selected.')
    return {
      suspend: none,
      resume: none,
      extend: none,
      reset: none,
      teardown: none,
      forceCleanup: none,
    }
  }

  const canReset = holdsPerm(permissions, 'range.reset', {
    allowConditional: true,
    headerRoleSet: HEADER_RESET_ROLES,
  })
  const canExtend = holdsPerm(permissions, 'reservation.extend', {
    allowConditional: true,
    headerRoleSet: HEADER_EXTEND_ROLES,
  })
  const canTeardown = holdsPerm(permissions, 'range.teardown', {
    allowConditional: true,
    headerRoleSet: HEADER_TEARDOWN_ROLES,
  })
  const canApproveRes = holdsPerm(permissions, 'reservation.approve', {
    allowConditional: false,
    headerRoleSet: HEADER_APPROVE_ROLES,
  })

  const state = instance.state

  return {
    suspend: !canReset
      ? unavailable('Requires range.reset permission.')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : state !== 'active'
          ? unavailable(`Instance is ${state}; only active instances can be suspended.`)
          : { enabled: true, reason: 'Suspend all running compute workloads (keeps addresses).' },

    resume: !canReset
      ? unavailable('Requires range.reset permission.')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : state !== 'suspended'
          ? unavailable(`Instance is ${state}; only suspended instances can be resumed.`)
          : { enabled: true, reason: 'Resume suspended workloads with the same addresses.' },

    extend: !canExtend
      ? unavailable('Requires reservation.extend permission.')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : !['active', 'suspended', 'expiring'].includes(state)
          ? unavailable(`Instance is ${state}; cannot extend in this state.`)
          : { enabled: true, reason: 'Extend the reservation time window.' },

    reset: !canReset
      ? unavailable('Requires range.reset permission.')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : state !== 'active'
          ? unavailable(`Instance is ${state}; only active instances can be reset to checkpoint.`)
          : { enabled: true, reason: 'Revert instance workloads to their ready checkpoint.' },

    teardown: !canTeardown
      ? unavailable('Requires range.teardown permission.')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : state === 'archived'
          ? unavailable('Instance is already torn down and archived.')
          : { enabled: true, reason: 'Tear down all recorded resources and archive the instance.' },

    forceCleanup: !(canTeardown && canApproveRes)
      ? unavailable('Requires operator permissions (range.teardown and reservation.approve).')
      : busy
        ? unavailable('An instance operation is currently in progress.')
        : state === 'archived'
          ? unavailable('Instance is already archived.')
          : {
              enabled: true,
              reason: 'Operator force clean-up (requires typing instance ID).',
            },
  }
}

export function variableKindOf(sample: unknown): 'boolean' | 'number' | 'string' | 'secret' | 'list' {
  if (typeof sample === 'boolean') return 'boolean'
  if (typeof sample === 'number') return 'number'
  if (typeof sample === 'string') {
    return isSecretRefString(sample) ? 'secret' : 'string'
  }
  if (Array.isArray(sample)) return 'list'
  return 'string'
}

export interface VariableValidationResult {
  ok: boolean
  values: Record<string, unknown>
  errors: Record<string, string>
  summaryError: string | null
}

/**
 * Validate scenario launch variables against the topology's declared `variables` map and
 * screen against raw secret values (matching `InstanceService._variables` + invariants 8 & 13).
 */
export function validateLaunchVariables(
  declared: Record<string, unknown> | undefined | null,
  candidate: Record<string, unknown>,
): VariableValidationResult {
  const spec = declared ?? {}
  const errors: Record<string, string> = {}
  const values: Record<string, unknown> = {}

  const unknown = Object.keys(candidate)
    .filter((k) => !(k in spec))
    .sort()
  if (unknown.length > 0) {
    for (const k of unknown) {
      errors[k] = `Variable "${k}" is not declared by this scenario.`
    }
    return {
      ok: false,
      values: {},
      errors,
      summaryError: `Scenario does not declare variable(s): ${unknown.join(', ')}.`,
    }
  }

  for (const key of Object.keys(spec).sort()) {
    const defaultVal = spec[key]
    const expectedKind = variableKindOf(defaultVal)
    const raw = key in candidate ? candidate[key] : defaultVal

    if (expectedKind === 'secret' || isCredentialLikeKey(key)) {
      if (typeof raw !== 'string' || !isSecretRefString(raw)) {
        errors[key] = 'Must be a secret:// reference (plaintext credentials are never accepted).'
        continue
      }
      values[key] = raw
      continue
    }

    if (typeof raw === 'string' && looksLikeSecretMaterial(raw) && !isSecretRefString(raw)) {
      errors[key] = 'Value resembles raw credential material; use a secret:// reference instead.'
      continue
    }

    if (expectedKind === 'boolean') {
      if (typeof raw !== 'boolean') {
        errors[key] = 'Expected a boolean (true or false).'
        continue
      }
      values[key] = raw
    } else if (expectedKind === 'number') {
      if (typeof raw !== 'number' || !Number.isFinite(raw)) {
        errors[key] = 'Expected a finite number.'
        continue
      }
      values[key] = raw
    } else if (expectedKind === 'list') {
      if (!Array.isArray(raw)) {
        errors[key] = 'Expected a JSON array.'
        continue
      }
      values[key] = raw
    } else {
      if (typeof raw !== 'string') {
        errors[key] = 'Expected a string value.'
        continue
      }
      values[key] = raw
    }
  }

  const firstErr = Object.values(errors)[0] ?? null
  return {
    ok: Object.keys(errors).length === 0,
    values,
    errors,
    summaryError: firstErr,
  }
}

/**
 * Assess T50 integration health pre-flight status for the chosen connection and platform parts.
 */
export function assessPreflight(
  connectionId: string | null,
  connections: readonly ConnectionView[],
  integrations: readonly IntegrationView[],
): PreflightAssessment {
  const warnings: string[] = []
  let selectedStatus: string | null = null

  if (connectionId) {
    const conn = connections.find((c) => c.id === connectionId)
    if (conn?.status === 'disabled') {
      return {
        blocked: true,
        blockReason: `Connection "${conn.name}" is disabled (new launches fail closed).`,
        warnings,
        selectedStatus: 'disabled',
      }
    }
    const integ = integrations.find((i) => i.id === connectionId)
    if (integ) {
      selectedStatus = integ.maintenance.enabled ? 'maintenance' : integ.status
      if (integ.maintenance.enabled) {
        const why = integ.maintenance.reason ? `: ${sanitizeRuntimeText(integ.maintenance.reason)}` : ''
        return {
          blocked: true,
          blockReason: `Target integration "${integ.name}" is in maintenance mode${why} (code: maintenance).`,
          warnings,
          selectedStatus: 'maintenance',
        }
      }
      if (integ.status === 'down' || integ.status === 'unknown') {
        return {
          blocked: true,
          blockReason: `Target integration "${integ.name}" is ${integ.status} (reason: ${sanitizeRuntimeText(integ.reason)}).`,
          warnings,
          selectedStatus: integ.status,
        }
      }
      if (integ.status === 'degraded') {
        warnings.push(
          `Target integration "${integ.name}" is degraded (${sanitizeRuntimeText(integ.reason)}).`,
        )
      }
    }
  }

  for (const part of integrations) {
    if (part.kind !== 'platform') continue
    if (part.maintenance.enabled || part.status === 'down') {
      const st = part.maintenance.enabled ? 'maintenance' : part.status
      return {
        blocked: true,
        blockReason: `Platform integration "${part.name}" is ${st} (${sanitizeRuntimeText(part.reason)}).`,
        warnings,
        selectedStatus,
      }
    }
    if (part.status === 'degraded') {
      warnings.push(
        `Platform integration "${part.name}" is degraded (${sanitizeRuntimeText(part.reason)}).`,
      )
    }
  }

  return {
    blocked: false,
    blockReason: null,
    warnings,
    selectedStatus,
  }
}

export function nodeOfTarget(target: string | null | undefined, knownNodes: ReadonlySet<string>): string | null {
  if (!target) return null
  const head = target.split(':', 1)[0]
  return knownNodes.has(head) ? head : null
}

export function aggregateNodeStepState(steps: readonly { status: string }[]): NodeStepState {
  if (steps.length === 0) return 'pending'
  if (steps.some((s) => FAILED_STEP_STATUSES.has(s.status))) return 'failed'
  if (steps.every((s) => s.status === 'succeeded')) return 'succeeded'
  if (steps.some((s) => s.status !== 'pending')) return 'running'
  return 'pending'
}

export function isRedeployableNode(
  node: TopoNode | undefined,
  timeline: readonly StepView[],
): boolean {
  if (!node) return false
  if (timeline.length > 0) {
    const hasComputeStep = timeline.some(
      (s) =>
        s.target === node.id &&
        (s.operation === 'compute.vm.create' ||
          s.operation === 'compute.vm.clone' ||
          s.operation === 'compute.container.create'),
    )
    if (hasComputeStep) return true
    const hasAnyStepForNode = timeline.some((s) => s.target?.split(':', 1)[0] === node.id)
    if (hasAnyStepForNode) {
      return !NON_COMPUTE_NODE_TYPES.has(node.type)
    }
  }
  return !NON_COMPUTE_NODE_TYPES.has(node.type)
}

export function describeFailedNodeError(step: StepView | undefined, fallbackCode?: string | null): {
  code: string
  message: string
} {
  const code = sanitizeRuntimeText(step?.error_code ?? fallbackCode ?? 'step_failed', 'step_failed')
  if (!step) {
    return {
      code,
      message: `Node workflow step failed (${code}).`,
    }
  }
  const op = sanitizeRuntimeText(step.operation, 'workflow.step')
  const stage = step.stage ? ` during ${sanitizeRuntimeText(step.stage)}` : ''
  return {
    code,
    message: `Step ${sanitizeRuntimeText(step.step_id)} (${op}) ${step.status.replace(/_/g, ' ')}${stage} [${code}].`,
  }
}

/**
 * Build per-node runtime overlays for the canvas from live status + streamed events, without
 * touching any authoring document state.
 */
export function buildNodeRuntimeOverlays(params: {
  topoNodes: readonly TopoNode[]
  instance: InstanceView | null
  status: InstanceStatusView | null
  streamNodeStates: Readonly<Record<string, NodeStepState>>
  streamSteps: readonly StepView[]
  busy: boolean
  permissions: PermissionSnapshot
}): Record<string, NodeRuntimeOverlay> {
  const { topoNodes, instance, status, streamNodeStates, streamSteps, busy, permissions } = params
  if (!instance) return {}

  const out: Record<string, NodeRuntimeOverlay> = {}
  const knownIds = new Set(topoNodes.map((n) => n.id))
  const timeline = status?.timeline?.length ? status.timeline : streamSteps
  const statusByNode = new Map((status?.nodes ?? []).map((n) => [n.node, n]))

  const canReset = holdsPerm(permissions, 'range.reset', {
    allowConditional: true,
    headerRoleSet: HEADER_RESET_ROLES,
  })
  const instNodes = new Set(instance.nodes ?? [])

  for (const node of topoNodes) {
    const id = node.id
    const mine = timeline.filter((s) => nodeOfTarget(s.target, knownIds) === id)
    const fromStatus = statusByNode.get(id)
    const streamedState = streamNodeStates[id]

    let state: NodeStepState = 'pending'
    if (streamedState) {
      state = streamedState
    } else if (fromStatus && ['pending', 'running', 'succeeded', 'failed'].includes(fromStatus.state)) {
      state = fromStatus.state as NodeStepState
    } else if (mine.length > 0) {
      state = aggregateNodeStepState(mine)
    } else if (instance.state === 'active' || instance.state === 'suspended') {
      state = 'succeeded'
    } else if (instance.state === 'failed') {
      state = 'failed'
    } else if (instance.state === 'launching' || instance.state === 'provisioning') {
      state = 'pending'
    } else if (instance.state === 'archived') {
      state = 'succeeded'
    }

    let lifecycleBadge: string = state
    if (instance.state === 'archived' || instance.state === 'torn_down') {
      lifecycleBadge = 'torn down'
    } else if (instance.state === 'suspended') {
      lifecycleBadge = state === 'failed' ? 'failed' : 'suspended'
    } else if (instance.state === 'tearing_down') {
      lifecycleBadge = 'tearing down'
    } else if (instance.state === 'resetting') {
      lifecycleBadge = 'resetting'
    } else if (instance.state === 'launching' || instance.state === 'provisioning') {
      lifecycleBadge = state === 'succeeded' ? 'ready' : state === 'failed' ? 'failed' : 'provisioning'
    } else if (instance.state === 'active') {
      lifecycleBadge = state === 'failed' ? 'failed' : state === 'running' ? 'running' : 'active'
    }

    const failedStep =
      mine.find((s) => FAILED_STEP_STATUSES.has(s.status)) ??
      (state === 'failed' ? timeline.find((s) => s.target === id && s.error_code) : undefined)

    const diag =
      state === 'failed' ? describeFailedNodeError(failedStep, failedStep?.error_code) : null

    const redeployableKind = isRedeployableNode(node, timeline)
    const inInstance = instNodes.size === 0 || instNodes.has(id)
    const stateAllowsRedeploy = instance.state === 'active' || instance.state === 'degraded'

    let canRedeploy = false
    let redeployReason = ''
    if (!canReset) {
      redeployReason = 'Requires range.reset permission to redeploy a node.'
    } else if (busy) {
      redeployReason = 'Wait for the current operation to finish before redeploying.'
    } else if (!inInstance) {
      redeployReason = 'Node was added after this instance revision was launched.'
    } else if (!stateAllowsRedeploy) {
      redeployReason = `Instance is ${instance.state}; node redeploy requires an active or degraded instance.`
    } else if (!redeployableKind) {
      redeployReason = 'Only compute workload nodes can be individually redeployed.'
    } else {
      canRedeploy = true
      redeployReason = `Remove and recreate ${node.label || node.id} from the compiled plan.`
    }

    out[id] = {
      nodeId: id,
      state,
      lifecycleBadge,
      steps: fromStatus?.steps ?? mine.length,
      succeeded: fromStatus?.succeeded ?? mine.filter((s) => s.status === 'succeeded').length,
      failed: fromStatus?.failed ?? mine.filter((s) => FAILED_STEP_STATUSES.has(s.status)).length,
      errorCode: diag?.code ?? null,
      errorMessage: diag?.message ?? null,
      failedStepId: failedStep?.step_id ?? null,
      failedOperation: failedStep?.operation ?? null,
      canRedeploy,
      redeployReason,
    }
  }

  return out
}

/**
 * Reconstruct the step timeline, per-node step states, compensation summary, and operator actions
 * for a selected execution from `/status`, `/events`, and any recorded job receipt.
 */
export function projectExecutionDetail(params: {
  record: ScenarioExecutionRecord
  instance: InstanceView | null
  topoNodes: readonly TopoNode[]
  status: InstanceStatusView | null
  events: readonly InstanceEventView[]
  jobReceipt?: Record<string, unknown> | null
}): ExecutionDetailProjection {
  const { record, instance, topoNodes, status, events, jobReceipt } = params
  const exec = record.execution
  const nodeIds = instance?.nodes?.length ? instance.nodes : topoNodes.map((n) => n.id)
  const knownNodes = new Set(nodeIds)

  // 1. Resolve steps for this execution (`status` when matching workflow ID, else from `/events`)
  let steps: StepView[] = []
  if (status?.workflow?.id === exec.id && status.timeline.length > 0) {
    steps = status.timeline.map((s) => ({
      ...s,
      error_code: s.error_code ? sanitizeRuntimeText(s.error_code) : null,
    }))
  } else {
    const byStepId = new Map<string, StepView>()
    for (const ev of events) {
      if (ev.kind !== 'step') continue
      const d = ev.data ?? {}
      if (d.workflow_id !== exec.id) continue
      const stepId = typeof d.step_id === 'string' ? d.step_id : ''
      if (!stepId) continue
      const prev = byStepId.get(stepId)
      const st = typeof d.status === 'string' ? d.status : 'pending'
      const errCode = typeof d.error_code === 'string' ? sanitizeRuntimeText(d.error_code) : null
      byStepId.set(stepId, {
        step_id: stepId,
        stage: prev?.stage ?? exec.kind,
        operation: typeof d.operation === 'string' ? d.operation : (prev?.operation ?? exec.kind),
        target: typeof d.node === 'string' ? d.node : (prev?.target ?? null),
        status: st,
        attempts: (prev?.attempts ?? 0) + (st === 'running' ? 1 : 0) || 1,
        started_at: prev?.started_at ?? ev.at,
        updated_at: ev.at,
        error_code: errCode ?? prev?.error_code ?? null,
      })
    }
    steps = Array.from(byStepId.values())
  }

  // 2. Resolve per-node states for this execution
  let nodes: NodeStatusView[] = []
  if (status?.workflow?.id === exec.id && status.nodes.length > 0) {
    nodes = status.nodes
  } else {
    const nodeEventState = new Map<string, NodeStepState>()
    for (const ev of events) {
      if (ev.kind !== 'node') continue
      const d = ev.data ?? {}
      if (d.workflow_id !== exec.id) continue
      const n = typeof d.node === 'string' ? d.node : ''
      const to = typeof d.to === 'string' ? d.to : ''
      if (n && ['pending', 'running', 'succeeded', 'failed'].includes(to)) {
        nodeEventState.set(n, to as NodeStepState)
      }
    }
    nodes = nodeIds.map((nid) => {
      const mine = steps.filter((s) => nodeOfTarget(s.target, knownNodes) === nid)
      const fallbackState: NodeStepState =
        mine.length > 0
          ? aggregateNodeStepState(mine)
          : exec.outcome === 'succeeded'
            ? 'succeeded'
            : exec.outcome === 'failed'
              ? 'failed'
              : 'running'
      return {
        node: nid,
        state: nodeEventState.get(nid) ?? fallbackState,
        steps: mine.length,
        succeeded: mine.filter((s) => s.status === 'succeeded').length,
        failed: mine.filter((s) => FAILED_STEP_STATUSES.has(s.status)).length,
      }
    })
  }

  // 3. Compensation & teardown reconciliation summary
  const compensatedSteps = steps.filter((s) => s.status === 'compensated')
  const failedCompensations = steps.filter((s) => s.status === 'compensation_failed')
  const receipt = jobReceipt ?? {}
  const residualResources = Array.isArray(receipt.residual_resource_ids)
    ? receipt.residual_resource_ids.map((r) => sanitizeRuntimeText(r))
    : []
  const alreadyAbsent = Array.isArray(receipt.already_absent)
    ? (receipt.already_absent as { operation?: string; target?: string | null }[]).map((x) => ({
        operation: sanitizeRuntimeText(x.operation, 'resource'),
        target: x.target ? sanitizeRuntimeText(x.target) : null,
      }))
    : []
  const unverifiedSteps = Array.isArray(receipt.unverified_steps)
    ? (receipt.unverified_steps as { operation?: string; target?: string | null }[]).map((x) => ({
        operation: sanitizeRuntimeText(x.operation, 'step'),
        target: x.target ? sanitizeRuntimeText(x.target) : null,
      }))
    : []
  const reservationReleased =
    typeof receipt.reservation_released === 'boolean' ? receipt.reservation_released : null
  const reconObj =
    receipt.reconciliation && typeof receipt.reconciliation === 'object'
      ? (receipt.reconciliation as { clean?: boolean })
      : null
  const reconciliationClean = typeof reconObj?.clean === 'boolean' ? reconObj.clean : null

  let compKind: CompensationSummary['kind'] = 'none'
  let headline = 'No rollback required — forward steps completed without compensation.'
  if (exec.kind === 'teardown' || exec.kind === 'force_cleanup') {
    if (exec.outcome === 'succeeded' && reconciliationClean !== false && unverifiedSteps.length === 0) {
      compKind = 'teardown_clean'
      headline =
        reservationReleased === false
          ? 'Teardown completed; reservation release pending.'
          : 'Teardown released all recorded resources and reservation cleanly.'
    } else {
      compKind = 'teardown_attention'
      headline = 'Teardown stopped or reported unverified/residual resources requiring review.'
    }
  } else if (exec.status === 'compensating') {
    compKind = 'compensating'
    headline = 'Forward step failed — reverse-order rollback compensation is running.'
  } else if (exec.status === 'compensated' || (compensatedSteps.length > 0 && failedCompensations.length === 0)) {
    compKind = 'compensated'
    headline = `Rolled back ${compensatedSteps.length} committed step(s) cleanly (zero residual resources).`
  } else if (exec.status === 'stopped' || failedCompensations.length > 0) {
    compKind = 'stopped'
    headline = `Stopped with ${failedCompensations.length} failed compensation(s) and ${residualResources.length} residual resource(s).`
  } else if (exec.outcome === 'failed') {
    compKind = 'compensated'
    headline = `Operation failed (${sanitizeRuntimeText(exec.error_code ?? 'failed')}); prior state preserved.`
  }

  // 4. Operator actions (explicit receipt actions + derived recovery guidance for failed steps)
  const failedSteps = steps.filter(
    (s) =>
      s.status === 'failed' ||
      s.status === 'timed_out' ||
      s.status === 'compensation_failed',
  )

  const operatorActions: OperatorActionView[] = []
  if (Array.isArray(receipt.operator_actions)) {
    for (const rawAct of receipt.operator_actions as Partial<OperatorActionView>[]) {
      operatorActions.push({
        step_id: sanitizeRuntimeText(rawAct.step_id, 'step'),
        operation: sanitizeRuntimeText(rawAct.operation, exec.kind),
        code: sanitizeRuntimeText(rawAct.code, 'operator_action_required'),
        detail: sanitizeRuntimeText(rawAct.detail, 'Manual operator review required.'),
        resource_ids: Array.isArray(rawAct.resource_ids)
          ? rawAct.resource_ids.map((r) => sanitizeRuntimeText(r))
          : [],
      })
    }
  }
  if (operatorActions.length === 0 && failedSteps.length > 0) {
    for (const fs of failedSteps) {
      const targetLabel = fs.target ? ` on ${sanitizeRuntimeText(fs.target)}` : ''
      const errCode = sanitizeRuntimeText(fs.error_code ?? exec.error_code ?? 'step_failed')
      operatorActions.push({
        step_id: fs.step_id,
        operation: fs.operation,
        code: errCode,
        detail: `Step ${fs.step_id} (${fs.operation})${targetLabel} ended ${fs.status.replace(/_/g, ' ')} [${errCode}]. Inspect node diagnostics or redeploy/reset if active.`,
        resource_ids: [],
      })
    }
  } else if (operatorActions.length === 0 && exec.outcome === 'failed') {
    const errCode = sanitizeRuntimeText(exec.error_code ?? 'operation_failed')
    operatorActions.push({
      step_id: exec.id,
      operation: exec.kind,
      code: errCode,
      detail: `Execution ${exec.kind} failed with code [${errCode}]. Review parameters or instance state before retrying.`,
      resource_ids: [],
    })
  }

  return {
    record,
    nodes,
    steps,
    failedSteps,
    compensation: {
      workflowStatus: exec.status,
      kind: compKind,
      headline,
      compensatedSteps,
      failedCompensations,
      residualResources,
      alreadyAbsent,
      unverifiedSteps,
      reservationReleased,
      reconciliationClean,
    },
    operatorActions,
    safeParameters: sanitizeDisplayMap(exec.parameters),
  }
}

export function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return 'running…'
  }
  if (seconds < 1) {
    return `${Math.max(1, Math.round(seconds * 1000))}ms`
  }
  if (seconds < 60) {
    return `${seconds.toFixed(1)}s`
  }
  const mins = Math.floor(seconds / 60)
  const rem = Math.round(seconds % 60)
  return `${mins}m ${rem}s`
}

export function toDatetimeLocalValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function defaultLaunchWindow(nowMs = Date.now(), durationHours = 2): {
  startLocal: string
  endLocal: string
} {
  const start = new Date(nowMs)
  const end = new Date(nowMs + durationHours * 3600_000)
  return {
    startLocal: toDatetimeLocalValue(start),
    endLocal: toDatetimeLocalValue(end),
  }
}

export function resolveLaunchWindowIso(
  startLocal: string,
  endLocal: string,
  nowMs = Date.now(),
): { start: string; end: string } | { error: string } {
  const parsedStart = Date.parse(startLocal)
  const parsedEnd = Date.parse(endLocal)
  if (!Number.isFinite(parsedStart) || !Number.isFinite(parsedEnd)) {
    return { error: 'Enter valid start and end timestamps for the reservation window.' }
  }
  if (parsedStart < nowMs - 120_000) {
    return { error: 'Window start cannot be in the past.' }
  }
  const effectiveStartMs =
    parsedStart >= nowMs - 120_000 && parsedStart <= nowMs + 2_000 ? nowMs + 450 : parsedStart
  if (parsedEnd <= effectiveStartMs) {
    return { error: 'Window end must be strictly after window start.' }
  }
  const maxDurationMs = 7 * 24 * 3600_000
  if (parsedEnd - effectiveStartMs > maxDurationMs) {
    return { error: 'Reservation window cannot exceed 7 days.' }
  }
  return {
    start: new Date(effectiveStartMs).toISOString(),
    end: new Date(parsedEnd).toISOString(),
  }
}

export function resolveExtendEndIso(
  newEndLocal: string,
  currentEndIso: string | null | undefined,
  nowMs = Date.now(),
): { newEndIso: string } | { error: string } {
  const parsedEnd = Date.parse(newEndLocal)
  if (!Number.isFinite(parsedEnd)) {
    return { error: 'Choose a valid new window end timestamp.' }
  }
  if (parsedEnd <= nowMs) {
    return { error: 'New window end must be in the future.' }
  }
  if (currentEndIso) {
    const curMs = Date.parse(currentEndIso)
    if (Number.isFinite(curMs) && parsedEnd <= curMs) {
      return { error: 'New window end must be strictly later than the current window end.' }
    }
  }
  return { newEndIso: new Date(parsedEnd).toISOString() }
}
