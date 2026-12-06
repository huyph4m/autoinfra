import { describe, expect, it } from 'vitest'
import {
  ApiError,
  CSRF_HEADER,
  IDEMPOTENCY_HEADER,
  TENANT_HEADER,
  type AuthStore,
  createApiClient,
  loadFeaturesFromModules,
  visibleNavGroups,
} from '../../../shell'
import { createOperationsApi } from '../api'
import operationsFeature from '../register'
import type { CharterView, RunView, VendorGrantView } from '../types'
import {
  allowedTopologyModesForControl,
  canApproveRun,
  canAttestPocSession,
  canCreateRun,
  canEmergencyDisconnect,
  canLiftQuarantine,
  canStartRun,
  charterApprovalDisabledReason,
  defaultScorecardMeasuresForControl,
  eligibleCharterApproverRoles,
  eligibleRunApproverRoles,
  explainEvidenceValidity,
  formatMeasureValue,
  formatOpsDuration,
  isPocCharterBoundError,
  parseSecretRefInput,
  runApprovalDisabledReason,
  sanitizeOperationsText,
  shortHash,
  vendorGrantApprovalDisabledReason,
} from '../utils'

function stubAuth(opts: {
  userId?: string
  permissions?: string[]
  conditionalPermissions?: string[]
  roles?: string[]
  platformAdmin?: boolean
}): AuthStore {
  const perms = new Set(opts.permissions ?? [])
  const conds = opts.conditionalPermissions ?? []
  const roles = opts.roles ?? []
  return {
    state: {
      status: 'authenticated',
      initialized: true,
      user: {
        id: opts.userId ?? 'usr_eval1',
        login: 'evaluator',
        display_name: 'Evan Evaluator',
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
      csrfToken: 'csrf-token-1',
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

function sampleRun(overrides: Partial<RunView> = {}): RunView {
  return {
    id: 'run_001',
    tenant: 'acme',
    state: 'draft',
    reservation_id: 'res_001',
    range_id: 'rng_001',
    requested_by: 'usr_operator1',
    test_case: { test_case_id: 'tcs_ipsBaselineHttp', variant_id: 'short', number: 1 },
    safety_class: 'controlled_validation',
    manifest_hash: 'sha256:abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789',
    signed: false,
    approval_required_roles: ['range_operator', 'test_owner'],
    approvals: [],
    engines: [],
    end_condition: null,
    stop: null,
    failures: [],
    result: null,
    created_at: '2026-12-05T12:00:00Z',
    updated_at: '2026-12-05T12:00:00Z',
    ...overrides,
  }
}

function sampleCharter(overrides: Partial<CharterView> = {}): CharterView {
  return {
    id: 'poc_001',
    tenant: 'acme',
    title: 'Inline IPS Bake-off Charter',
    control_class: 'ips',
    safety_mode: 'controlled_validation',
    charter_hash: 'sha256:1111222233334444555566667777888899990000aaaabbbbccccddddeeeeffff',
    created_by: 'usr_operator1',
    created_at: '2026-12-05T12:00:00Z',
    approval_request_id: 'apq_001',
    approved: false,
    reasons: ['missing required approvers'],
    required_approver_roles: ['network_approver', 'security_approver'],
    charter: {
      title: 'Inline IPS Bake-off Charter',
      sponsor: 'sponsor-1',
      evaluator: 'usr_eval1',
      control_class: 'ips',
      product: {
        vendor: 'acme',
        product: 'shield',
        version: '7.2.1',
        firmware_version: 'fw-1',
        policy_version: 'pol-1',
      },
      topology_mode: 'inline_transparent',
      scope: { dut_nodes: ['dut'], target_nodes: ['target'] },
      permitted_test_cases: ['tcs_ipsBaselineHttp'],
      scorecard: { version: 'sc-1', measures: ['detection_rate', 'precision'] },
      data_handling: {
        data_class: 'synthetic',
        evidence_retention_days: 90,
        evidence_access: ['usr_eval1'],
        temporary_secret_refs: [{ ref: 'secret://tenants/acme/poc/key' }],
        temporary_licences: ['lic-1'],
      },
      window: { start: '2026-12-05T00:00:00Z', end: '2026-12-10T00:00:00Z' },
      max_run_duration_seconds: 3600,
      safety_mode: 'controlled_validation',
      stop_authority: { primary: 'usr_operator1', deputies: [] },
    },
    ...overrides,
  }
}

describe('T67 Operations feature registration & RBAC visibility', () => {
  it('registers into the shell under navGroup operations without editing shared files', () => {
    const discovered = loadFeaturesFromModules({
      '../features/operations/register.ts': { default: operationsFeature },
    })
    expect(discovered).toHaveLength(1)
    expect(discovered[0].id).toBe('operations')
    expect(discovered[0].navGroup).toBe('operations')
    const paths = discovered[0].routes.map((r) => r.path)
    expect(paths).toContain('/operations/testcases')
    expect(paths).toContain('/operations/runs')
    expect(paths).toContain('/operations/runs/:id')
    expect(paths).toContain('/operations/evidence')
    expect(paths).toContain('/operations/evidence/:runId')
    expect(paths).toContain('/operations/poc')
    expect(paths).toContain('/operations/poc/charters/:id')
  })

  it('filters left-rail navigation strictly by RBAC permissions (Criterion 5)', () => {
    // Restricted user holding only audit.view sees 0 operations items
    const restricted = stubAuth({ permissions: ['audit.view'] })
    const restrictedGroups = visibleNavGroups([operationsFeature], (p, m) =>
      restricted.hasPermissions(p, m),
    )
    expect(restrictedGroups).toHaveLength(0)

    // Scenario author holding testcase.view sees only Test Cases
    const author = stubAuth({ permissions: ['testcase.view'] })
    const authorGroups = visibleNavGroups([operationsFeature], (p, m) =>
      author.hasPermissions(p, m),
    )
    expect(authorGroups).toHaveLength(1)
    expect(authorGroups[0].items.map((i) => i.to)).toEqual(['/operations/testcases'])

    // Pure approver holding run.approve + poc.charter_approve + poc.charter_view sees Evaluation Runs & POC
    const approverOnly = stubAuth({ permissions: ['run.approve', 'poc.charter_view'] })
    expect(canApproveRun(approverOnly)).toBe(true)
    const approverGroups = visibleNavGroups([operationsFeature], (p, m) =>
      approverOnly.hasPermissions(p, m),
    )
    expect(approverGroups[0].items.map((i) => i.to)).toEqual([
      '/operations/runs',
      '/operations/poc',
    ])

    // Control-class blueprint default scorecard measures match plan §7 blueprints
    expect(defaultScorecardMeasuresForControl('ips')).toEqual([
      'detection_rate',
      'enforcement_latency_p95_ms',
      'packet_loss_ratio',
      'target_availability',
    ])
    expect(defaultScorecardMeasuresForControl('ids')).toContain('false_positives')

    // Evaluator holding testcase.view, run.view, evidence.view, poc.charter_view sees all 4
    const evaluator = stubAuth({
      permissions: ['testcase.view', 'run.view', 'evidence.view', 'poc.charter_view'],
    })
    const evalGroups = visibleNavGroups([operationsFeature], (p, m) =>
      evaluator.hasPermissions(p, m),
    )
    expect(evalGroups[0].items.map((i) => i.to)).toEqual([
      '/operations/testcases',
      '/operations/runs',
      '/operations/evidence',
      '/operations/poc',
    ])
  })
})

describe('T67 RBAC, Conditional Range Permissions & Two-Person Non-Self-Approval Guards', () => {
  it('recognizes conditional range permissions for run.create and run.start', () => {
    const operator = stubAuth({
      permissions: ['run.view', 'access.revoke'],
      conditionalPermissions: ['run.create', 'run.start'],
      roles: ['range_operator', 'trainer'],
    })
    expect(canCreateRun(operator)).toBe(true)
    expect(canStartRun(operator)).toBe(true)
    expect(canEmergencyDisconnect(operator)).toBe(true)
    // Operator lacks access.quarantine.lift — cannot lift quarantine!
    expect(canLiftQuarantine(operator)).toBe(false)

    const secApprover = stubAuth({
      permissions: ['access.revoke', 'access.quarantine.lift'],
      roles: ['security_approver'],
    })
    expect(canLiftQuarantine(secApprover)).toBe(true)
  })

  it('enforces two-person non-self-approval and required built-in roles on run manifests', () => {
    const run = sampleRun()

    // Self-approval blocked even when requester holds range_operator
    const requester = stubAuth({
      userId: 'usr_operator1',
      permissions: ['run.approve'],
      roles: ['range_operator'],
    })
    expect(runApprovalDisabledReason(requester, run)).toContain('Self-approval forbidden')

    // Distinct user lacking required role blocked with role explanation
    const wrongRole = stubAuth({
      userId: 'usr_eval1',
      permissions: ['run.approve'],
      roles: ['security_approver'],
    })
    expect(eligibleRunApproverRoles(wrongRole, run)).toEqual([])
    expect(runApprovalDisabledReason(wrongRole, run)).toContain('range_operator, test_owner')

    // Distinct user holding test_owner is eligible
    const testOwner = stubAuth({
      userId: 'usr_approver2',
      permissions: ['run.approve'],
      roles: ['test_owner'],
    })
    expect(eligibleRunApproverRoles(testOwner, run)).toEqual(['test_owner'])
    expect(runApprovalDisabledReason(testOwner, run)).toBeNull()
  })

  it('enforces dual-approver charter guards, vendor grant self-approval block, and vendor attestation block', () => {
    const charter = sampleCharter()
    const author = stubAuth({
      userId: 'usr_operator1',
      permissions: ['poc.charter_approve'],
      roles: ['security_approver'],
    })
    expect(charterApprovalDisabledReason(author, charter)).toContain('Self-approval forbidden')

    const secApprover = stubAuth({
      userId: 'usr_eval1',
      permissions: ['poc.charter_approve'],
      roles: ['security_approver'],
    })
    expect(eligibleCharterApproverRoles(secApprover, charter)).toEqual(['security_approver'])
    expect(charterApprovalDisabledReason(secApprover, charter)).toBeNull()

    // Vendor operator never attests even if named as evaluator on charter (T29 rule)
    const vendorNamed = stubAuth({
      userId: 'usr_eval1',
      roles: ['vendor_operator'],
    })
    expect(canAttestPocSession(vendorNamed, charter)).toBe(false)

    // Vendor grant requester cannot approve own grant
    const grant: VendorGrantView = {
      id: 'agr_1',
      reservation_id: 'res_1',
      charter_id: 'poc_001',
      principal: 'usr_vendor1',
      targets: ['dut'],
      status: 'requested',
      requested_seconds: 600,
      expires_at: null,
      approval_request_id: 'apq_2',
      grant: {},
    }
    const selfVendor = stubAuth({
      userId: 'usr_vendor1',
      permissions: ['poc.charter_approve'],
      roles: ['security_approver'],
    })
    expect(vendorGrantApprovalDisabledReason(selfVendor, grant)).toContain(
      'Self-approval forbidden',
    )
    expect(vendorGrantApprovalDisabledReason(secApprover, grant)).toBeNull()
  })
})

describe('T67 Safety Invariants 5, 8, 13 & POC Session Guidance', () => {
  it('never qualifies tampered, invalid, partial, or failed evidence as pass/fail (Invariant 5)', () => {
    const valid = explainEvidenceValidity('valid', true, [])
    expect(valid.canTreatAsScoredResult).toBe(true)
    expect(valid.tone).toBe('success')

    const tampered = explainEvidenceValidity('valid', false, ['altered:target_health.json'])
    expect(tampered.canTreatAsScoredResult).toBe(false)
    expect(tampered.tone).toBe('danger')
    expect(tampered.headline).toContain('Never Pass/Fail')
    expect(tampered.explanation).toContain('altered:target_health.json')

    for (const bad of ['invalid', 'partial', 'failed'] as const) {
      const summary = explainEvidenceValidity(bad, true, [])
      expect(summary.canTreatAsScoredResult).toBe(false)
      expect(summary.headline).toContain('Never Pass/Fail')
    }
  })

  it('enforces write-only secret:// references and redacts accidental credential material (Invariants 8 & 13)', () => {
    const ok = parseSecretRefInput(
      'secret://tenants/acme/poc/b, secret://tenants/acme/poc/a, secret://tenants/acme/poc/b',
    )
    expect(ok.error).toBeNull()
    expect(ok.refs).toEqual(['secret://tenants/acme/poc/a', 'secret://tenants/acme/poc/b'])

    const bad = parseSecretRefInput('SuperSecretPassword123!')
    expect(bad.error).toContain('secret://')
    expect(bad.refs).toEqual([])

    expect(sanitizeOperationsText('secret://tenants/acme/vcenter')).toBe(
      'secret://tenants/acme/vcenter',
    )
    expect(sanitizeOperationsText('-----BEGIN PRIVATE KEY----- abc')).toBe(
      '[REDACTED CREDENTIAL MATERIAL]',
    )
  })

  it('detects charter-bound /runs errors and maps allowed topology modes per control class', () => {
    const err1 = new ApiError(409, 'poc_session_required', 'bound to POC charter')
    const err2 = new ApiError(409, 'poc_run_requires_session_service', 'POC range')
    const err3 = new ApiError(409, 'range_not_active', 'not active')
    expect(isPocCharterBoundError(err1)).toBe(true)
    expect(isPocCharterBoundError(err2)).toBe(true)
    expect(isPocCharterBoundError(err3)).toBe(false)

    expect(allowedTopologyModesForControl('ids')).toEqual(['passive_tap'])
    expect(allowedTopologyModesForControl('edr')).toEqual(['agent'])
    expect(allowedTopologyModesForControl('ips')).toEqual([
      'inline_transparent',
      'inline_routed',
    ])

    expect(formatMeasureValue('detection_rate', 0.925)).toBe('92.5%')
    expect(formatMeasureValue('alert_latency_p95_ms', 14.2)).toBe('14.2 ms')
    expect(formatMeasureValue('false_positives', 0)).toBe('0')
    expect(formatOpsDuration(150)).toBe('2m 30s')
    expect(shortHash('sha256:0123456789abcdef0123456789abcdef', 10)).toBe('sha256:0123456789…')
  })
})

describe('T67 Operations API Client: Idempotency-Key, CSRF, Tenant Header & Retry-After', () => {
  it('attaches CSRF, Tenant, and Idempotency-Key headers on mutating operations and parses 503 Retry-After', async () => {
    const calls: Array<{ url: string; method: string; headers: Record<string, string>; body: unknown }> = []

    const client = createApiClient({
      getCsrfToken: () => 'csrf-xyz',
      getActiveTenant: () => 'acme',
      fetchImpl: (async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input)
        const headers = (init?.headers ?? {}) as Record<string, string>
        const body = init?.body ? JSON.parse(String(init.body)) : undefined
        calls.push({ url, method: init?.method ?? 'GET', headers, body })

        if (url.endsWith('/evidence/recover')) {
          return new Response(
            JSON.stringify({
              code: 'evidence_store_unavailable',
              detail: 'the evidence store is unavailable; retry once it is back',
            }),
            {
              status: 503,
              headers: {
                'Content-Type': 'application/problem+json',
                'Retry-After': '30',
              },
            },
          )
        }
        return new Response(JSON.stringify({ status: 'resolved', plan_id: 'spl_1', plan: null, unmet: [], rejections: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }) as typeof fetch,
    })

    const api = createOperationsApi(client)
    const res = await api.resolveTestCase('tcs_ipsBaselineHttp', {
      reservation_id: 'res_123',
      variant_id: 'short',
      enforcement_mode: 'observation',
    })
    expect(res.plan_id).toBe('spl_1')
    expect(calls[0].method).toBe('POST')
    expect(calls[0].headers[CSRF_HEADER]).toBe('csrf-xyz')
    expect(calls[0].headers[TENANT_HEADER]).toBe('acme')
    expect(calls[0].headers[IDEMPOTENCY_HEADER]).toMatch(/^tc-resolve-/)

    await expect(api.recoverEvidence('run_001', 'store restored')).rejects.toMatchObject({
      status: 503,
      code: 'evidence_store_unavailable',
      retryAfterSeconds: 30,
    })
    expect(calls[1].headers[IDEMPOTENCY_HEADER]).toMatch(/^ev-recover-/)
  })
})
