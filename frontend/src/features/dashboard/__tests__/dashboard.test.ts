import { createSSRApp, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import {
  TENANT_HEADER,
  type EventSourceLike,
  createApiClient,
  createAuthStore,
  createShellRouter,
  discoverFeatures,
} from '../../../shell'
import DashboardView from '../DashboardView.vue'
import ActiveUsersDrawer from '../components/ActiveUsersDrawer.vue'
import VpnSessionsDrawer from '../components/VpnSessionsDrawer.vue'
import {
  buildTenantQuotaGauges,
  formatCompactCount,
  formatCount,
  formatMemoryMb,
  formatStorageGb,
  formatUtcTimestamp,
  formatWindowSeconds,
} from '../formatters'
import dashboardFeature from '../register'
import {
  createDashboardEventSourceFactory,
  parseSseChunkBuffer,
} from '../sseClient'
import type { DashboardEventView, DashboardSummaryView } from '../types'
import { useDashboardState } from '../useDashboardState'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'content-type': status >= 400 ? 'application/problem+json' : 'application/json',
    },
  })
}

function makeSummaryFixture(overrides: Partial<DashboardSummaryView> = {}): DashboardSummaryView {
  return {
    generated_at: '2026-12-05T12:00:00Z',
    last_seq: 12,
    scope: {
      mode: 'tenant',
      tenant: 'acme',
      available_tenants: ['acme'],
    },
    scenarios: {
      total: 6,
      by_status: {
        approved: 3,
        draft: 2,
        in_review: 1,
        archived: 0,
      },
      recently_changed_count: 2,
      recently_changed: [
        {
          id: 'scn_001',
          tenant: 'acme',
          title: 'Zero Trust Perimeter Lab',
          status: 'approved',
          owner: 'author',
          updated_at: '2026-12-05T11:45:00Z',
        },
        {
          id: 'scn_002',
          tenant: 'acme',
          title: 'Segmented SOC Range',
          status: 'draft',
          owner: 'operator',
          updated_at: '2026-12-05T10:30:00Z',
        },
      ],
    },
    instances: {
      total: 5,
      archived: 2,
      running: 2,
      launching: 1,
      suspended: 1,
      failed: 1,
      expiring_within_24h: 2,
      by_state: {
        active: 2,
        archived: 2,
        failed: 1,
        provisioning: 1,
        suspended: 1,
      },
      by_owner: {
        operator: 3,
        author: 2,
      },
    },
    vpn: {
      total: 2,
      connected: 1,
      gateway_readable: true,
      items: [
        {
          id: 'grt_001',
          tenant: 'acme',
          user: 'operator',
          instance_id: 'ins_001',
          reservation_id: 'res_001',
          connected: true,
          connected_since: '2026-12-05T11:00:00Z',
          last_seen: '2026-12-05T11:59:30Z',
          expires_at: '2026-12-05T16:00:00Z',
        },
        {
          id: 'grt_002',
          tenant: 'acme',
          user: 'author',
          instance_id: 'ins_002',
          reservation_id: 'res_002',
          connected: false,
          connected_since: null,
          last_seen: null,
          expires_at: '2026-12-05T18:00:00Z',
        },
      ],
    },
    active_users: {
      total: 2,
      window_seconds: 900,
      items: [
        {
          id: 'usr_op',
          login: 'operator',
          display_name: 'Owen Operator',
          tenants: ['acme', 'globex'],
          last_activity_at: '2026-12-05T11:59:45Z',
          last_sign_in_at: '2026-12-05T09:00:00Z',
        },
        {
          id: 'usr_au',
          login: 'author',
          display_name: 'Alice Author',
          tenants: ['acme'],
          last_activity_at: '2026-12-05T11:55:00Z',
          last_sign_in_at: '2026-12-05T08:30:00Z',
        },
      ],
    },
    integrations: {
      total: 3,
      healthy: 2,
      degraded: 1,
      down: 0,
      unknown: 0,
      in_maintenance: 1,
      by_status: {
        healthy: 2,
        degraded: 1,
        down: 0,
        unknown: 0,
      },
      items: [
        {
          id: 'int_esxi_1',
          kind: 'connection',
          name: 'lab-vcenter-01',
          connection_type: 'vcenter',
          tenant: 'acme',
          scope: 'tenant',
          status: 'healthy',
          availability: 'available',
          reason: 'ok',
          latency_ms: 14,
          last_checked_at: '2026-12-05T11:59:00Z',
          maintenance: false,
        },
        {
          id: 'int_wg_1',
          kind: 'connection',
          name: 'edge-wg-gw',
          connection_type: 'vpn_gateway',
          tenant: 'acme',
          scope: 'tenant',
          status: 'degraded',
          availability: 'degraded',
          reason: 'cert_expiring_soon',
          latency_ms: 48,
          last_checked_at: '2026-12-05T11:58:00Z',
          maintenance: true,
        },
      ],
    },
    capacity_and_quota: {
      tenants: [
        {
          tenant: 'acme',
          held_reservations: 3,
          limit: {
            vcpu: 500,
            memory_mb: 1_048_576,
            storage_gb: 10_240,
            physical_duts: 10,
            generator_ports: 10,
            licenses: 10,
            access_grants: 20,
          },
          used: {
            vcpu: 120,
            memory_mb: 262_144,
            storage_gb: 2_048,
            physical_duts: 2,
            generator_ports: 4,
            licenses: 3,
            access_grants: 5,
          },
          active_now: {
            vcpu: 80,
            memory_mb: 131_072,
            storage_gb: 1_024,
            physical_duts: 1,
            generator_ports: 2,
            licenses: 2,
            access_grants: 2,
          },
          remaining: {
            vcpu: 380,
            memory_mb: 786_432,
            storage_gb: 8_192,
            physical_duts: 8,
            generator_ports: 6,
            licenses: 7,
            access_grants: 15,
          },
        },
      ],
      sites: [],
    },
    recent_activity: {
      may_view: true,
      total: 2,
      items: [
        {
          sequence: 44,
          id: 'aud_044',
          timestamp: '2026-12-05T11:58:10Z',
          actor: 'operator',
          action: 'instance.provision',
          subject_type: 'instance',
          subject_id: 'ins_001',
          tenant: 'acme',
          outcome: 'success',
          correlation_id: 'cor_001',
        },
      ],
    },
    orphaned_resources: {
      total: 1,
      last_reconciled_at: '2026-12-05T11:50:00Z',
      items: [
        {
          site: 'dc-west',
          resource_id: 'vm-orphan-99',
          kind: 'vm',
          name: 'stale-fw-vm',
          reservation_id: 'res_old',
          range_id: 'rng_old',
          tenant: 'acme',
          reconciled_at: '2026-12-05T11:50:00Z',
        },
      ],
    },
    ...overrides,
  }
}

async function renderWithRouter(component: object, props: Record<string, unknown> = {}): Promise<string> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/dashboard', component: { render: () => h('div') } },
      { path: '/:pathMatch(.*)*', component: { render: () => h('div') } },
    ],
  })
  await router.push('/dashboard')
  await router.isReady()
  const app = createSSRApp({
    render: () => h(component as any, props),
  })
  app.use(router)
  return renderToString(app)
}

describe('T64 feature registration and shell `/` redirect', () => {
  it('auto-discovers dashboard feature under overview navGroup gated by dashboard.view and redirects / accordingly', async () => {
    const discovered = discoverFeatures()
    const found = discovered.find((f) => f.id === 'dashboard')
    expect(found).toBeDefined()
    expect(found?.navGroup).toBe('overview')
    expect(found?.order).toBe(1)
    expect(found?.to).toBe('/dashboard')
    expect(found?.requiredPermissions).toEqual(['dashboard.view'])

    let grantedPerms = ['dashboard.view']
    const client = createApiClient({
      fetchImpl: async (input) => {
        const url = String(input)
        if (url.endsWith('/auth/me')) {
          return jsonResponse(200, {
            user: {
              id: 'usr_1',
              login: 'viewer1',
              display_name: 'Viewer One',
              email: null,
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: null,
              last_activity_at: null,
            },
            session_id: 'ssn_1',
            expires_at: '2026-12-05T18:00:00Z',
            csrf_token: 'csrf-1',
            roles_by_tenant: { acme: ['viewer'] },
            active_tenant: 'acme',
          })
        }
        return jsonResponse(200, {
          user_id: 'usr_1',
          tenant: 'acme',
          permissions: grantedPerms.map((p) => ({
            permission: p,
            area: 'dashboard',
            description: p,
            conditional: false,
            grants: [],
          })),
          unresolved_roles: [],
          project_assignments: [],
        })
      },
    })

    const auth = createAuthStore(client)
    const { router, dispose } = createShellRouter({
      auth,
      features: [dashboardFeature],
      history: createMemoryHistory(),
    })

    await auth.initialize()
    await router.push('/')
    expect(router.currentRoute.value.path).toBe('/dashboard')

    // User without `dashboard.view` lands on `/welcome` and is blocked from `/dashboard`
    grantedPerms = ['audit.view']
    await auth.initialize(true)
    await router.push('/')
    expect(router.currentRoute.value.path).toBe('/welcome')
    await router.push('/dashboard')
    expect(router.currentRoute.value.path).toBe('/forbidden')
    expect(router.currentRoute.value.query.required).toBe('dashboard.view')

    dispose()
  })
})

describe('T64 formatters, quota gauges, and SSE chunk parser', () => {
  it('formats numbers, timestamps, windows, and quota progress gauges cleanly across scales', () => {
    expect(formatCount(0)).toBe('0')
    expect(formatCount(10_000)).toBe('10,000')
    expect(formatCompactCount(9_999)).toBe('9,999')
    expect(formatCompactCount(10_000)).toBe('10K')
    expect(formatCompactCount(1_250_000)).toBe('1.3M')
    expect(formatWindowSeconds(900)).toBe('15m')
    expect(formatWindowSeconds(3600)).toBe('1h')
    expect(formatMemoryMb(262_144)).toBe('256 GB')
    expect(formatMemoryMb(1_048_576)).toBe('1 TB')
    expect(formatStorageGb(2_048)).toBe('2 TB')
    expect(formatUtcTimestamp(null)).toBe('—')
    expect(formatUtcTimestamp('2026-12-05T11:45:00Z')).toBe('2026-12-05 11:45:00 UTC')

    const gauges = buildTenantQuotaGauges(makeSummaryFixture().capacity_and_quota.tenants[0])
    expect(gauges.map((g) => g.key)).toEqual(['vcpu', 'memory_mb', 'storage_gb', 'access_grants'])
    expect(gauges[0]).toMatchObject({
      usedFormatted: '120 vCPU',
      limitFormatted: '500 vCPU',
      percent: 24,
      tone: 'success',
    })

    // Unlimited quota (`limit: null`) renders safely without NaN
    const unlimitedGauges = buildTenantQuotaGauges({
      ...makeSummaryFixture().capacity_and_quota.tenants[0],
      limit: null,
      remaining: null,
    })
    expect(unlimitedGauges[0].limitFormatted).toBe('Unlimited')
    expect(unlimitedGauges[0].percent).toBe(0)
    expect(unlimitedGauges[0].tone).toBe('info')
  })

  it('parses chunked SSE streams and attaches X-Cyberrange-Tenant for multi-tenant sessions', async () => {
    const chunk1 = 'retry: 2000\n\nid: 5\nevent: instance\ndata: {"seq":5,"action":"instance.provision"'
    const p1 = parseSseChunkBuffer(chunk1)
    expect(p1.frames).toEqual([])
    const p2 = parseSseChunkBuffer(`${p1.remainder}}\n\nid: 6\nevent: vpn\ndata: {"seq":6}\n\n`)
    expect(p2.frames).toEqual([
      { id: '5', event: 'instance', data: '{"seq":5,"action":"instance.provision"}' },
      { id: '6', event: 'vpn', data: '{"seq":6}' },
    ])

    let seenHeaderTenant: string | undefined
    let unauthCalls = 0
    const received: Array<{ id: string; data: string }> = []

    const factory = createDashboardEventSourceFactory({
      getActiveTenant: () => 'acme',
      onUnauthorized: () => {
        unauthCalls += 1
      },
      fetchImpl: async (url, init) => {
        const hdrs = (init?.headers ?? {}) as Record<string, string>
        seenHeaderTenant = hdrs[TENANT_HEADER]
        if (String(url).includes('unauth')) {
          return new Response(null, { status: 401 })
        }
        return new Response(
          'retry: 2000\n\nid: 19\nevent: instance\ndata: {"seq":19,"action":"instance.teardown"}\n\n',
          { status: 200, headers: { 'content-type': 'text/event-stream' } },
        )
      },
    })

    const es = factory('/api/v1/dashboard/stream?after=12')
    es.addEventListener('instance', (ev) => {
      received.push({ id: ev.lastEventId, data: String(ev.data) })
    })
    await new Promise((r) => setTimeout(r, 15))
    expect(seenHeaderTenant).toBe('acme')
    expect(received).toEqual([{ id: '19', data: '{"seq":19,"action":"instance.teardown"}' }])
    es.close()

    const es401 = factory('/api/v1/dashboard/stream?unauth=1')
    await new Promise((r) => setTimeout(r, 15))
    expect(unauthCalls).toBe(1)
    es401.close()
  })
})

describe('T64 live stream updates & platform-admin tenant filter (Criteria 2 & 4)', () => {
  it('updates summary figures without reload on SSE instance events and scopes ?tenant= only for platform admins', async () => {
    let runningCount = 1
    let currentSeq = 10
    const summaryUrls: string[] = []
    const streamUrls: string[] = []

    type MockStream = EventSourceLike & {
      emitNamed: (eventType: string, id: string, payload: DashboardEventView) => void
    }
    let activeStream: MockStream | null = null

    const client = createApiClient({
      fetchImpl: async (input) => {
        const url = String(input)
        summaryUrls.push(url)
        const parsedUrl = new URL(url, 'http://127.0.0.1')
        const tenantParam = parsedUrl.searchParams.get('tenant')
        return jsonResponse(
          200,
          makeSummaryFixture({
            last_seq: currentSeq,
            scope: tenantParam
              ? { mode: 'tenant', tenant: tenantParam, available_tenants: ['acme', 'globex'] }
              : { mode: 'platform', tenant: null, available_tenants: ['acme', 'globex'] },
            instances: {
              ...makeSummaryFixture().instances,
              total: runningCount,
              running: runningCount,
            },
          }),
        )
      },
    })

    const auth = createAuthStore(client)
    const dash = useDashboardState({
      client,
      auth,
      fetchInstancePreviews: false,
      createEventSource: (url) => {
        streamUrls.push(url)
        const listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
        const mock: MockStream = {
          readyState: 1,
          onopen: null,
          onmessage: null,
          onerror: null,
          addEventListener(type, fn) {
            const set = listeners.get(type) ?? new Set()
            set.add(fn)
            listeners.set(type, set)
          },
          removeEventListener(type, fn) {
            listeners.get(type)?.delete(fn)
          },
          close() {},
          emitNamed(eventType, id, payload) {
            for (const fn of listeners.get(eventType) ?? []) {
              fn({ lastEventId: id, data: JSON.stringify(payload) } as MessageEvent)
            }
          },
        }
        activeStream = mock
        return mock
      },
    })

    await new Promise((r) => setTimeout(r, 15))
    expect(summaryUrls).toEqual(['/api/v1/dashboard'])
    expect(streamUrls).toEqual(['/api/v1/dashboard/stream?after=10'])
    expect(dash.showTenantFilter.value).toBe(true)
    expect(dash.summary.value?.instances.running).toBe(1)

    // Simulate live instance launch SSE event -> figures update automatically without reload
    runningCount = 2
    currentSeq = 11
    activeStream!.emitNamed('instance', '11', {
      seq: 11,
      at: '2026-12-05T12:01:00Z',
      kind: 'instance',
      action: 'instance.provision',
      subject_type: 'instance',
      subject_id: 'ins_002',
      tenant: 'acme',
      actor: 'operator',
    })
    await new Promise((r) => setTimeout(r, 15))
    expect(dash.summary.value?.instances.running).toBe(2)
    expect(dash.lastStreamEvent.value?.action).toBe('instance.provision')

    // Platform admin selects `globex` -> both summary and stream pass `tenant=globex`, and filter stays visible
    await dash.setTenantFilter('globex')
    expect(summaryUrls[summaryUrls.length - 1]).toBe('/api/v1/dashboard?tenant=globex')
    expect(streamUrls[streamUrls.length - 1]).toBe('/api/v1/dashboard/stream?after=11&tenant=globex')
    expect(dash.showTenantFilter.value).toBe(true)
    expect(dash.summary.value?.scope.tenant).toBe('globex')

    dash.stop()
  })

  it('never shows the tenant filter for a non-admin tenant user', async () => {
    const client = createApiClient({
      fetchImpl: async () => jsonResponse(200, makeSummaryFixture()),
    })
    const auth = createAuthStore(client)
    const dash = useDashboardState({
      client,
      auth,
      fetchInstancePreviews: false,
      createEventSource: () => ({
        readyState: 1,
        onopen: null,
        onmessage: null,
        onerror: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        close: () => {},
      }),
    })

    await new Promise((r) => setTimeout(r, 15))
    expect(dash.showTenantFilter.value).toBe(false)
    const html = await renderWithRouter(DashboardView, { stateOverride: dash })
    expect(html).not.toContain('data-testid="dashboard-tenant-filter"')
    expect(html).toContain('Tenant: acme')
    dash.stop()
  })
})

describe('T64 UI rendering: links, drawers, restricted audit, empty state, and 10,000-instance scale (Criteria 1, 3, 5)', () => {
  function staticDashState(summary: DashboardSummaryView, isPlatform = false) {
    const client = createApiClient({
      fetchImpl: async () => jsonResponse(200, summary),
    })
    const auth = createAuthStore(client)
    return useDashboardState({
      client,
      auth,
      autoStart: true,
      fetchInstancePreviews: false,
      initialTenantFilter: isPlatform ? '' : undefined,
      createEventSource: () => ({
        readyState: 1,
        onopen: null,
        onmessage: null,
        onerror: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        close: () => {},
      }),
    })
  }

  it('renders KPI figures, filtered links, orphan alert, capacity gauges, and drill-down drawer columns matching T59', async () => {
    const fixture = makeSummaryFixture()
    const dash = staticDashState(fixture)
    await new Promise((r) => setTimeout(r, 15))

    const html = await renderWithRouter(DashboardView, { stateOverride: dash })
    expect(html).toContain('data-testid="orphan-alert-banner"')
    expect(html).toContain('href="/scenarios"')
    expect(html).toContain('href="/scenarios?status=approved"')
    expect(html).toContain('href="/instances?state=active"')
    expect(html).toContain('href="/instances?state=launching"')
    expect(html).toContain('href="/instances?state=failed"')
    expect(html).toContain('href="/instances?state=suspended"')
    expect(html).toContain('href="/instances?expiring_within_minutes=1440"')
    expect(html).toContain('href="/admin/vpn"')
    expect(html).toContain('href="/admin/users"')
    expect(html).toContain('href="/admin/health"')
    expect(html).toContain('href="/admin/audit"')
    expect(html).toContain('role="progressbar"')
    expect(html).toContain('lab-vcenter-01')
    expect(html).toContain('stale-fw-vm')
    expect(html).toContain('instance.provision')

    // VPN drawer displays all T59 fields: user, instance_id, connected_since, last_seen, expires_at
    const vpnDrawerHtml = await renderWithRouter(VpnSessionsDrawer, {
      open: true,
      vpn: fixture.vpn,
    })
    expect(vpnDrawerHtml).toContain('operator')
    expect(vpnDrawerHtml).toContain('ins_001')
    expect(vpnDrawerHtml).toContain('2026-12-05 11:00:00 UTC')
    expect(vpnDrawerHtml).toContain('2026-12-05 11:59:30 UTC')
    expect(vpnDrawerHtml).toContain('2026-12-05 16:00:00 UTC')

    // Active Users drawer displays all T59 fields: login, display_name, tenants, last_activity_at, last_sign_in_at
    const usersDrawerHtml = await renderWithRouter(ActiveUsersDrawer, {
      open: true,
      activeUsers: fixture.active_users,
    })
    expect(usersDrawerHtml).toContain('operator')
    expect(usersDrawerHtml).toContain('Owen Operator')
    expect(usersDrawerHtml).toContain('globex')
    expect(usersDrawerHtml).toContain('2026-12-05 11:59:45 UTC')
    expect(usersDrawerHtml).toContain('2026-12-05 09:00:00 UTC')

    dash.stop()
  })

  it('renders clean onboarding empty state and cleanly indicates missing audit.view without erroring', async () => {
    const emptyNoAudit = makeSummaryFixture({
      scenarios: { total: 0, by_status: { draft: 0, approved: 0 }, recently_changed_count: 0, recently_changed: [] },
      instances: {
        total: 0,
        archived: 0,
        running: 0,
        launching: 0,
        suspended: 0,
        failed: 0,
        expiring_within_24h: 0,
        by_state: {},
        by_owner: {},
      },
      vpn: { total: 0, connected: 0, gateway_readable: true, items: [] },
      orphaned_resources: { total: 0, last_reconciled_at: null, items: [] },
      recent_activity: { may_view: false, total: 0, items: [] },
    })

    const dash = staticDashState(emptyNoAudit)
    await new Promise((r) => setTimeout(r, 15))
    expect(dash.isBrandNewEmpty.value).toBe(true)

    const html = await renderWithRouter(DashboardView, { stateOverride: dash })
    expect(html).toContain('data-testid="dashboard-onboarding-empty"')
    expect(html).not.toContain('data-testid="orphan-alert-banner"')
    expect(html).toContain('data-testid="recent-activity-restricted"')
    expect(html).not.toContain('data-testid="error-banner"')
    dash.stop()
  })

  it('stays responsive and paginates every list cleanly on a 10,000-instance fixture (Criterion 5)', async () => {
    const byOwner: Record<string, number> = {}
    for (let i = 1; i <= 250; i += 1) {
      byOwner[`operator_${String(i).padStart(3, '0')}`] = 40 + (i % 5)
    }

    const vpnItems = Array.from({ length: 100 }, (_, i) => ({
      id: `grt_${i}`,
      tenant: 'acme',
      user: `user_${i}`,
      instance_id: `ins_${i}`,
      reservation_id: `res_${i}`,
      connected: i % 2 === 0,
      connected_since: '2026-12-05T10:00:00Z',
      last_seen: '2026-12-05T11:59:00Z',
      expires_at: '2026-12-05T16:00:00Z',
    }))

    const userItems = Array.from({ length: 100 }, (_, i) => ({
      id: `usr_${i}`,
      login: `user_${i}`,
      display_name: `Active User ${i}`,
      tenants: ['acme'],
      last_activity_at: '2026-12-05T11:59:00Z',
      last_sign_in_at: '2026-12-05T08:00:00Z',
    }))

    const orphanItems = Array.from({ length: 85 }, (_, i) => ({
      site: 'dc-west',
      resource_id: `vm-${i}`,
      kind: 'vm',
      name: `orphan-vm-${i}`,
      reservation_id: `res_${i}`,
      range_id: `rng_${i}`,
      tenant: 'acme',
      reconciled_at: '2026-12-05T11:50:00Z',
    }))

    const largeFixture = makeSummaryFixture({
      scope: { mode: 'platform', tenant: null, available_tenants: ['acme', 'globex', 'initech'] },
      scenarios: {
        ...makeSummaryFixture().scenarios,
        total: 12_500,
        by_status: { approved: 8_000, draft: 3_500, in_review: 500, archived: 500 },
      },
      instances: {
        total: 10_450,
        archived: 3_200,
        running: 10_000,
        launching: 200,
        suspended: 150,
        failed: 100,
        expiring_within_24h: 320,
        by_state: {
          active: 10_000,
          provisioning: 200,
          suspended: 150,
          failed: 100,
          archived: 3_200,
        },
        by_owner: byOwner,
      },
      vpn: { total: 420, connected: 310, gateway_readable: true, items: vpnItems },
      active_users: { total: 512, window_seconds: 900, items: userItems },
      orphaned_resources: {
        total: 85,
        last_reconciled_at: '2026-12-05T11:50:00Z',
        items: orphanItems,
      },
    })

    const dash = staticDashState(largeFixture, true)
    await new Promise((r) => setTimeout(r, 15))
    dash.openDrawer('vpn')

    const html = await renderWithRouter(DashboardView, { stateOverride: dash })
    // Formatted & compact badges render cleanly for >= 10,000 figures
    expect(html).toContain('10,000')
    expect(html).toContain('10K')
    expect(html).toContain('12,500')
    expect(html).toContain('12.5K')
    expect(html).toContain('data-testid="dashboard-tenant-filter"')

    // Every large list is paginated to 10 rows per page rather than dumping hundreds of rows
    expect(html).toContain('Showing 1–10 of 250')
    expect(html).toContain('Showing 1–10 of 85')
    expect(html).toContain('Showing 1–10 of 100')

    dash.stop()
  })
})
