import { describe, expect, it } from 'vitest'
import {
  type ApiClient,
  type AuthStore,
  IDEMPOTENCY_HEADER,
  assertSupportedSchema,
  createApiClient,
  extractSchemaDefaults,
  loadFeaturesFromModules,
} from '../../../shell'
import { createScenariosApi } from '../api'
import scenariosFeature from '../register'
import type { ScenarioView, TemplateParamSpec } from '../types'
import {
  canApproveScenario,
  canEditScenario,
  canLaunchScenario,
  canSubmitScenario,
  extractEditableScenarioVariables,
  formatDiffChanges,
  parseTagsInput,
  resolveLaunchWindowIso,
  scenarioVariablesToJsonSchema,
  templateParamsToJsonSchema,
  validateTemplateVariables,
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
        id: opts.userId ?? 'usr_author1',
        login: 'author',
        display_name: 'Alice Author',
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

function sampleScenario(overrides: Partial<ScenarioView> = {}): ScenarioView {
  return {
    id: 'scn_001',
    tenant: 'acme',
    project: null,
    owner: 'usr_author1',
    title: 'Segmented Web Lab',
    summary: 'Demo scenario',
    tags: ['waf', 'starter'],
    status: 'draft',
    restore_status: null,
    version: 1,
    layout_version: 0,
    topology_id: 'top_001',
    sharing: { audience: 'tenant', right: 'use', users: [] },
    right: 'edit',
    origin: { kind: 'template', id: 'segmented-network', topology_hash: 'sha256:abc' },
    created_by: 'usr_author1',
    created_at: '2026-12-05T10:00:00Z',
    updated_at: '2026-12-05T10:00:00Z',
    draft_revision_id: 'rev_001',
    latest_approved_revision_id: null,
    approved_number: null,
    topology_hash: 'sha256:abc123',
    topology: {
      name: 'segmented-web',
      nodes: [],
      links: [],
      variables: { template: 'segmented-network', template_version: 1, workstation_count: 2 },
    },
    layout: {},
    validation: { ok: true, error_count: 0, warning_count: 0, topology_hash: 'sha256:abc123', diagnostics: [] },
    ...overrides,
  }
}

describe('T60 scenarios feature module, schema helpers, diff formatting, and RBAC', () => {
  it('registers /scenarios, /scenarios/templates (before :id), and /scenarios/:id with topology.view', () => {
    const loaded = loadFeaturesFromModules({
      '../features/scenarios/register.ts': { default: scenariosFeature },
    })
    expect(loaded).toHaveLength(1)
    expect(loaded[0].id).toBe('scenarios')
    expect(loaded[0].requiredPermissions).toEqual(['topology.view'])
    const paths = loaded[0].routes.map((r) => r.path)
    expect(paths).toEqual(['/scenarios', '/scenarios/templates', '/scenarios/:id'])
    expect(paths.indexOf('/scenarios/templates')).toBeLessThan(paths.indexOf('/scenarios/:id'))
  })

  it('converts template ParamSpec maps to supported JSON Schema and validates bounds & unknown variables', () => {
    const specs: Record<string, TemplateParamSpec> = {
      workstation_count: {
        type: 'integer',
        default: 2,
        min: 1,
        max: 8,
        description: 'Isolated client workstations',
      },
      dut_mode: {
        type: 'enum',
        default: 'routed',
        allowed: ['routed', 'transparent'],
        description: 'Inline appliance mode',
      },
      capture_pcap: {
        type: 'boolean',
        default: false,
      },
    }

    const schema = templateParamsToJsonSchema(specs)
    expect(() => assertSupportedSchema(schema)).not.toThrow()
    const defaults = extractSchemaDefaults(schema)
    expect(defaults).toEqual({
      capture_pcap: false,
      dut_mode: 'routed',
      workstation_count: 2,
    })

    expect(validateTemplateVariables(specs, defaults)).toEqual([])

    // Out-of-range integer rejected
    const tooHigh = validateTemplateVariables(specs, { ...defaults, workstation_count: 99 })
    expect(tooHigh).toContainEqual({
      path: 'workstation_count',
      reason: 'above the maximum of 8',
    })

    // Unknown / undeclared variable rejected
    const unknownVar = validateTemplateVariables(specs, {
      ...defaults,
      undeclared_flag: 'evil',
    })
    expect(unknownVar).toContainEqual({
      path: 'undeclared_flag',
      reason: 'not a declared parameter',
    })
  })

  it('extracts editable scenario variables while stripping internal template metadata keys', () => {
    const declared = {
      template: 'segmented-network',
      template_version: 1,
      workstation_count: 3,
      enable_nat: true,
      banner: 'lab-a',
    }
    const editable = extractEditableScenarioVariables(declared)
    expect(editable).toEqual({
      banner: 'lab-a',
      enable_nat: true,
      workstation_count: 3,
    })
    const schema = scenarioVariablesToJsonSchema(declared)
    expect(() => assertSupportedSchema(schema)).not.toThrow()
    expect(Object.keys(schema.properties ?? {})).toEqual([
      'banner',
      'enable_nat',
      'workstation_count',
    ])
  })

  it('formats topology graph diff entries across nodes, links, variables, and attributes', () => {
    const rows = formatDiffChanges([
      {
        kind: 'added',
        entity: 'node',
        ref: 'ws-3',
        new: { type: 'vm', role: 'endpoint', plane: 'lab_data' },
      },
      {
        kind: 'removed',
        entity: 'link',
        ref: 'lnk-old',
        old: {
          type: 'l2_segment',
          plane: 'lab_data',
          endpoints: [
            { node: 'sw', port: 'p1' },
            { node: 'ws-2', port: 'eth0' },
          ],
        },
      },
      {
        kind: 'changed',
        entity: 'variable',
        ref: 'workstation_count',
        field: 'value',
        old: 2,
        new: 3,
      },
    ])

    expect(rows).toHaveLength(3)
    expect(rows[0]).toMatchObject({
      symbol: '+',
      tone: 'success',
      entityLabel: 'Node',
      refLabel: 'ws-3',
      detail: '(vm, role endpoint, plane lab_data)',
    })
    expect(rows[1]).toMatchObject({
      symbol: '-',
      tone: 'danger',
      entityLabel: 'Link',
      refLabel: 'lnk-old',
      detail: '(l2_segment, plane lab_data, sw:p1 <-> ws-2:eth0)',
    })
    expect(rows[2]).toMatchObject({
      symbol: '~',
      tone: 'warning',
      entityLabel: 'Variable',
      refLabel: 'workstation_count',
      detail: 'value: 2 → 3',
    })
  })

  it('enforces RBAC gating for submit, approve (strict topology.approve), edit, and launch', () => {
    const authorAuth = stubAuth({
      userId: 'usr_author1',
      permissions: ['topology.view', 'topology.edit', 'topology.submit'],
    })
    const operatorAuth = stubAuth({
      userId: 'usr_op1',
      permissions: [
        'topology.view',
        'topology.edit',
        'topology.submit',
        'topology.approve',
        'reservation.create',
        'range.provision',
      ],
    })

    const draft = sampleScenario({ status: 'draft', latest_approved_revision_id: null })
    const inReview = sampleScenario({ status: 'in_review', latest_approved_revision_id: null })
    const approved = sampleScenario({
      status: 'approved',
      draft_revision_id: null,
      latest_approved_revision_id: 'rev_001',
    })

    expect(canApproveScenario(authorAuth)).toBe(false)
    expect(canApproveScenario(operatorAuth)).toBe(true)

    expect(canSubmitScenario(authorAuth, draft)).toBe(true)
    expect(canSubmitScenario(authorAuth, inReview)).toBe(false)
    expect(canSubmitScenario(authorAuth, approved)).toBe(false)

    expect(canLaunchScenario(operatorAuth, draft)).toBe(false)
    expect(canLaunchScenario(authorAuth, approved)).toBe(false)
    expect(canLaunchScenario(operatorAuth, approved)).toBe(true)

    const archived = sampleScenario({ status: 'archived', latest_approved_revision_id: 'rev_001' })
    expect(canEditScenario(authorAuth, archived)).toBe(false)
    expect(canLaunchScenario(operatorAuth, archived)).toBe(false)
  })

  it('parses tags cleanly and nudges immediate launch windows past server clock skew', () => {
    expect(parseTagsInput(' waf, training, waf , , soc ')).toEqual(['waf', 'training', 'soc'])

    const fixedNow = Date.parse('2026-12-05T12:00:30Z')
    // Minute-truncated datetime-local slightly behind fixedNow (12:00:00Z) gets nudged to fixedNow + 1s
    const nudged = resolveLaunchWindowIso('2026-12-05T12:00:00Z', '2026-12-05T14:00:00Z', fixedNow)
    expect('start' in nudged && nudged.start).toBe('2026-12-05T12:00:31.000Z')

    // End before start fails closed
    const invalid = resolveLaunchWindowIso('2026-12-05T14:00:00Z', '2026-12-05T13:00:00Z', fixedNow)
    expect(invalid).toHaveProperty('error')
  })

  it('attaches Idempotency-Key headers on mutating scenario, template, and launch calls', async () => {
    const recorded: Array<{ method: string; url: string; headers: Record<string, string> }> = []
    const mockFetch: typeof fetch = async (input, init) => {
      const headers: Record<string, string> = {}
      const rawHeaders = (init?.headers ?? {}) as Record<string, string>
      for (const [k, v] of Object.entries(rawHeaders)) headers[k] = v
      recorded.push({ method: init?.method ?? 'GET', url: String(input), headers })
      return new Response(JSON.stringify({ id: 'scn_001' }), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      })
    }

    const client: ApiClient = createApiClient({
      getCsrfToken: () => 'csrf-123',
      getActiveTenant: () => 'acme',
      fetchImpl: mockFetch,
    })
    const api = createScenariosApi(client)

    await api.createBlankScenario({ title: 'Blank' })
    await api.instantiateTemplate('single-vm-sandbox', { variables: {}, title: 'From Tpl' })
    await api.approveScenario('scn_001', 'lgtm')
    await api.duplicateScenario('scn_001', 'Copy')

    expect(recorded).toHaveLength(4)
    for (const call of recorded) {
      expect(call.headers[IDEMPOTENCY_HEADER]).toBeTruthy()
      expect(call.headers['X-CSRF-Token']).toBe('csrf-123')
      expect(call.headers['X-Cyberrange-Tenant']).toBe('acme')
    }
  })
})
