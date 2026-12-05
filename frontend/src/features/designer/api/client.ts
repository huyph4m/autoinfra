// Thin client over the T16 REST API (/api/v1). Only documented endpoints are used; every
// request stays on the page origin. The MVP's header-based test identity is configurable
// (stored in this browser only); a production identity provider authenticates by cookie or
// gateway and needs no headers.
import { CSRF_HEADER, TENANT_HEADER } from '../../../shell/api/client'
import { authStore } from '../../../shell/auth/store'
import type {
  DiagnosticsView,
  DiffView,
  PaletteEntry,
  Problem,
  RangeSummary,
  ReservationSummary,
  RevisionView,
  TemplateEntry,
  TopologyDoc,
  TopologySummary,
} from '../model/types'

export interface Identity {
  principal: string
  tenant: string
  roles: string
  projects: string
}

const IDENTITY_KEY = 'designer.identity'

export function loadIdentity(): Identity | null {
  try {
    const raw = localStorage.getItem(IDENTITY_KEY)
    return raw ? (JSON.parse(raw) as Identity) : null
  } catch {
    return null
  }
}
export function saveIdentity(identity: Identity | null): void {
  try {
    if (identity) localStorage.setItem(IDENTITY_KEY, JSON.stringify(identity))
    else localStorage.removeItem(IDENTITY_KEY)
  } catch {
    /* storage unavailable: the identity lasts for this page only */
  }
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> = {},
  ) {
    super(message)
  }
}

export const API = '/api/v1'

let identity: Identity | null = loadIdentity()
export function setIdentity(next: Identity | null): void {
  identity = next
  saveIdentity(next)
}
export function currentIdentity(): Identity | null {
  return identity
}

function headers(method: string, extra?: Record<string, string>): Record<string, string> {
  const h: Record<string, string> = { Accept: 'application/json', ...extra }
  if (identity) {
    h['X-Test-Principal'] = identity.principal
    h['X-Test-Tenant'] = identity.tenant
    h['X-Test-Roles'] = identity.roles
    if (identity.projects) h['X-Test-Projects'] = identity.projects
  } else if (authStore.isAuthenticated.value) {
    if (authStore.state.activeTenant) {
      h[TENANT_HEADER] = authStore.state.activeTenant
    }
    if (method !== 'GET' && authStore.state.csrfToken) {
      h[CSRF_HEADER] = authStore.state.csrfToken
    }
  }
  return h
}

async function request<T>(method: string, path: string, body?: unknown, query?: Record<string, string>): Promise<T> {
  const qs = query ? `?${new URLSearchParams(query).toString()}` : ''
  const res = await fetch(`${API}${path}${qs}`, {
    method,
    credentials: 'same-origin',
    headers: headers(method, body === undefined ? undefined : { 'Content-Type': 'application/json' }),
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    let problem: Partial<Problem> = {}
    try {
      problem = (await res.json()) as Partial<Problem>
    } catch {
      /* not a problem document */
    }
    if (res.status === 401 && !identity && authStore.isAuthenticated.value) {
      authStore.handleSessionExpired()
    }
    throw new ApiError(
      res.status,
      problem.code ?? `http_${res.status}`,
      problem.detail ?? problem.title ?? res.statusText,
      problem.details ?? {},
    )
  }
  return (await res.json()) as T
}

interface ItemList<T> {
  items: T[]
  count: number
}

export const api = {
  components: async () => (await request<ItemList<PaletteEntry>>('GET', '/catalog/components')).items,
  templates: async () => (await request<ItemList<TemplateEntry>>('GET', '/catalog/templates')).items,
  instantiate: (id: string, variables: Record<string, unknown>, name?: string) =>
    request<{ topology: TopologyDoc; validation: DiagnosticsView }>('POST', `/catalog/templates/${id}/instantiate`, {
      variables,
      name: name ?? null,
    }),
  topologies: async () => (await request<ItemList<TopologySummary>>('GET', '/topologies')).items,
  revisions: async (topologyId: string) =>
    (await request<ItemList<RevisionView>>('GET', `/topologies/${topologyId}/revisions`)).items,
  revision: (id: string) => request<RevisionView>('GET', `/revisions/${id}`),
  createTopology: (topology: TopologyDoc, comment = '') =>
    request<RevisionView>('POST', '/topologies', { topology, comment }),
  submitRevision: (topologyId: string, topology: TopologyDoc, parentRevisionId: string | null, comment = '') =>
    request<RevisionView>('POST', `/topologies/${topologyId}/revisions`, {
      topology,
      parent_revision_id: parentRevisionId,
      comment,
    }),
  updateDraft: (revisionId: string, topology: TopologyDoc) =>
    request<RevisionView>('PUT', `/revisions/${revisionId}`, { topology }),
  validate: (topology: TopologyDoc) => request<DiagnosticsView>('POST', '/topologies/validate', { topology }),
  approve: (revisionId: string, comment = '') =>
    request<RevisionView>('POST', `/revisions/${revisionId}/approve`, { comment }),
  diff: (revisionId: string, against: string) =>
    request<DiffView>('GET', `/revisions/${revisionId}/diff`, undefined, { against }),
  ranges: async () => (await request<ItemList<RangeSummary>>('GET', '/ranges')).items,
  reservations: async () => (await request<ItemList<ReservationSummary>>('GET', '/reservations')).items,
}
