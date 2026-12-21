import { describe, expect, it } from 'vitest'
import {
  type ApiClient,
  type AuthStore,
  IDEMPOTENCY_HEADER,
  createApiClient,
  loadFeaturesFromModules,
} from '../../../shell'
import { createInstancesApi } from '../api'
import instancesFeature from '../register'
import type { ComponentStatusView, InstanceStatusView, InstanceView, StepView } from '../types'
import {
  assertSafeVpnConfig,
  canDownloadVpnConfig,
  canExtendInstance,
  canForceCleanupInstance,
  canOperateRangeState,
  canPerformOrConditional,
  canRequestVpnGrant,
  computeExpiryCountdown,
  computeOverallProgress,
  filterComponents,
  filterTimelineSteps,
  formatComponentKindLabel,
  formatDurationSeconds,
  formatStageLabel,
  resolveDisplayedComponents,
  sanitizeCredentialRef,
} from '../utils'

function stubAuth(opts: {
  userId?: string
  platformAdmin?: boolean
  permissions?: string[]
  conditionalPermissions?: string[]
  roles?: string[]
}): AuthStore {
  const perms = new Set(opts.permissions ?? [])
  const conds = opts.conditionalPermissions ?? []
  const roles = opts.roles ?? []
  return {
    state: {
      status: 'authenticated',
      initialized: true,
      user: {
        id: opts.userId ?? 'usr_op1',
        login: 'operator',
        display_name: 'Range Operator',
        email: null,
        tenants: ['acme'],
        status: 'active',
        platform_admin: Boolean(opts.platformAdmin),
        created_at: '2026-12-05T00:00:00Z',
        last_sign_in_at: null,
        last_activity_at: null,
      },
      sessionId: 'ses_1',
      expiresAt: '2026-12-06T00:00:00Z',
      csrfToken: 'csrf-tok',
      activeTenant: 'acme',
      rolesByTenant: { acme: roles },
      permissions: Array.from(perms),
      conditionalPermissions: conds,
      sessionExpired: false,
      signedOutNotice: false,
      pendingRedirect: null,
      nonProductionHeaderMode: false,
    },
    isAuthenticated: { value: true },
    isPlatformAdmin: { value: Boolean(opts.platformAdmin) },
    activeRoles: { value: roles },
    initialize: async () => {},
    signIn: async () => {
      throw new Error('not implemented')
    },
    signOut: async () => {},
    setActiveTenant: async () => {},
    handleSessionExpired: () => {},
    setPendingRedirect: () => {},
    consumeRedirect: () => '/',
    hasPermission: (p: string) => perms.has(p),
    hasPermissions: (list?: readonly string[], mode: 'all' | 'any' = 'all') => {
      if (!list || list.length === 0) return true
      return mode === 'any' ? list.some((p) => perms.has(p)) : list.every((p) => perms.has(p))
    },
    hasRole: (r: string) => roles.includes(r),
    onSessionExpired: () => () => {},
  }
}

function sampleInstance(overrides: Partial<InstanceView> = {}): InstanceView {
  return {
    id: 'ins_001',
    tenant: 'acme',
    project: null,
    owner: 'usr_op1',
    title: 'Sandbox Run',
    scenario_id: 'scn_001',
    revision_id: 'rev_001',
    state: 'active',
    window_start: '2026-12-05T10:00:00Z',
    window_end: '2026-12-05T12:00:00Z',
    expires_at: '2026-12-05T12:15:00Z',
    extensions: 0,
    connection: null,
    reservation_id: 'res_001',
    range_id: 'rng_001',
    nodes: ['jump-1', 'ws-1'],
    shared_with: [],
    warnings: [],
    approval_rules: ['launch.auto_approve.standard_training'],
    variables: {},
    created_by: 'usr_op1',
    created_at: '2026-12-05T10:00:00Z',
    updated_at: '2026-12-05T10:00:00Z',
    archived_at: null,
    ...overrides,
  }
}

describe('T60 instances feature module, expiry countdowns, secret redaction, and RBAC', () => {
  it('registers /instances and /instances/:id gated by range.view', () => {
    const loaded = loadFeaturesFromModules({
      '../features/instances/register.ts': { default: instancesFeature },
    })
    expect(loaded).toHaveLength(1)
    expect(loaded[0].id).toBe('instances')
    expect(loaded[0].requiredPermissions).toEqual(['range.view'])
    expect(loaded[0].routes.map((r) => r.path)).toEqual(['/instances', '/instances/:id'])
  })

  it('computes live expiry countdowns with threshold warning and expired states (Criterion 6)', () => {
    const now = Date.parse('2026-12-05T10:00:00Z')

    // 3 hours remaining vs 60m threshold -> normal, no warning badge
    const healthy = computeExpiryCountdown('2026-12-05T13:00:00Z', 'active', now, 60)
    expect(healthy.status).toBe('normal')
    expect(healthy.warningBadge).toBe(false)
    expect(healthy.label).toBe('3h 0m 0s')

    // 45 minutes remaining vs 60m threshold -> warning state + warning badge
    const warning = computeExpiryCountdown('2026-12-05T10:45:00Z', 'active', now, 60)
    expect(warning.status).toBe('warning')
    expect(warning.warningBadge).toBe(true)
    expect(warning.tone).toBe('warning')
    expect(warning.label).toBe('45m 0s')

    // Past expiry -> expired danger badge
    const expired = computeExpiryCountdown('2026-12-05T09:59:00Z', 'active', now, 60)
    expect(expired.status).toBe('expired')
    expect(expired.warningBadge).toBe(true)
    expect(expired.tone).toBe('danger')
    expect(expired.label).toBe('Expired')

    // Archived instance -> neutral Archived label, no warning
    const archived = computeExpiryCountdown('2026-12-05T09:59:00Z', 'archived', now, 60)
    expect(archived.status).toBe('archived')
    expect(archived.warningBadge).toBe(false)
    expect(archived.label).toBe('Archived')
  })

  it('enforces secret-reference-only display and refuses raw key material in VPN configs (Invariants 8 & 13)', () => {
    expect(sanitizeCredentialRef('secret://tenants/acme/vpn-peer-1')).toBe(
      'secret://tenants/acme/vpn-peer-1',
    )
    expect(sanitizeCredentialRef('-----BEGIN OPENSSH PRIVATE KEY-----AAAA')).toBe(
      '[REDACTED SECRET MATERIAL]',
    )
    expect(sanitizeCredentialRef('PlainPasswordValue123!')).toBe(
      '[REDACTED NON-REFERENCE CREDENTIAL]',
    )

    const cleanWg = '[Interface]\nAddress = 10.99.0.1/32\n# PrivateKey managed locally\n[Peer]\nAllowedIPs = 10.60.1.5/32\n'
    expect(assertSafeVpnConfig(cleanWg)).toBe(cleanWg)

    const plantedSecret = `${cleanWg}\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC\n`
    expect(() => assertSafeVpnConfig(plantedSecret)).toThrow(/raw key material/i)
  })

  it('evaluates outright and conditional range permissions accurately', () => {
    const trainerAuth = stubAuth({
      userId: 'usr_trainer1',
      permissions: ['range.view', 'range.provision', 'range.teardown'],
      conditionalPermissions: ['range.reset', 'access.request', 'range.connect'],
      roles: ['trainer'],
    })
    const operatorAuth = stubAuth({
      userId: 'usr_op1',
      permissions: [
        'range.view',
        'range.provision',
        'range.teardown',
        'reservation.extend',
        'reservation.approve',
      ],
      conditionalPermissions: ['range.reset', 'access.request', 'range.connect'],
      roles: ['range_operator', 'trainer'],
    })

    const active = sampleInstance({ state: 'active' })
    expect(canPerformOrConditional(trainerAuth, 'range.reset')).toBe(true)
    expect(canOperateRangeState(trainerAuth, active)).toBe(true)
    expect(canExtendInstance(trainerAuth, active)).toBe(false)
    expect(canExtendInstance(operatorAuth, active)).toBe(true)

    // Force clean-up requires BOTH range.teardown AND reservation.approve
    expect(canForceCleanupInstance(trainerAuth, active)).toBe(false)
    expect(canForceCleanupInstance(operatorAuth, active)).toBe(true)

    // VPN config download restricted to own grant identity
    expect(canRequestVpnGrant(operatorAuth, active)).toBe(true)
    expect(canDownloadVpnConfig(operatorAuth, 'usr_op1')).toBe(true)
    expect(canDownloadVpnConfig(operatorAuth, 'usr_someone_else')).toBe(false)

    expect(formatDurationSeconds(0.42)).toBe('420ms')
    expect(formatDurationSeconds(12.345)).toBe('12.35s')
    expect(formatDurationSeconds(125)).toBe('2m 5s')
  })

  it('sends Idempotency-Key on every mutating lifecycle operation and polls jobs to completion', async () => {
    const calls: Array<{ method: string; url: string; headers: Record<string, string> }> = []
    let jobReads = 0

    const mockFetch: typeof fetch = async (input, init) => {
      const url = String(input)
      const headers: Record<string, string> = {}
      const rawHeaders = (init?.headers ?? {}) as Record<string, string>
      for (const [k, v] of Object.entries(rawHeaders)) headers[k] = v
      calls.push({ method: init?.method ?? 'GET', url, headers })

      if (url.includes('/jobs/')) {
        jobReads += 1
        return new Response(
          JSON.stringify({
            id: 'op_1',
            kind: 'instance.suspend',
            status: jobReads >= 2 ? 'succeeded' : 'running',
            subject_type: 'instance',
            subject_id: 'ins_001',
            requested_by: 'usr_op1',
            created_at: '2026-12-05T10:00:00Z',
            updated_at: '2026-12-05T10:00:01Z',
            result: { state: 'suspended' },
            error: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }

      return new Response(
        JSON.stringify({
          instance: sampleInstance(),
          job: { id: 'op_1', status: 'queued' },
        }),
        { status: 202, headers: { 'Content-Type': 'application/json' } },
      )
    }

    const client: ApiClient = createApiClient({
      getCsrfToken: () => 'csrf-tok',
      getActiveTenant: () => 'acme',
      fetchImpl: mockFetch,
    })
    const api = createInstancesApi(client)

    await api.extendInstance('ins_001', '2026-12-05T15:00:00Z')
    await api.suspendInstance('ins_001')
    await api.resumeInstance('ins_001')
    await api.resetInstance('ins_001')
    await api.redeployNode('ins_001', 'ws-1')
    await api.teardownInstance('ins_001', 'done')
    await api.forceCleanupInstance('ins_001', 'stuck', 'ins_001')
    await api.issueVpnGrant('res_001', { protocol: 'wireguard', targets: ['jump-1'] })

    expect(calls).toHaveLength(8)
    for (const c of calls) {
      expect(c.headers[IDEMPOTENCY_HEADER]).toBeTruthy()
    }

    const doneJob = await api.waitForJob('op_1', 5000, 5)
    expect(doneJob.status).toBe('succeeded')
    expect(jobReads).toBe(2)
  })

  it('computes stage progress, component filters, and timeline filters for topology monitoring', () => {
    expect(formatStageLabel('access_and_tools')).toBe('Access & Tools')
    expect(formatStageLabel('remove_workloads')).toBe('Remove Workloads')
    expect(formatStageLabel('custom_stage')).toBe('Custom Stage')
    expect(formatComponentKindLabel('node')).toBe('Topology Node')
    expect(formatComponentKindLabel('link')).toBe('Network / Link')
    expect(formatComponentKindLabel('readiness')).toBe('Readiness')

    const components: ComponentStatusView[] = [
      {
        id: 'ws-1',
        name: 'Workstation 1',
        kind: 'node',
        state: 'running',
        node_type: 'vm',
        role: 'target',
        plane: 'lab_data',
        image: 'ubuntu:22.04',
        definition_id: null,
        definition_version: null,
        current_stage: 'bootstrap',
        current_operation: 'compute.workload.power_on',
        steps: 3,
        succeeded: 2,
        running: 1,
        failed: 0,
        pending: 0,
        progress_percent: 67,
        started_at: '2026-12-05T10:00:00Z',
        updated_at: '2026-12-05T10:00:12Z',
        duration_seconds: 12,
        error_code: null,
        operator_action: null,
        stages: [
          {
            stage: 'compute',
            order: 1,
            status: 'succeeded',
            steps: 2,
            succeeded: 2,
            running: 0,
            failed: 0,
            pending: 0,
            started_at: null,
            updated_at: null,
            duration_seconds: 8,
            error_code: null,
          },
          {
            stage: 'bootstrap',
            order: 2,
            status: 'running',
            steps: 1,
            succeeded: 0,
            running: 1,
            failed: 0,
            pending: 0,
            started_at: null,
            updated_at: null,
            duration_seconds: null,
            error_code: null,
          },
        ],
        step_ids: ['s1', 's2', 's3'],
        connected_to: ['lan-1'],
      },
      {
        id: 'readiness:compute',
        name: 'Readiness (compute)',
        kind: 'readiness',
        state: 'failed',
        node_type: null,
        role: null,
        plane: null,
        image: null,
        definition_id: null,
        definition_version: null,
        current_stage: 'readiness',
        current_operation: 'lifecycle.observe',
        steps: 1,
        succeeded: 0,
        running: 0,
        failed: 1,
        pending: 0,
        progress_percent: 0,
        started_at: null,
        updated_at: null,
        duration_seconds: null,
        error_code: 'probe_timeout',
        operator_action: 'Check compute adapter reachability',
        stages: [
          {
            stage: 'readiness',
            order: 1,
            status: 'failed',
            steps: 1,
            succeeded: 0,
            running: 0,
            failed: 1,
            pending: 0,
            started_at: null,
            updated_at: null,
            duration_seconds: null,
            error_code: 'probe_timeout',
          },
        ],
        step_ids: ['s4'],
        connected_to: [],
      },
    ]

    const timeline: StepView[] = [
      {
        step_id: 's1',
        stage: 'compute',
        operation: 'compute.vm.clone',
        target: 'ws-1',
        status: 'succeeded',
        attempts: 1,
        started_at: null,
        updated_at: null,
        error_code: null,
        family: 'compute',
        component_id: 'ws-1',
        duration_seconds: 5,
      },
      {
        step_id: 's3',
        stage: 'bootstrap',
        operation: 'compute.workload.power_on',
        target: 'ws-1',
        status: 'running',
        attempts: 1,
        started_at: null,
        updated_at: null,
        error_code: null,
        family: 'compute',
        component_id: 'ws-1',
        duration_seconds: null,
      },
      {
        step_id: 's4',
        stage: 'readiness',
        operation: 'lifecycle.observe',
        target: null,
        status: 'failed',
        attempts: 2,
        started_at: null,
        updated_at: null,
        error_code: 'probe_timeout',
        family: 'compute',
        component_id: 'readiness:compute',
        duration_seconds: 2,
      },
    ]

    const status: InstanceStatusView = {
      instance_id: 'ins_001',
      state: 'provisioning',
      window_start: null,
      window_end: null,
      nodes: [{ node: 'ws-1', state: 'running', steps: 3, succeeded: 2, failed: 0 }],
      timeline,
      workflow: { id: 'wf_1', kind: 'provision', status: 'running' },
      operation_in_progress: null,
      stages: [
        {
          stage: 'compute',
          order: 1,
          status: 'succeeded',
          steps: 2,
          succeeded: 2,
          running: 0,
          failed: 0,
          pending: 0,
          started_at: null,
          updated_at: null,
          duration_seconds: 8,
          error_code: null,
        },
        {
          stage: 'bootstrap',
          order: 2,
          status: 'running',
          steps: 1,
          succeeded: 0,
          running: 1,
          failed: 0,
          pending: 0,
          started_at: null,
          updated_at: null,
          duration_seconds: null,
          error_code: null,
        },
        {
          stage: 'readiness',
          order: 3,
          status: 'failed',
          steps: 1,
          succeeded: 0,
          running: 0,
          failed: 1,
          pending: 0,
          started_at: null,
          updated_at: null,
          duration_seconds: null,
          error_code: 'probe_timeout',
        },
      ],
      components,
    }

    const overall = computeOverallProgress(status)
    expect(overall).toEqual({
      total: 4,
      succeeded: 2,
      running: 1,
      failed: 1,
      pending: 0,
      percent: 50,
    })

    expect(resolveDisplayedComponents(status, sampleInstance())).toHaveLength(2)
    expect(filterComponents(components, 'node').map((c) => c.id)).toEqual(['ws-1'])
    expect(filterComponents(components, 'network_platform').map((c) => c.id)).toEqual([
      'readiness:compute',
    ])
    expect(filterComponents(components, 'failed').map((c) => c.id)).toEqual(['readiness:compute'])
    expect(filterComponents(components, 'running').map((c) => c.id)).toEqual(['ws-1'])
    expect(filterComponents(components, 'all', 'bootstrap').map((c) => c.id)).toEqual(['ws-1'])

    expect(filterTimelineSteps(timeline, { componentId: 'ws-1' }).map((s) => s.step_id)).toEqual([
      's1',
      's3',
    ])
    expect(filterTimelineSteps(timeline, { stage: 'readiness' }).map((s) => s.step_id)).toEqual([
      's4',
    ])
    expect(filterTimelineSteps(timeline, { status: 'failed' }).map((s) => s.step_id)).toEqual([
      's4',
    ])
  })
})
