import { describe, expect, it } from 'vitest'
import {
  type ApiClient,
  ApiError,
  IDEMPOTENCY_HEADER,
  assertSupportedSchema,
  createApiClient,
  extractSchemaDefaults,
  loadFeaturesFromModules,
  visibleNavGroups,
} from '../../../shell'
import { createAdminApi } from '../api'
import adminFeature from '../register'
import type {
  AuditRecordView,
  ConnectionSettingSpec,
  DefinitionRecordView,
  PermissionSpecView,
  PlatformTemplateEntry,
  UserView,
} from '../types'
import {
  canDeprecatePlatformTemplate,
  connectionSettingsToJsonSchema,
  evaluateDefinitionApproval,
  evaluateDefinitionDeprecation,
  explainPermissionChoice,
  extractConnectionRefusalUsages,
  extractScreeningDiagnostic,
  filterAuditByOutcome,
  findEndpointSetting,
  formatAuditJsonl,
  formatBytes,
  isSoleActivePlatformAdmin,
  parseCommaList,
  validateSecretRefInput,
} from '../utils'

function makeUser(overrides: Partial<UserView> = {}): UserView {
  return {
    id: 'usr_admin1',
    login: 'admin',
    display_name: 'Platform Admin',
    email: 'admin@acme.invalid',
    tenants: ['acme'],
    status: 'active',
    platform_admin: true,
    created_at: '2026-12-05T00:00:00Z',
    last_sign_in_at: '2026-12-05T01:00:00Z',
    last_activity_at: '2026-12-05T02:00:00Z',
    ...overrides,
  }
}

function makeDefinition(overrides: Partial<DefinitionRecordView> = {}): DefinitionRecordView {
  return {
    id: 'ndf_001',
    definition_id: 'custom-vm',
    version: '1.0.0',
    display_name: 'Custom VM',
    category: 'compute',
    kind: 'vm',
    description: 'Tenant VM',
    status: 'in_review',
    visibility: 'tenant',
    scope: 'tenant',
    digest: 'sha256:1111111111111111111111111111111111111111111111111111111111111111',
    package_digest: 'sha256:2222222222222222222222222222222222222222222222222222222222222222',
    ports: [],
    parameter_schema: { type: 'object', properties: {}, additionalProperties: false },
    default_resources: {},
    health_checks: [],
    author: 'usr_author1',
    submitted_by: 'usr_author1',
    approved_by: null,
    deprecated_by: null,
    deprecation_reason: '',
    created_at: '2026-12-05T00:00:00Z',
    updated_at: '2026-12-05T00:00:00Z',
    has_icon: false,
    ...overrides,
  }
}

describe('T63 administration feature registration, RBAC navigation, invariants, and API client', () => {
  it('registers all 7 admin routes + /admin redirect + public /accept-invitation under navGroup admin', () => {
    const features = loadFeaturesFromModules({
      '../features/admin/register.ts': { default: adminFeature },
    })
    expect(features).toHaveLength(1)
    expect(features[0].id).toBe('admin')
    expect(features[0].navGroup).toBe('admin')

    const routePaths = features[0].routes.map((r) => r.path)
    expect(routePaths).toEqual([
      '/admin',
      '/admin/users',
      '/admin/roles',
      '/admin/connections',
      '/admin/health',
      '/admin/definitions',
      '/admin/vpn',
      '/admin/audit',
      '/accept-invitation',
    ])

    const acceptRoute = features[0].routes.find((r) => r.path === '/accept-invitation')
    expect(acceptRoute?.meta?.public).toBe(true)

    // Restricted user holding ONLY `audit.view` sees ONLY Audit Log in the Administration nav group
    const auditOnlyHeld = new Set(['audit.view'])
    const restrictedGroups = visibleNavGroups(features, (perms, mode = 'all') => {
      if (!perms || perms.length === 0) return true
      return mode === 'any'
        ? perms.some((p) => auditOnlyHeld.has(p))
        : perms.every((p) => auditOnlyHeld.has(p))
    })
    expect(restrictedGroups).toHaveLength(1)
    expect(restrictedGroups[0].group).toBe('admin')
    expect(restrictedGroups[0].items.map((i) => i.id)).toEqual(['admin-audit'])

    // Security approver holding ONLY `definition.approve` sees ONLY Node Definitions
    const approverHeld = new Set(['definition.approve'])
    const approverGroups = visibleNavGroups(features, (perms, mode = 'all') => {
      if (!perms || perms.length === 0) return true
      return mode === 'any'
        ? perms.some((p) => approverHeld.has(p))
        : perms.every((p) => approverHeld.has(p))
    })
    expect(approverGroups[0].items.map((i) => i.id)).toEqual(['admin-definitions'])
  })

  it('converts ConnectionType settings into a valid SchemaForm JsonSchemaSubset excluding is_endpoint', () => {
    const specs: ConnectionSettingSpec[] = [
      {
        name: 'endpoint',
        kind: 'string',
        required: true,
        default: null,
        description: 'vCenter URL',
        choices: [],
        is_endpoint: true,
      },
      {
        name: 'username',
        kind: 'string',
        required: true,
        default: null,
        description: 'Service account name',
        choices: [],
        is_endpoint: false,
      },
      {
        name: 'simulate',
        kind: 'string',
        required: false,
        default: 'healthy',
        description: 'Mock probe mode',
        choices: ['healthy', 'degraded', 'down'],
        is_endpoint: false,
      },
      {
        name: 'latency_ms',
        kind: 'integer',
        required: false,
        default: 15,
        description: 'Simulated latency',
        choices: [],
        is_endpoint: false,
      },
    ]

    expect(findEndpointSetting(specs)?.name).toBe('endpoint')
    const schema = connectionSettingsToJsonSchema(specs)
    expect(() => assertSupportedSchema(schema)).not.toThrow()
    expect(Object.keys(schema.properties ?? {})).toEqual(['latency_ms', 'simulate', 'username'])
    expect(schema.required).toEqual(['username'])
    expect(extractSchemaDefaults(schema)).toEqual({
      latency_ms: 15,
      simulate: 'healthy',
    })
  })

  it('enforces write-only secret:// reference rules and blocks v<n> version aliasing (Invariants 8, 13 & T50 finding 8)', () => {
    expect(validateSecretRefInput('secret://tenants/acme/vcenter', true)).toBeNull()
    expect(validateSecretRefInput('', false)).toBeNull()
    expect(validateSecretRefInput('', true)).toContain('required')

    // Rejects literal password / secret material without echoing it
    const marker = 'SuperSecretMarkerValue_99!'
    const errMsg = validateSecretRefInput(`password=${marker}`, true)
    expect(errMsg).toBeTruthy()
    expect(errMsg).not.toContain(marker)

    // Rejects hyphens/underscores in connection segments and v<n> final segment
    expect(validateSecretRefInput('secret://tenants/acme/my-vc', true)).toContain('[a-z0-9]+')
    expect(validateSecretRefInput('secret://tenants/acme/vcenter/v2', true)).toContain('v<n>')
  })

  it('disables restricted and unheld permissions with explicit reasons in custom role builder (Invariant 15)', () => {
    const held = new Set(['role.view', 'role.manage', 'audit.view'])

    const allowedSpec: PermissionSpecView = {
      id: 'audit.view',
      area: 'governance',
      description: 'View audit trail',
      restricted: false,
    }
    expect(explainPermissionChoice(allowedSpec, held)).toEqual({
      selectable: true,
      reason: null,
    })

    const unheldSpec: PermissionSpecView = {
      id: 'connection.manage',
      area: 'connection',
      description: 'Manage connections',
      restricted: false,
    }
    const unheldExplain = explainPermissionChoice(unheldSpec, held)
    expect(unheldExplain.selectable).toBe(false)
    expect(unheldExplain.reason).toContain('does not hold this permission')

    const restrictedSpec: PermissionSpecView = {
      id: 'definition.approve',
      area: 'definition',
      description: 'Approve definitions',
      restricted: true,
    }
    const restrictedExplain = explainPermissionChoice(restrictedSpec, new Set(['definition.approve']))
    expect(restrictedExplain.selectable).toBe(false)
    expect(restrictedExplain.reason).toContain('Approver-grade')
  })

  it('identifies the sole active platform administrator to guard against removal/disable (Invariant 15)', () => {
    const admin1 = makeUser({ id: 'usr_1', login: 'admin1', platform_admin: true, status: 'active' })
    const author = makeUser({ id: 'usr_2', login: 'author', platform_admin: false, status: 'active' })
    expect(isSoleActivePlatformAdmin(admin1, [admin1, author])).toBe(true)

    const admin2 = makeUser({ id: 'usr_3', login: 'admin2', platform_admin: true, status: 'active' })
    expect(isSoleActivePlatformAdmin(admin1, [admin1, admin2, author])).toBe(false)
  })

  it('enforces two-person non-author definition approval and platform-admin deprecation (Invariant 11 & carried T51)', () => {
    const inReview = makeDefinition({
      author: 'usr_author1',
      submitted_by: 'usr_author1',
      status: 'in_review',
    })

    // Author cannot approve even if holding definition.approve
    const selfEval = evaluateDefinitionApproval(inReview, 'usr_author1', true)
    expect(selfEval.canShow).toBe(true)
    expect(selfEval.enabled).toBe(false)
    expect(selfEval.reason).toContain('cannot approve their own')

    // Second user with definition.approve CAN approve
    const secondEval = evaluateDefinitionApproval(inReview, 'usr_approver2', true)
    expect(secondEval.canShow).toBe(true)
    expect(secondEval.enabled).toBe(true)
    expect(secondEval.reason).toBeNull()

    // Second user without definition.approve sees disabled with permission reason
    const noPermEval = evaluateDefinitionApproval(inReview, 'usr_viewer3', false)
    expect(noPermEval.enabled).toBe(false)
    expect(noPermEval.reason).toContain('definition.approve')

    // Platform definition deprecation requires platform_admin + definition.manage
    const platformDef = makeDefinition({ status: 'approved', scope: 'platform' })
    expect(evaluateDefinitionDeprecation(platformDef, false, true).enabled).toBe(false)
    expect(evaluateDefinitionDeprecation(platformDef, true, true).enabled).toBe(true)

    const starterTpl: PlatformTemplateEntry = {
      id: 'web-app-waf-proxy',
      display_name: 'Web App Behind WAF',
      category: 'starter',
      version: 1,
      description: 'Starter template',
      definitions: ['nginx-proxy'],
      status: 'approved',
      deprecated_by: null,
      deprecated_at: null,
      deprecation_reason: '',
    }
    expect(canDeprecatePlatformTemplate(starterTpl, false, true)).toBe(false)
    expect(canDeprecatePlatformTemplate(starterTpl, true, true)).toBe(true)
    expect(
      canDeprecatePlatformTemplate({ ...starterTpl, status: 'deprecated' }, true, true),
    ).toBe(false)
  })

  it('extracts screening diagnostics without leaking secrets and formats dependent connection usages & audit JSONL', () => {
    const marker = 'ghp_1234567890abcdefghijklmnopqrstuvwx1234'
    const secretErr = new ApiError(422, 'package_secret_detected', `password=${marker}`, {
      path: 'iac/main.tf',
      line: 14,
    })
    const diag = extractScreeningDiagnostic(secretErr)
    expect(diag).not.toBeNull()
    expect(diag?.code).toBe('package_secret_detected')
    expect(diag?.path).toBe('iac/main.tf')
    expect(diag?.line).toBe(14)
    expect(diag?.message).not.toContain(marker)

    const inUseErr = new ApiError(409, 'connection_in_use', 'referenced', {
      used_by: [{ kind: 'instance', id: 'ins_01', name: 'Blue Team Lab' }],
      used_by_count: 1,
    })
    const refusal = extractConnectionRefusalUsages(inUseErr)
    expect(refusal).toEqual({
      items: [{ kind: 'instance', id: 'ins_01', name: 'Blue Team Lab', tenant: null }],
      totalCount: 1,
    })

    const records: AuditRecordView[] = [
      {
        sequence: 2,
        record_hash: 'sha256:bbb',
        previous_hash: 'sha256:aaa',
        event: {
          id: 'aud_2',
          timestamp: '2026-12-05T12:01:00Z',
          actor: 'usr_1',
          action: 'rbac.role_create',
          subject_type: 'role',
          subject_id: 'custom_1',
          tenant: 'acme',
          correlation_id: 'cor_2',
          outcome: 'denied',
          details: {},
        },
      },
      {
        sequence: 1,
        record_hash: 'sha256:aaa',
        previous_hash: 'genesis',
        event: {
          id: 'aud_1',
          timestamp: '2026-12-05T12:00:00Z',
          actor: 'usr_1',
          action: 'identity.sign_in',
          subject_type: 'session',
          subject_id: 'ssn_1',
          tenant: 'acme',
          correlation_id: 'cor_1',
          outcome: 'success',
          details: {},
        },
      },
    ]

    expect(filterAuditByOutcome(records, 'denied')).toHaveLength(1)
    const jsonl = formatAuditJsonl(records)
    const lines = jsonl.trim().split('\n')
    expect(lines).toHaveLength(2)
    expect(JSON.parse(lines[0]).sequence).toBe(1)
    expect(JSON.parse(lines[1]).sequence).toBe(2)

    expect(parseCommaList(' acme, globex, acme , ')).toEqual(['acme', 'globex'])
    expect(formatBytes(2048)).toBe('2.0 KiB')
  })

  it('attaches CSRF, tenant, Idempotency-Key, and binary zip headers across admin API calls', async () => {
    const calls: Array<{ method: string; url: string; headers: Record<string, string> }> = []
    const mockFetch: typeof fetch = async (input, init) => {
      const headers: Record<string, string> = {}
      for (const [k, v] of Object.entries((init?.headers ?? {}) as Record<string, string>)) {
        headers[k] = v
      }
      calls.push({ method: init?.method ?? 'GET', url: String(input), headers })
      return new Response(JSON.stringify({ id: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }

    const client: ApiClient = createApiClient({
      getCsrfToken: () => 'csrf-tok-99',
      getActiveTenant: () => 'acme',
      fetchImpl: mockFetch,
    })
    const api = createAdminApi(client)

    await api.inviteUser({ login: 'u1', display_name: 'User One' }, 'platform')
    await api.createRole({ id: 'r1', description: '', permissions: ['audit.view'] })
    await api.createAssignment({ user_id: 'usr_1', role: 'viewer', scope: 'tenant' })
    await api.createConnection({ name: 'Sim', connection_type: 'simulated' })
    await api.importDefinitionArchive(new Uint8Array([80, 75, 3, 4]), 'tenant')
    await api.deprecatePlatformTemplate('web-app-waf-proxy', 'retired')

    expect(calls).toHaveLength(6)
    expect(calls[0].url).toContain('/api/v1/users?scope=platform')
    expect(calls[0].headers[IDEMPOTENCY_HEADER]).toMatch(/^invite-user-/)
    expect(calls[1].headers[IDEMPOTENCY_HEADER]).toMatch(/^create-role-/)
    expect(calls[2].headers[IDEMPOTENCY_HEADER]).toMatch(/^assign-role-/)
    expect(calls[3].headers[IDEMPOTENCY_HEADER]).toMatch(/^create-conn-/)
    expect(calls[4].url).toContain('/api/v1/definitions/import?visibility=tenant')
    expect(calls[4].headers['Content-Type']).toBe('application/zip')
    expect(calls[5].url).toBe('/api/v1/templates/web-app-waf-proxy/deprecate')
    for (const c of calls) {
      expect(c.headers['X-CSRF-Token']).toBe('csrf-tok-99')
      expect(c.headers['X-Cyberrange-Tenant']).toBe('acme')
    }
  })
})
