import { beforeEach, describe, expect, it, vi } from 'vitest'
import { type EventSourceLike, apiClient, authStore } from '../../../shell'
import {
  type PermissionSnapshot,
  assessPreflight,
  buildNodeRuntimeOverlays,
  describeFailedNodeError,
  evaluateInstanceActions,
  evaluateLaunchGate,
  formatDurationSeconds,
  projectExecutionDetail,
  resolveExtendEndIso,
  resolveLaunchWindowIso,
  sanitizeDisplayMap,
  sanitizeRuntimeText,
  toDatetimeLocalValue,
  validateLaunchVariables,
} from '../model/execution'
import { contentKey } from '../model/mapping'
import type {
  ConnectionView,
  ExecutionView,
  InstanceEventView,
  InstanceStatusView,
  InstanceView,
  IntegrationView,
  ScenarioView,
  TopoNode,
} from '../model/types'
import {
  setDesignerEventSourceFactory,
  setDesignerRouteSync,
  useDesigner,
} from '../state/designer'

const OPERATOR_PERMS: PermissionSnapshot = {
  authenticated: true,
  nonProductionHeaderMode: false,
  headerRoles: [],
  permissions: [
    'reservation.create',
    'reservation.extend',
    'reservation.approve',
    'range.provision',
    'range.teardown',
    'range.view',
  ],
  conditionalPermissions: ['range.reset', 'range.connect'],
}

const AUTHOR_PERMS: PermissionSnapshot = {
  authenticated: true,
  nonProductionHeaderMode: false,
  headerRoles: [],
  permissions: ['topology.view', 'topology.edit', 'topology.submit'],
  conditionalPermissions: [],
}

const SAMPLE_NODES: TopoNode[] = [
  {
    id: 'sw-1',
    type: 'switch',
    role: 'forwarding',
    plane: 'lab_data',
    label: 'Core Switch',
    definition: {
      id: 'switch',
      version: '1.0.0',
      digest: 'sha256:1111111111111111111111111111111111111111111111111111111111111111',
    },
    ports: [{ id: 'eth0', type: 'data' }],
    config: { hostname: 'sw-1', mtu: 1500, spanning_tree: true },
  },
  {
    id: 'vm-1',
    type: 'vm',
    role: 'endpoint',
    plane: 'lab_data',
    label: 'Target VM',
    definition: {
      id: 'vm',
      version: '1.0.0',
      digest: 'sha256:2222222222222222222222222222222222222222222222222222222222222222',
    },
    ports: [{ id: 'eth0', type: 'data' }],
    config: { hostname: 'vm-1', template: 'ubuntu-22.04', vcpu: 2 },
  },
]

function makeApprovedScenario(overrides: Partial<ScenarioView> = {}): ScenarioView {
  return {
    id: 'scn_launch01',
    tenant: 'acme',
    project: null,
    owner: 'usr_op',
    title: 'Launchable Range',
    summary: 'Approved scenario',
    tags: ['lab'],
    status: 'approved',
    restore_status: null,
    version: 3,
    layout_version: 2,
    topology_id: 'top_01',
    sharing: { audience: 'tenant', right: 'use', users: [] },
    right: 'edit',
    origin: null,
    created_by: 'usr_op',
    created_at: '2026-12-05T10:00:00Z',
    updated_at: '2026-12-05T10:05:00Z',
    draft_revision_id: null,
    latest_approved_revision_id: 'rev_approved_1',
    approved_number: 1,
    topology_hash: 'sha256:abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789',
    topology: {
      schema_version: 1,
      name: 'Launchable Range',
      nodes: JSON.parse(JSON.stringify(SAMPLE_NODES)),
      links: [
        {
          id: 'l-sw-vm',
          type: 'l2_segment',
          plane: 'lab_data',
          endpoints: [
            { node: 'sw-1', port: 'eth0' },
            { node: 'vm-1', port: 'eth0' },
          ],
        },
      ],
      variables: {
        cohort_size: 2,
        api_token: 'secret://tenants/acme/lab/token',
      },
    },
    layout: {
      nodes: {
        'sw-1': { x: 140, y: 200 },
        'vm-1': { x: 520, y: 200 },
      },
      notes: [{ id: 'note-1', text: 'Keep layout untouched', x: 80, y: 60, color: 'yellow' }],
      view: {},
    },
    validation: {
      ok: true,
      error_count: 0,
      warning_count: 0,
      topology_hash: 'sha256:abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789',
      diagnostics: [],
    },
    ...overrides,
  }
}

class FakeEventSource implements EventSourceLike {
  readyState = 1
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  private listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
  closed = false

  constructor(public readonly url: string) {}

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    let set = this.listeners.get(type)
    if (!set) {
      set = new Set()
      this.listeners.set(type, set)
    }
    set.add(listener)
  }

  removeEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.get(type)?.delete(listener)
  }

  emit(eventType: string, payload: InstanceEventView): void {
    const ev = {
      data: JSON.stringify(payload),
      lastEventId: String(payload.seq),
    } as MessageEvent
    for (const fn of this.listeners.get(eventType) ?? []) {
      fn(ev)
    }
  }

  close(): void {
    this.closed = true
    this.readyState = 2
  }
}

describe('T61 Criterion 1: Launch eligibility gate, variable validation, T50 pre-flight & secret redaction', () => {
  it('enables Launch ONLY for an approved revision when caller holds launch permissions and scenario use/edit right', () => {
    const approved = makeApprovedScenario()

    // Unauthorized author lacking reservation.create / range.provision
    const noPerm = evaluateLaunchGate({
      scenario: approved,
      contentDirty: false,
      inspectedApprovedRevisionId: null,
      permissions: AUTHOR_PERMS,
    })
    expect(noPerm.enabled).toBe(false)
    expect(noPerm.reason).toContain('permission to launch')

    // View-only right on scenario
    const viewOnly = evaluateLaunchGate({
      scenario: makeApprovedScenario({ right: 'view' }),
      contentDirty: false,
      inspectedApprovedRevisionId: null,
      permissions: OPERATOR_PERMS,
    })
    expect(viewOnly.enabled).toBe(false)
    expect(viewOnly.reason).toContain('use right')

    // Unsaved scenario, unapproved draft, in_review, archived
    expect(
      evaluateLaunchGate({
        scenario: null,
        contentDirty: false,
        inspectedApprovedRevisionId: null,
        permissions: OPERATOR_PERMS,
      }).enabled,
    ).toBe(false)

    const draftNoApproved = evaluateLaunchGate({
      scenario: makeApprovedScenario({ status: 'draft', latest_approved_revision_id: null }),
      contentDirty: false,
      inspectedApprovedRevisionId: null,
      permissions: OPERATOR_PERMS,
    })
    expect(draftNoApproved.enabled).toBe(false)
    expect(draftNoApproved.reason).toContain('unapproved draft')

    const inReview = evaluateLaunchGate({
      scenario: makeApprovedScenario({ status: 'in_review', latest_approved_revision_id: null }),
      contentDirty: false,
      inspectedApprovedRevisionId: null,
      permissions: OPERATOR_PERMS,
    })
    expect(inReview.enabled).toBe(false)
    expect(inReview.reason).toContain('awaiting approval')

    // Unsaved dirty edits on canvas block launch
    const dirtyCanvas = evaluateLaunchGate({
      scenario: approved,
      contentDirty: true,
      inspectedApprovedRevisionId: null,
      permissions: OPERATOR_PERMS,
    })
    expect(dirtyCanvas.enabled).toBe(false)
    expect(dirtyCanvas.reason).toContain('unsaved topology changes')

    // Approved clean scenario -> enabled!
    const ok = evaluateLaunchGate({
      scenario: approved,
      contentDirty: false,
      inspectedApprovedRevisionId: null,
      permissions: OPERATOR_PERMS,
    })
    expect(ok.enabled).toBe(true)
    expect(ok.revisionId).toBe('rev_approved_1')

    // Draft v2 scenario while inspecting approved r1 -> enabled for r1!
    const draftInspectingR1 = evaluateLaunchGate({
      scenario: makeApprovedScenario({ status: 'draft', draft_revision_id: 'rev_draft_2' }),
      contentDirty: false,
      inspectedApprovedRevisionId: 'rev_approved_1',
      permissions: OPERATOR_PERMS,
    })
    expect(draftInspectingR1.enabled).toBe(true)
    expect(draftInspectingR1.revisionId).toBe('rev_approved_1')
  })

  it('validates launch variables, enforces secret:// references, and redacts planted secret markers (invariants 8, 12, 13)', () => {
    const declared = {
      cohort_size: 2,
      enable_nat: true,
      banner: 'welcome',
      admin_password: 'secret://tenants/acme/lab/admin',
      subnets: ['10.10.0.0/24'],
    }

    const valid = validateLaunchVariables(declared, {
      cohort_size: 4,
      enable_nat: false,
      banner: 'cohort-a',
      admin_password: 'secret://tenants/acme/lab/rotated',
      subnets: ['10.20.0.0/24'],
    })
    expect(valid.ok).toBe(true)
    expect(valid.values.admin_password).toBe('secret://tenants/acme/lab/rotated')

    // Reject plaintext credential on credential-named key
    const rawCred = validateLaunchVariables(declared, {
      admin_password: 'MARKER_SUPER_SECRET_PASSWORD_99',
    })
    expect(rawCred.ok).toBe(false)
    expect(rawCred.errors.admin_password).toContain('secret://')

    // Reject PEM private key in string variable
    const pemInString = validateLaunchVariables(declared, {
      banner: '-----BEGIN OPENSSH PRIVATE KEY-----\nAAAAB3NzaC1yc2E=',
    })
    expect(pemInString.ok).toBe(false)
    expect(pemInString.errors.banner).toContain('secret://')

    // Reject undeclared variable key
    const undeclared = validateLaunchVariables(declared, { injected_var: 'nope' })
    expect(undeclared.ok).toBe(false)
    expect(undeclared.summaryError).toContain('injected_var')

    // Redaction of runtime error messages and execution parameter maps
    const marker = 'e2e-planted-secret-marker-xyz'
    expect(sanitizeRuntimeText(`adapter failed: password=${marker}`)).not.toContain(marker)
    expect(sanitizeRuntimeText('secret://tenants/acme/vcenter/password')).toBe(
      'secret://tenants/acme/vcenter/password',
    )

    const safeMap = sanitizeDisplayMap({
      node: 'vm-1',
      vcenter_password: marker,
      credential_ref: 'secret://tenants/acme/vcenter/password',
      private_key_blob: '-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg==',
    })
    expect(safeMap.node).toBe('vm-1')
    expect(safeMap.vcenter_password).toBe('[redacted]')
    expect(safeMap.private_key_blob).toBe('[redacted]')
    expect(safeMap.credential_ref).toBe('secret://tenants/acme/vcenter/password')
    expect(JSON.stringify(safeMap)).not.toContain(marker)
  })

  it('evaluates T50 integration pre-flight blocks and degraded warnings fail-closed', () => {
    const connections: ConnectionView[] = [
      { id: 'con_ok', name: 'Healthy Mock', connection_type: 'simulated', status: 'enabled' },
      { id: 'con_off', name: 'Disabled Conn', connection_type: 'simulated', status: 'disabled' },
      { id: 'con_maint', name: 'Maint Conn', connection_type: 'vcenter', status: 'enabled' },
      { id: 'con_deg', name: 'Degraded Conn', connection_type: 'simulated', status: 'enabled' },
    ]
    const integrations: IntegrationView[] = [
      {
        id: 'con_ok',
        kind: 'connection',
        name: 'Healthy Mock',
        connection_type: 'simulated',
        scope: 'tenant',
        status: 'healthy',
        availability: 'healthy',
        reason: 'ok',
        observed_status: 'healthy',
        observed_reason: 'ok',
        latency_ms: 3,
        last_checked_at: '2026-12-05T10:00:00Z',
        next_check_at: null,
        status_since: null,
        consecutive_failures: 0,
        detail: {},
        maintenance: { enabled: false, reason: null, since: null },
        can_manage: true,
      },
      {
        id: 'con_maint',
        kind: 'connection',
        name: 'Maint Conn',
        connection_type: 'vcenter',
        scope: 'tenant',
        status: 'healthy',
        availability: 'maintenance',
        reason: 'maintenance',
        observed_status: 'healthy',
        observed_reason: 'ok',
        latency_ms: 5,
        last_checked_at: '2026-12-05T10:00:00Z',
        next_check_at: null,
        status_since: null,
        consecutive_failures: 0,
        detail: {},
        maintenance: { enabled: true, reason: 'Host upgrade', since: '2026-12-05T09:00:00Z' },
        can_manage: true,
      },
      {
        id: 'con_deg',
        kind: 'connection',
        name: 'Degraded Conn',
        connection_type: 'simulated',
        scope: 'tenant',
        status: 'degraded',
        availability: 'degraded',
        reason: 'high_latency',
        observed_status: 'degraded',
        observed_reason: 'high_latency',
        latency_ms: 950,
        last_checked_at: '2026-12-05T10:00:00Z',
        next_check_at: null,
        status_since: null,
        consecutive_failures: 1,
        detail: {},
        maintenance: { enabled: false, reason: null, since: null },
        can_manage: true,
      },
    ]

    expect(assessPreflight('con_off', connections, integrations).blocked).toBe(true)
    const maint = assessPreflight('con_maint', connections, integrations)
    expect(maint.blocked).toBe(true)
    expect(maint.blockReason).toContain('maintenance')

    const deg = assessPreflight('con_deg', connections, integrations)
    expect(deg.blocked).toBe(false)
    expect(deg.warnings[0]).toContain('degraded')

    expect(assessPreflight('con_ok', connections, integrations)).toEqual({
      blocked: false,
      blockReason: null,
      warnings: [],
      selectedStatus: 'healthy',
    })
  })

  it('validates launch and extend time windows deterministically', () => {
    const now = Date.parse('2026-12-05T12:00:00Z')
    const local13 = toDatetimeLocalValue(new Date('2026-12-05T13:00:00Z'))
    const local14 = toDatetimeLocalValue(new Date('2026-12-05T14:00:00Z'))
    const local16 = toDatetimeLocalValue(new Date('2026-12-05T16:00:00Z'))
    expect(resolveLaunchWindowIso(local14, local13, now)).toHaveProperty('error')
    expect(resolveExtendEndIso(local13, '2026-12-05T14:00:00Z', now)).toHaveProperty('error')
    const okExt = resolveExtendEndIso(local16, '2026-12-05T14:00:00Z', now)
    expect('newEndIso' in okExt).toBe(true)
  })
})

describe('T61 Criterion 2: Executions detail projection, compensation receipts & operator actions', () => {
  it('projects per-node states, rollback compensation, teardown reconciliation, and failed-step operator actions', () => {
    const exec: ExecutionView = {
      id: 'wf_prov_fail',
      kind: 'provision',
      status: 'compensated',
      outcome: 'failed',
      actor: 'usr_op',
      started_at: '2026-12-05T10:00:00Z',
      finished_at: '2026-12-05T10:00:04.200Z',
      duration_seconds: 4.2,
      steps: 2,
      error_code: 'adapter_timeout',
      parameters: { secret_token: 'RAW_SECRET_999', target: 'vm-1' },
    }
    const events: InstanceEventView[] = [
      {
        seq: 1,
        at: '2026-12-05T10:00:01Z',
        kind: 'step',
        name: 'step',
        data: {
          workflow_id: 'wf_prov_fail',
          step_id: 's-1',
          operation: 'network.segment.create',
          status: 'compensated',
          node: 'sw-1',
        },
      },
      {
        seq: 2,
        at: '2026-12-05T10:00:02Z',
        kind: 'step',
        name: 'step',
        data: {
          workflow_id: 'wf_prov_fail',
          step_id: 's-2',
          operation: 'compute.vm.clone',
          status: 'timed_out',
          node: 'vm-1',
          error_code: 'adapter_timeout',
        },
      },
    ]

    const detail = projectExecutionDetail({
      record: {
        key: 'ins_1::wf_prov_fail',
        instanceId: 'ins_1',
        instanceTitle: 'Run 1',
        instanceState: 'degraded',
        revisionId: 'rev_approved_1',
        execution: exec,
      },
      instance: null,
      topoNodes: SAMPLE_NODES,
      status: null,
      events,
      jobReceipt: null,
    })

    expect(formatDurationSeconds(exec.duration_seconds)).toBe('4.2s')
    expect(detail.compensation.kind).toBe('compensated')
    expect(detail.compensation.compensatedSteps).toHaveLength(1)
    expect(detail.failedSteps).toHaveLength(1)
    expect(detail.operatorActions).toHaveLength(1)
    expect(detail.operatorActions[0].code).toBe('adapter_timeout')
    expect(detail.safeParameters.secret_token).toBe('[redacted]')
    expect(detail.safeParameters.target).toBe('vm-1')
  })
})

describe('T61 Criteria 1, 3, 4 & 5: Live SSE node step states, lifecycle operations, failed-node redeploy & strict display-only canvas state', () => {
  const d = useDesigner()
  let latestSource: FakeEventSource | null = null

  beforeEach(() => {
    vi.restoreAllMocks()
    setDesignerRouteSync(() => {})
    latestSource = null
    setDesignerEventSourceFactory((url) => {
      latestSource = new FakeEventSource(url)
      return latestSource
    })
    d.newScenario(false)
    apiClient.configure({
      getCsrfToken: () => 'csrf-t61',
      getActiveTenant: () => 'acme',
    })
  })

  it('streams live node step states, surfaces failed node diagnostics + redeploy, runs confirmed lifecycle ops with Idempotency-Key, and NEVER mutates topology_hash, dirty flags, or layout', async () => {
    const approvedScn = makeApprovedScenario()
    const instanceRecord: InstanceView = {
      id: 'ins_live01',
      tenant: 'acme',
      project: null,
      owner: 'usr_op',
      title: 'Canvas Launch Run',
      scenario_id: approvedScn.id,
      revision_id: 'rev_approved_1',
      state: 'provisioning',
      window_start: '2026-12-05T10:00:00Z',
      window_end: '2026-12-05T12:00:00Z',
      expires_at: '2026-12-05T12:00:00Z',
      extensions: 0,
      connection: null,
      reservation_id: 'res_01',
      range_id: 'rng_01',
      nodes: ['sw-1', 'vm-1'],
      shared_with: [],
      warnings: [],
      approval_rules: ['launch.auto_approve.standard_training'],
      variables: { cohort_size: 2, api_token: 'secret://tenants/acme/lab/token' },
      created_by: 'usr_op',
      created_at: '2026-12-05T10:00:00Z',
      updated_at: '2026-12-05T10:00:00Z',
      archived_at: null,
    }

    let currentStatus: InstanceStatusView = {
      instance_id: 'ins_live01',
      state: 'provisioning',
      window_start: instanceRecord.window_start,
      window_end: instanceRecord.window_end,
      nodes: [
        { node: 'sw-1', state: 'pending', steps: 1, succeeded: 0, failed: 0 },
        { node: 'vm-1', state: 'pending', steps: 1, succeeded: 0, failed: 0 },
      ],
      timeline: [],
      workflow: { id: 'wf_prov_1', kind: 'provision', status: 'running' },
      operation_in_progress: null,
    }

    const executionsList: ExecutionView[] = [
      {
        id: 'wf_prov_1',
        kind: 'provision',
        status: 'succeeded',
        outcome: 'succeeded',
        actor: 'usr_op',
        started_at: '2026-12-05T10:00:00Z',
        finished_at: '2026-12-05T10:00:01Z',
        duration_seconds: 1.0,
        steps: 2,
        error_code: null,
        parameters: {},
      },
    ]

    const seenIdempotencyKeys: Array<{ path: string; key: string | null }> = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = new Headers(init?.headers)

      if (url === '/api/v1/auth/sign-in' && method === 'POST') {
        return new Response(
          JSON.stringify({
            user: {
              id: 'usr_op',
              login: 'operator',
              display_name: 'Owen Operator',
              email: null,
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: null,
              last_activity_at: null,
            },
            expires_at: '2026-12-06T00:00:00Z',
            csrf_token: 'csrf-t61',
            token: null,
          }),
          { status: 200 },
        )
      }
      if (url === '/api/v1/auth/me') {
        return new Response(
          JSON.stringify({
            user: {
              id: 'usr_op',
              login: 'operator',
              display_name: 'Owen Operator',
              email: null,
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: null,
              last_activity_at: null,
            },
            session_id: 'ses_1',
            expires_at: '2026-12-06T00:00:00Z',
            csrf_token: 'csrf-t61',
            roles_by_tenant: { acme: ['range_operator', 'trainer'] },
            active_tenant: 'acme',
          }),
          { status: 200 },
        )
      }
      if (url === '/api/v1/auth/me/effective-permissions') {
        return new Response(
          JSON.stringify({
            user_id: 'usr_op',
            tenant: 'acme',
            permissions: [
              ...OPERATOR_PERMS.permissions.map((p) => ({
                permission: p,
                area: 'ranges',
                description: p,
                conditional: false,
                grants: [],
              })),
              ...OPERATOR_PERMS.conditionalPermissions.map((p) => ({
                permission: p,
                area: 'ranges',
                description: p,
                conditional: true,
                grants: [],
              })),
            ],
            unresolved_roles: [],
            project_assignments: [],
          }),
          { status: 200 },
        )
      }

      if (url === `/api/v1/scenarios/${approvedScn.id}`) {
        return new Response(JSON.stringify(approvedScn), { status: 200 })
      }
      if (url.startsWith(`/api/v1/scenarios/${approvedScn.id}/revisions`)) {
        return new Response(JSON.stringify({ items: [], count: 0 }), { status: 200 })
      }
      if (url.startsWith('/api/v1/instances?') && method === 'GET') {
        return new Response(JSON.stringify({ items: [], count: 0 }), { status: 200 })
      }
      if (url === '/api/v1/instances' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.state = 'degraded'
        currentStatus = {
          instance_id: 'ins_live01',
          state: 'degraded',
          window_start: instanceRecord.window_start,
          window_end: instanceRecord.window_end,
          nodes: [
            { node: 'sw-1', state: 'succeeded', steps: 1, succeeded: 1, failed: 0 },
            { node: 'vm-1', state: 'failed', steps: 1, succeeded: 0, failed: 1 },
          ],
          timeline: [
            {
              step_id: 'step-sw',
              stage: 'network',
              operation: 'network.segment.create',
              target: 'sw-1:eth0',
              status: 'succeeded',
              attempts: 1,
              started_at: '2026-12-05T10:00:00Z',
              updated_at: '2026-12-05T10:00:01Z',
              error_code: null,
            },
            {
              step_id: 'step-vm',
              stage: 'compute',
              operation: 'compute.vm.clone',
              target: 'vm-1',
              status: 'failed',
              attempts: 2,
              started_at: '2026-12-05T10:00:01Z',
              updated_at: '2026-12-05T10:00:02Z',
              error_code: 'adapter_timeout',
            },
          ],
          workflow: { id: 'wf_prov_1', kind: 'provision', status: 'stopped' },
          operation_in_progress: null,
        }
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_launch_1', kind: 'instance.launch', status: 'succeeded' },
            replayed: false,
          }),
          { status: 202 },
        )
      }
      if (url === '/api/v1/instances/ins_live01' && method === 'GET') {
        return new Response(JSON.stringify(instanceRecord), { status: 200 })
      }
      if (url === '/api/v1/instances/ins_live01/status') {
        return new Response(JSON.stringify(currentStatus), { status: 200 })
      }
      if (url.startsWith('/api/v1/instances/ins_live01/events')) {
        return new Response(JSON.stringify({ items: [], count: 0, last_seq: 0 }), { status: 200 })
      }
      if (url.startsWith('/api/v1/instances/ins_live01/executions')) {
        return new Response(JSON.stringify({ items: executionsList, count: executionsList.length }), {
          status: 200,
        })
      }
      if (url === '/api/v1/instances/ins_live01/nodes/vm-1/redeploy' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.state = 'active'
        currentStatus = {
          ...currentStatus,
          state: 'active',
          nodes: [
            { node: 'sw-1', state: 'succeeded', steps: 1, succeeded: 1, failed: 0 },
            { node: 'vm-1', state: 'succeeded', steps: 1, succeeded: 1, failed: 0 },
          ],
          timeline: currentStatus.timeline.map((s) => ({ ...s, status: 'succeeded', error_code: null })),
          workflow: { id: 'op_redeploy_1', kind: 'redeploy', status: 'succeeded' },
        }
        executionsList.push({
          id: 'op_redeploy_1',
          kind: 'redeploy',
          status: 'succeeded',
          outcome: 'succeeded',
          actor: 'usr_op',
          started_at: '2026-12-05T10:01:00Z',
          finished_at: '2026-12-05T10:01:01Z',
          duration_seconds: 1.0,
          steps: 1,
          error_code: null,
          parameters: { node: 'vm-1' },
        })
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_redeploy_1', kind: 'instance.redeploy', status: 'succeeded' },
          }),
          { status: 202 },
        )
      }
      if (url === '/api/v1/instances/ins_live01/suspend' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.state = 'suspended'
        currentStatus = { ...currentStatus, state: 'suspended' }
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_sus_1', kind: 'instance.suspend', status: 'succeeded' },
          }),
          { status: 202 },
        )
      }
      if (url === '/api/v1/instances/ins_live01/resume' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.state = 'active'
        currentStatus = { ...currentStatus, state: 'active' }
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_res_1', kind: 'instance.resume', status: 'succeeded' },
          }),
          { status: 202 },
        )
      }
      if (url === '/api/v1/instances/ins_live01/extend' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.extensions += 1
        instanceRecord.window_end = '2026-12-05T14:00:00Z'
        return new Response(JSON.stringify(instanceRecord), { status: 200 })
      }
      if (url === '/api/v1/instances/ins_live01/reset' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_rst_1', kind: 'instance.reset', status: 'succeeded' },
          }),
          { status: 202 },
        )
      }
      if (url === '/api/v1/instances/ins_live01/teardown' && method === 'POST') {
        seenIdempotencyKeys.push({ path: url, key: headers.get('Idempotency-Key') })
        instanceRecord.state = 'archived'
        instanceRecord.archived_at = '2026-12-05T10:05:00Z'
        currentStatus = {
          ...currentStatus,
          state: 'archived',
          workflow: { id: 'wf_td_1', kind: 'teardown', status: 'succeeded' },
        }
        return new Response(
          JSON.stringify({
            instance: instanceRecord,
            job: { id: 'job_td_1', kind: 'instance.teardown', status: 'succeeded' },
          }),
          { status: 202 },
        )
      }
      if (url.startsWith('/api/v1/jobs/')) {
        return new Response(
          JSON.stringify({
            id: url.split('/').pop(),
            kind: 'instance.op',
            status: 'succeeded',
            subject_type: 'instance',
            subject_id: 'ins_live01',
            requested_by: 'usr_op',
            created_at: '2026-12-05T10:00:00Z',
            updated_at: '2026-12-05T10:00:01Z',
            result: { reservation_released: true, reconciliation: { clean: true } },
          }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({ code: 'not_found', detail: url }), { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    await authStore.signIn('operator', 'Another-Strong-Pass-7')
    await d.loadScenario(approvedScn.id)

    // Snapshot authoring state BEFORE launch & operations (Criterion 5)
    const beforeContentKey = contentKey(d.toDoc())
    const beforeLayoutJson = JSON.stringify(d.toDoc().layout)
    const beforeHash = d.scenario?.topology_hash

    expect(d.launchGate.enabled).toBe(true)

    // Launch from canvas -> opens SSE stream and reflects failed `vm-1` + succeeded `sw-1`
    await d.launchFromCanvas({
      title: 'Canvas Launch Run',
      window: { start: '2026-12-05T10:00:00Z', end: '2026-12-05T12:00:00Z' },
      variables: { cohort_size: 2, api_token: 'secret://tenants/acme/lab/token' },
      connection: null,
    })

    expect(latestSource).toBeTruthy()
    expect(latestSource!.url).toContain('/api/v1/instances/ins_live01/stream')

    // Emit a live SSE node frame (`running`) and verify immediate reactive overlay update
    latestSource!.emit('node', {
      seq: 10,
      at: '2026-12-05T10:00:01Z',
      kind: 'node',
      name: 'node_changed',
      data: { node: 'sw-1', from: 'pending', to: 'running', workflow_id: 'wf_prov_1' },
    })
    expect(d.nodeOverlays['sw-1'].state).toBe('running')

    latestSource!.emit('node', {
      seq: 11,
      at: '2026-12-05T10:00:02Z',
      kind: 'node',
      name: 'node_changed',
      data: { node: 'sw-1', from: 'running', to: 'succeeded', workflow_id: 'wf_prov_1' },
    })
    expect(d.nodeOverlays['sw-1'].state).toBe('succeeded')

    // Criterion 4: `vm-1` is failed with sanitised error & offers redeploy; network switch cannot redeploy
    expect(d.nodeOverlays['vm-1'].state).toBe('failed')
    expect(d.nodeOverlays['vm-1'].errorCode).toBe('adapter_timeout')
    expect(d.nodeOverlays['vm-1'].canRedeploy).toBe(true)
    expect(d.nodeOverlays['sw-1'].canRedeploy).toBe(false)

    // Redeploy failed node `vm-1` -> recovers to `active` / `succeeded`
    expect(await d.redeployNode('vm-1')).toBe(true)
    expect(d.nodeOverlays['vm-1'].state).toBe('succeeded')
    expect(d.activeInstance?.state).toBe('active')

    // Criterion 3: Suspend -> Resume -> Extend -> Reset -> Tear down
    expect(await d.suspendActiveInstance()).toBe(true)
    expect(d.activeInstance?.state).toBe('suspended')
    expect(d.nodeOverlays['vm-1'].lifecycleBadge).toBe('suspended')

    expect(await d.resumeActiveInstance()).toBe(true)
    expect(d.activeInstance?.state).toBe('active')
    expect(d.nodeOverlays['vm-1'].lifecycleBadge).toBe('active')

    expect(await d.extendActiveInstance('2026-12-05T14:00:00Z')).toBe(true)
    expect(d.activeInstance?.extensions).toBe(1)

    expect(await d.resetActiveInstance()).toBe(true)
    expect(await d.teardownActiveInstance('lab finished')).toBe(true)
    expect(d.activeInstance?.state).toBe('archived')
    expect(d.nodeOverlays['vm-1'].lifecycleBadge).toBe('torn down')
    expect(latestSource!.closed).toBe(true)

    // Every mutating call carried a non-empty Idempotency-Key (Invariant 4)
    expect(seenIdempotencyKeys).toHaveLength(7)
    for (const item of seenIdempotencyKeys) {
      expect(item.key).toBeTruthy()
    }

    // Criterion 5: Run state NEVER changed topology_hash, dirty flags, content, or layout!
    expect(d.dirty).toBe(false)
    expect(d.contentDirty).toBe(false)
    expect(d.layoutDirty).toBe(false)
    expect(contentKey(d.toDoc())).toBe(beforeContentKey)
    expect(JSON.stringify(d.toDoc().layout)).toBe(beforeLayoutJson)
    expect(d.scenario?.topology_hash).toBe(beforeHash)

    // Extra unit check for buildNodeRuntimeOverlays & evaluateInstanceActions edge cases
    const archivedActions = evaluateInstanceActions(d.activeInstance, false, OPERATOR_PERMS)
    expect(archivedActions.teardown.enabled).toBe(false)
    expect(archivedActions.suspend.enabled).toBe(false)
    expect(describeFailedNodeError(undefined, 'password=SECRET_VAL').code).not.toContain(
      'SECRET_VAL',
    )
    expect(
      buildNodeRuntimeOverlays({
        topoNodes: SAMPLE_NODES,
        instance: null,
        status: null,
        streamNodeStates: {},
        streamSteps: [],
        busy: false,
        permissions: OPERATOR_PERMS,
      }),
    ).toEqual({})

    await authStore.signOut()
    setDesignerEventSourceFactory(null)
  })
})
