import { defineComponent, h } from 'vue'
import { createMemoryHistory } from 'vue-router'
import { describe, expect, it } from 'vitest'
import {
  ApiError,
  CSRF_HEADER,
  IDEMPOTENCY_HEADER,
  TENANT_HEADER,
  createApiClient,
  createAuthStore,
  createIdempotencyKey,
  createShellRouter,
  defineFeature,
  sanitizeRedirectPath,
} from '../../../src/shell'

const PageStub = (name: string) =>
  defineComponent({
    name,
    render: () => h('div', name),
  })

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: {
      'content-type': status >= 400 ? 'application/problem+json' : 'application/json',
      ...headers,
    },
  })
}

describe('API client CSRF, Tenant, Idempotency-Key, and Problem mapping', () => {
  it('sends CSRF and Idempotency-Key on mutating requests, omits CSRF on GET, and maps Problem responses', async () => {
    const captured: Array<{ url: string; method: string; headers: Record<string, string> }> = []
    let unauthTriggered = 0

    const client = createApiClient({
      getCsrfToken: () => 'csrf-tok-123',
      getActiveTenant: () => 'acme',
      onUnauthorized: () => {
        unauthTriggered += 1
      },
      fetchImpl: async (input, init) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        const headers = (init?.headers ?? {}) as Record<string, string>
        captured.push({ url, method, headers })

        if (url.includes('/fail-503')) {
          return jsonResponse(
            503,
            {
              code: 'evidence_store_unavailable',
              detail: 'Artifact storage is temporarily offline.',
              details: { store: 'fs' },
            },
            { 'Retry-After': '12' },
          )
        }
        if (url.includes('/expired-401')) {
          return jsonResponse(401, {
            code: 'unauthenticated',
            detail: 'authentication is required',
          })
        }
        return jsonResponse(200, { ok: true })
      },
    })

    await client.get('/scenarios', { q: 'waf', limit: 25, offset: 0 })
    expect(captured[0].url).toBe('/api/v1/scenarios?limit=25&offset=0&q=waf')
    expect(captured[0].headers[CSRF_HEADER]).toBeUndefined()
    expect(captured[0].headers[TENANT_HEADER]).toBe('acme')

    const idem = createIdempotencyKey('launch')
    expect(idem).toMatch(/^launch-/)
    await client.post('/instances', { scenario: 'scn_1' }, { idempotencyKey: idem })
    expect(captured[1].headers[CSRF_HEADER]).toBe('csrf-tok-123')
    expect(captured[1].headers[IDEMPOTENCY_HEADER]).toBe(idem)

    await expect(client.post('/fail-503', {})).rejects.toMatchObject({
      status: 503,
      code: 'evidence_store_unavailable',
      message: 'Artifact storage is temporarily offline.',
      retryAfterSeconds: 12,
    })

    await expect(client.get('/expired-401')).rejects.toBeInstanceOf(ApiError)
    expect(unauthTriggered).toBe(1)
  })
})

describe('auth store, session-expiry return-to-route, and permission guards (Criteria 1 & 2)', () => {
  it('sanitizes post-login redirect targets to block open redirects', () => {
    expect(sanitizeRedirectPath('/scenarios/scn_1?tab=diff')).toBe('/scenarios/scn_1?tab=diff')
    expect(sanitizeRedirectPath('https://attacker.example/phish')).toBe('/')
    expect(sanitizeRedirectPath('//attacker.example')).toBe('/')
    expect(sanitizeRedirectPath('/\\attacker.example')).toBe('/')
    expect(sanitizeRedirectPath('/sign-in?redirect=/x')).toBe('/')
    expect(sanitizeRedirectPath('')).toBe('/')
  })

  it('redirects unauthenticated and expired sessions to sign-in and restores the original route after sign-in', async () => {
    let loggedIn = false
    let grantedPerms = ['topology.view']

    const client = createApiClient({
      fetchImpl: async (input, init) => {
        const url = String(input)
        const method = init?.method ?? 'GET'
        if (url.endsWith('/auth/sign-in') && method === 'POST') {
          loggedIn = true
          return jsonResponse(200, {
            user: {
              id: 'usr_1',
              login: 'alice',
              display_name: 'Alice Author',
              email: 'alice@acme.test',
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: '2026-12-05T00:00:00Z',
              last_activity_at: '2026-12-05T00:00:00Z',
            },
            expires_at: '2026-12-05T12:00:00Z',
            csrf_token: 'csrf-alice',
            token: null,
          })
        }
        if (url.endsWith('/auth/sign-out') && method === 'POST') {
          loggedIn = false
          return new Response(null, { status: 204 })
        }
        if (!loggedIn) {
          return jsonResponse(401, { code: 'unauthenticated', detail: 'authentication is required' })
        }
        if (url.endsWith('/auth/me')) {
          return jsonResponse(200, {
            user: {
              id: 'usr_1',
              login: 'alice',
              display_name: 'Alice Author',
              email: 'alice@acme.test',
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: '2026-12-05T00:00:00Z',
              last_activity_at: '2026-12-05T00:00:00Z',
            },
            session_id: 'ssn_1',
            expires_at: '2026-12-05T12:00:00Z',
            csrf_token: 'csrf-alice',
            roles_by_tenant: { acme: ['scenario_author'] },
            active_tenant: 'acme',
          })
        }
        if (url.endsWith('/auth/me/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'usr_1',
            tenant: 'acme',
            permissions: grantedPerms.map((p) => ({
              permission: p,
              area: 'topology',
              description: p,
              conditional: false,
              grants: [{ role: 'scenario_author', scope: 'tenant', assignment_id: 'rol_1', conditional: false }],
            })),
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, { items: [] })
      },
    })

    const auth = createAuthStore(client)
    const features = [
      defineFeature({
        id: 'scenarios',
        label: 'Scenarios',
        navGroup: 'workspace',
        requiredPermissions: ['topology.view'],
        routes: [
          { path: '/scenarios', component: PageStub('ScenariosList') },
          { path: '/scenarios/:id', component: PageStub('ScenarioDetail') },
        ],
      }),
      defineFeature({
        id: 'admin',
        label: 'Administration',
        navGroup: 'admin',
        requiredPermissions: ['user.manage'],
        routes: [{ path: '/admin/users', component: PageStub('AdminUsers') }],
      }),
    ]

    const { router, dispose } = createShellRouter({
      features,
      auth,
      history: createMemoryHistory(),
    })

    // 1. Deep-link while unauthenticated -> redirected to /sign-in with return path
    await router.push('/scenarios/scn_42?tab=revisions')
    expect(router.currentRoute.value.path).toBe('/sign-in')
    expect(router.currentRoute.value.query.redirect).toBe('/scenarios/scn_42?tab=revisions')

    // 2. Sign in -> consumeRedirect restores /scenarios/scn_42?tab=revisions
    await auth.signIn('alice', 'CorrectHorseBatteryStaple!1')
    const dest = auth.consumeRedirect(router.currentRoute.value.query.redirect)
    await router.replace(dest)
    expect(router.currentRoute.value.fullPath).toBe('/scenarios/scn_42?tab=revisions')

    // 3. Attempting to open /admin/users without `user.manage` -> blocked to /forbidden
    await router.push('/admin/users')
    expect(router.currentRoute.value.path).toBe('/forbidden')
    expect(router.currentRoute.value.query.required).toBe('user.manage')

    // 4. Return to allowed workspace, then expire the session on the server -> 401 sends to /sign-in
    await router.push('/scenarios/scn_42?tab=diff')
    expect(router.currentRoute.value.fullPath).toBe('/scenarios/scn_42?tab=diff')

    loggedIn = false
    await expect(client.get('/scenarios')).rejects.toMatchObject({ status: 401 })
    // Router listener redirects to /sign-in preserving the expired route
    await new Promise((r) => setTimeout(r, 0))
    expect(auth.state.sessionExpired).toBe(true)
    expect(router.currentRoute.value.path).toBe('/sign-in')
    expect(router.currentRoute.value.query.redirect).toBe('/scenarios/scn_42?tab=diff')

    // 5. Re-authenticate -> returns to /scenarios/scn_42?tab=diff
    grantedPerms = ['topology.view']
    await auth.signIn('alice', 'CorrectHorseBatteryStaple!1')
    await router.replace(auth.consumeRedirect(router.currentRoute.value.query.redirect))
    expect(router.currentRoute.value.fullPath).toBe('/scenarios/scn_42?tab=diff')
    expect(auth.state.sessionExpired).toBe(false)

    dispose()
  })

  it('redirects `/` to `/dashboard` automatically once T64 registers the dashboard feature', async () => {
    const client = createApiClient({
      fetchImpl: async (input) => {
        const url = String(input)
        if (url.endsWith('/auth/me')) {
          return jsonResponse(200, {
            user: {
              id: 'usr_2',
              login: 'ops',
              display_name: 'Ops Viewer',
              email: null,
              tenants: ['acme'],
              status: 'active',
              platform_admin: false,
              created_at: '2026-12-05T00:00:00Z',
              last_sign_in_at: null,
              last_activity_at: null,
            },
            session_id: 'ssn_2',
            expires_at: '2026-12-05T12:00:00Z',
            csrf_token: 'csrf-ops',
            roles_by_tenant: { acme: ['viewer'] },
            active_tenant: 'acme',
          })
        }
        return jsonResponse(200, {
          user_id: 'usr_2',
          tenant: 'acme',
          permissions: [],
          unresolved_roles: [],
          project_assignments: [],
        })
      },
    })
    const auth = createAuthStore(client)
    const { router, dispose } = createShellRouter({
      auth,
      history: createMemoryHistory(),
      features: [
        defineFeature({
          id: 'dashboard',
          label: 'Dashboard',
          navGroup: 'overview',
          routes: [{ path: '/dashboard', component: PageStub('LiveDashboard') }],
        }),
      ],
    })
    await router.push('/')
    expect(router.currentRoute.value.path).toBe('/dashboard')
    dispose()
  })
})
