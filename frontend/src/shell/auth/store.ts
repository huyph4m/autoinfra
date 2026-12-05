import { computed, reactive, readonly } from 'vue'
import { ApiError, type ApiClient, apiClient } from '../api/client'

export interface UserView {
  id: string
  login: string
  display_name: string
  email: string | null
  tenants: readonly string[]
  status: string
  platform_admin: boolean
  created_at: string
  last_sign_in_at: string | null
  last_activity_at: string | null
}

export interface SignedInResponse {
  user: UserView
  expires_at: string
  csrf_token: string | null
  token: string | null
}

export interface MeResponse {
  user: UserView
  session_id: string
  expires_at: string
  csrf_token: string | null
  roles_by_tenant: Record<string, string[]>
  active_tenant: string | null
}

export interface EffectiveGrantView {
  role: string
  scope: string
  assignment_id: string | null
  conditional: boolean
}

export interface EffectivePermissionView {
  permission: string
  area: string
  description: string
  conditional: boolean
  grants: EffectiveGrantView[]
}

export interface EffectivePermissionsResponse {
  user_id: string
  tenant: string
  permissions: EffectivePermissionView[]
  unresolved_roles: string[]
  project_assignments: unknown[]
}

export type AuthStatus = 'unknown' | 'authenticated' | 'unauthenticated'

const ACTIVE_TENANT_STORAGE_KEY = 'cyberrange.activeTenant'

function readStoredTenant(): string | null {
  try {
    return typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(ACTIVE_TENANT_STORAGE_KEY) : null
  } catch {
    return null
  }
}

function writeStoredTenant(tenant: string | null): void {
  try {
    if (typeof sessionStorage === 'undefined') return
    if (tenant) sessionStorage.setItem(ACTIVE_TENANT_STORAGE_KEY, tenant)
    else sessionStorage.removeItem(ACTIVE_TENANT_STORAGE_KEY)
  } catch {
    /* ignore restricted storage */
  }
}

/** Sanitize a post-login redirect target so only internal relative paths are accepted. */
export function sanitizeRedirectPath(raw: unknown): string {
  if (typeof raw !== 'string') return '/'
  const trimmed = raw.trim()
  if (!trimmed.startsWith('/') || trimmed.startsWith('//') || trimmed.startsWith('/\\')) {
    return '/'
  }
  if (trimmed === '/sign-in' || trimmed.startsWith('/sign-in?')) {
    return '/'
  }
  return trimmed
}

export interface AuthStore {
  readonly state: {
    readonly status: AuthStatus
    readonly initialized: boolean
    readonly user: UserView | null
    readonly sessionId: string | null
    readonly expiresAt: string | null
    readonly csrfToken: string | null
    readonly activeTenant: string | null
    readonly rolesByTenant: Readonly<Record<string, readonly string[]>>
    readonly permissions: readonly string[]
    readonly conditionalPermissions: readonly string[]
    readonly sessionExpired: boolean
    readonly signedOutNotice: boolean
    readonly pendingRedirect: string | null
    readonly nonProductionHeaderMode: boolean
  }
  readonly isAuthenticated: { readonly value: boolean }
  readonly isPlatformAdmin: { readonly value: boolean }
  readonly activeRoles: { readonly value: readonly string[] }
  initialize(force?: boolean): Promise<void>
  signIn(login: string, password: string): Promise<MeResponse>
  signOut(): Promise<void>
  setActiveTenant(tenant: string): Promise<void>
  handleSessionExpired(currentRoutePath?: string): void
  setPendingRedirect(path: string): void
  consumeRedirect(explicitRedirect?: unknown): string
  hasPermission(permission: string): boolean
  hasPermissions(permissions?: readonly string[], mode?: 'all' | 'any'): boolean
  hasRole(role: string): boolean
  onSessionExpired(handler: (returnPath: string) => void): () => void
}

export function createAuthStore(client: ApiClient = apiClient): AuthStore {
  const state = reactive({
    status: 'unknown' as AuthStatus,
    initialized: false,
    user: null as UserView | null,
    sessionId: null as string | null,
    expiresAt: null as string | null,
    csrfToken: null as string | null,
    activeTenant: readStoredTenant(),
    rolesByTenant: {} as Record<string, string[]>,
    permissions: [] as string[],
    conditionalPermissions: [] as string[],
    sessionExpired: false,
    signedOutNotice: false,
    pendingRedirect: null as string | null,
    nonProductionHeaderMode: false,
  })

  const permissionSet = computed(() => new Set(state.permissions))
  const isAuthenticated = computed(() => state.status === 'authenticated' && state.user !== null)
  const isPlatformAdmin = computed(() => Boolean(state.user?.platform_admin))
  const activeRoles = computed<readonly string[]>(() => {
    const t = state.activeTenant
    if (!t) return []
    return state.rolesByTenant[t] ?? []
  })

  let initPromise: Promise<void> | null = null
  const expiryListeners = new Set<(returnPath: string) => void>()

  function clearSessionState() {
    state.status = 'unauthenticated'
    state.user = null
    state.sessionId = null
    state.expiresAt = null
    state.csrfToken = null
    state.rolesByTenant = {}
    state.permissions = []
    state.conditionalPermissions = []
  }

  async function loadEffectivePermissions(): Promise<void> {
    if (!state.activeTenant) {
      state.permissions = []
      state.conditionalPermissions = []
      return
    }
    try {
      const eff = await client.get<EffectivePermissionsResponse>(
        '/auth/me/effective-permissions',
        undefined,
        { skipAuthRedirect: true },
      )
      const outright: string[] = []
      const conditional: string[] = []
      for (const item of eff.permissions) {
        if (item.conditional) conditional.push(item.permission)
        else outright.push(item.permission)
      }
      state.permissions = outright.sort()
      state.conditionalPermissions = conditional.sort()
    } catch (err) {
      if (err instanceof ApiError && (err.status === 403 || err.status === 503)) {
        // E.g. no_role_assigned or rbac_not_configured: fail closed with empty permissions.
        state.permissions = []
        state.conditionalPermissions = []
        return
      }
      throw err
    }
  }

  async function refreshSession(opts: { skipAuthRedirect?: boolean } = {}): Promise<MeResponse> {
    const me = await client.get<MeResponse>('/auth/me', undefined, {
      skipAuthRedirect: opts.skipAuthRedirect ?? false,
    })
    state.user = me.user
    state.sessionId = me.session_id
    state.expiresAt = me.expires_at
    if (me.csrf_token) {
      state.csrfToken = me.csrf_token
    }
    state.rolesByTenant = me.roles_by_tenant

    let chosenTenant = me.active_tenant
    if (!chosenTenant && state.activeTenant && me.user.tenants.includes(state.activeTenant)) {
      chosenTenant = state.activeTenant
    } else if (!chosenTenant && me.user.tenants.length > 0) {
      chosenTenant = me.user.tenants[0]
    }
    state.activeTenant = chosenTenant
    writeStoredTenant(chosenTenant)

    await loadEffectivePermissions()
    state.status = 'authenticated'
    state.sessionExpired = false
    state.signedOutNotice = false
    return me
  }

  async function initialize(force = false): Promise<void> {
    if (state.initialized && !force) return
    if (initPromise && !force) return initPromise

    initPromise = (async () => {
      try {
        await refreshSession({ skipAuthRedirect: true })
      } catch (err) {
        clearSessionState()
        if (!(err instanceof ApiError && err.status === 401)) {
          // Unexpected startup network/server error still fails closed to unauthenticated
          clearSessionState()
        }
      } finally {
        state.initialized = true
        initPromise = null
      }
    })()

    return initPromise
  }

  async function signIn(login: string, password: string): Promise<MeResponse> {
    const signed = await client.post<SignedInResponse>(
      '/auth/sign-in',
      { login, password, delivery: 'cookie' },
      { skipAuthRedirect: true },
    )
    state.csrfToken = signed.csrf_token
    state.user = signed.user
    state.expiresAt = signed.expires_at
    if (!state.activeTenant || !signed.user.tenants.includes(state.activeTenant)) {
      state.activeTenant = signed.user.tenants[0] ?? null
      writeStoredTenant(state.activeTenant)
    }
    const me = await refreshSession({ skipAuthRedirect: true })
    state.initialized = true
    return me
  }

  async function signOut(): Promise<void> {
    try {
      if (state.status === 'authenticated') {
        await client.post('/auth/sign-out', undefined, {
          skipAuthRedirect: true,
          responseType: 'void',
        })
      }
    } catch {
      /* session may already be expired server-side; clear local state regardless */
    } finally {
      clearSessionState()
      state.activeTenant = null
      writeStoredTenant(null)
      state.sessionExpired = false
      state.signedOutNotice = true
      state.pendingRedirect = null
    }
  }

  async function setActiveTenant(tenant: string): Promise<void> {
    if (!state.user || !state.user.tenants.includes(tenant)) return
    state.activeTenant = tenant
    writeStoredTenant(tenant)
    await refreshSession()
  }

  function handleSessionExpired(currentRoutePath?: string): void {
    const wasAuthenticated = state.status === 'authenticated'
    clearSessionState()
    state.signedOutNotice = false
    state.sessionExpired = true
    const fallbackPath =
      currentRoutePath ??
      (typeof window !== 'undefined' ? `${window.location.pathname}${window.location.search}${window.location.hash}` : '/')
    const safeReturn = sanitizeRedirectPath(fallbackPath)
    if (safeReturn !== '/') {
      state.pendingRedirect = safeReturn
    } else if (!state.pendingRedirect) {
      state.pendingRedirect = '/'
    }
    if (wasAuthenticated || currentRoutePath) {
      for (const listener of expiryListeners) {
        listener(state.pendingRedirect ?? '/')
      }
    }
  }

  function setPendingRedirect(path: string): void {
    state.pendingRedirect = sanitizeRedirectPath(path)
  }

  function consumeRedirect(explicitRedirect?: unknown): string {
    const candidate = explicitRedirect !== undefined && explicitRedirect !== null && explicitRedirect !== ''
      ? sanitizeRedirectPath(explicitRedirect)
      : sanitizeRedirectPath(state.pendingRedirect ?? '/')
    state.pendingRedirect = null
    return candidate
  }

  function hasPermission(permission: string): boolean {
    if (state.status !== 'authenticated' || !permission) return false
    return permissionSet.value.has(permission)
  }

  function hasPermissions(
    permissions?: readonly string[],
    mode: 'all' | 'any' = 'all',
  ): boolean {
    if (!permissions || permissions.length === 0) return true
    if (state.status !== 'authenticated') return false
    if (mode === 'any') {
      return permissions.some((p) => permissionSet.value.has(p))
    }
    return permissions.every((p) => permissionSet.value.has(p))
  }

  function hasRole(role: string): boolean {
    if (state.status !== 'authenticated' || !state.user) return false
    if (role === 'platform_admin' && state.user.platform_admin) return true
    return activeRoles.value.includes(role)
  }

  function onSessionExpired(handler: (returnPath: string) => void): () => void {
    expiryListeners.add(handler)
    return () => expiryListeners.delete(handler)
  }

  client.configure({
    getCsrfToken: () => state.csrfToken,
    getActiveTenant: () => state.activeTenant,
    onHeaderModeDetected: (marker) => {
      if (marker.includes('test-headers')) {
        state.nonProductionHeaderMode = true
      }
    },
    onUnauthorized: () => {
      handleSessionExpired()
    },
  })

  return {
    state: readonly(state),
    isAuthenticated,
    isPlatformAdmin,
    activeRoles,
    initialize,
    signIn,
    signOut,
    setActiveTenant,
    handleSessionExpired,
    setPendingRedirect,
    consumeRedirect,
    hasPermission,
    hasPermissions,
    hasRole,
    onSessionExpired,
  }
}

export const authStore: AuthStore = createAuthStore(apiClient)

export function useAuth(): AuthStore {
  return authStore
}
