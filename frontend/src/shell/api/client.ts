/**
 * Unified same-origin REST API client for the Cyber Range Platform (T45 + T49).
 *
 * - Authenticates via HttpOnly SameSite=Strict session cookie (`credentials: 'same-origin'`).
 * - Automatically attaches `X-CSRF-Token` on state-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`).
 * - Attaches `X-Cyberrange-Tenant` when an explicit active tenant is selected.
 * - Supports `Idempotency-Key` headers for safe retry of mutating requests.
 * - Maps RFC-7807 `application/problem+json` responses to `ApiError` with stable `code`, `message`, `details`, and `retryAfterSeconds`.
 * - Intercepts unexpected `401` responses on authenticated sessions so the shell can return the user to sign-in and restore their route afterwards.
 */

export const API_BASE = '/api/v1'
export const CSRF_HEADER = 'X-CSRF-Token'
export const TENANT_HEADER = 'X-Cyberrange-Tenant'
export const IDEMPOTENCY_HEADER = 'Idempotency-Key'
export const NON_PRODUCTION_IDENTITY_HEADER = 'x-cyberrange-identity'

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])

export interface ProblemDocument {
  type?: string
  title?: string
  status?: number
  code?: string
  detail?: string
  details?: Record<string, unknown>
  instance?: string | null
}

export class ApiError extends Error {
  override readonly name = 'ApiError'

  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> = {},
    readonly retryAfterSeconds: number | null = null,
  ) {
    super(message)
  }
}

export interface ListParams {
  limit?: number
  offset?: number
  sort?: string
  q?: string
  [filter: string]: string | number | boolean | null | undefined
}

export interface ListResponse<T> {
  items: T[]
  count: number
  total: number
  limit: number
  offset: number
  next_offset: number | null
}

export type QueryParams = Record<string, string | number | boolean | null | undefined>

export interface RequestOptions {
  query?: QueryParams
  headers?: Record<string, string>
  idempotencyKey?: string
  signal?: AbortSignal
  /** Skip triggering the global 401 session-expiry redirect (used for `/auth/sign-in` and initial `/auth/me` probe). */
  skipAuthRedirect?: boolean
  /** Response decoding mode; defaults to `'json'`. */
  responseType?: 'json' | 'text' | 'blob' | 'void'
  /** Raw request body (e.g. FormData, Blob, ArrayBuffer, string) instead of JSON serialization. */
  rawBody?: BodyInit
}

export interface ApiClientContext {
  getCsrfToken: () => string | null
  getActiveTenant: () => string | null
  onUnauthorized?: (path: string, error: ApiError) => void
  onHeaderModeDetected?: (marker: string) => void
  /** Observer for decoded JSON responses (shell jobs tray); must not mutate `data`. */
  onResponse?: (method: string, path: string, data: unknown) => void
  fetchImpl?: typeof fetch
  baseUrl?: string
}

let idempotencyCounter = 0

/** Create a unique client-side `Idempotency-Key` suitable for T45 mutating endpoints. */
export function createIdempotencyKey(prefix = 'web'): string {
  const clean = prefix.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'web'
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `${clean}-${crypto.randomUUID()}`
  }
  idempotencyCounter += 1
  return `${clean}-${Date.now().toString(36)}-${idempotencyCounter.toString(36)}`
}

export function buildQueryString(query?: QueryParams): string {
  if (!query) return ''
  const params = new URLSearchParams()
  for (const key of Object.keys(query).sort()) {
    const val = query[key]
    if (val === undefined || val === null || val === '') continue
    params.set(key, String(val))
  }
  const encoded = params.toString()
  return encoded ? `?${encoded}` : ''
}

function parseRetryAfter(res: Response, details: Record<string, unknown>): number | null {
  const headerVal = res.headers.get('retry-after')
  if (headerVal) {
    const parsed = Number.parseInt(headerVal, 10)
    if (Number.isFinite(parsed) && parsed > 0) return parsed
  }
  const detailVal = details.retry_after_seconds
  if (typeof detailVal === 'number' && Number.isFinite(detailVal) && detailVal > 0) {
    return detailVal
  }
  return null
}

async function toApiError(res: Response): Promise<ApiError> {
  let problem: ProblemDocument = {}
  try {
    problem = (await res.json()) as ProblemDocument
  } catch {
    /* non-JSON error payload */
  }
  const details =
    problem.details && typeof problem.details === 'object' && !Array.isArray(problem.details)
      ? problem.details
      : {}
  const retryAfter = parseRetryAfter(res, details)
  return new ApiError(
    res.status,
    problem.code ?? `http_${res.status}`,
    problem.detail ?? problem.title ?? (res.statusText || `Request failed (${res.status})`),
    details,
    retryAfter,
  )
}

export interface ApiClient {
  request<T>(method: string, path: string, body?: unknown, options?: RequestOptions): Promise<T>
  get<T>(path: string, query?: QueryParams, options?: Omit<RequestOptions, 'query'>): Promise<T>
  list<T>(path: string, params?: ListParams, options?: Omit<RequestOptions, 'query'>): Promise<ListResponse<T>>
  post<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>
  put<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>
  patch<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T>
  delete<T = void>(path: string, body?: unknown, options?: RequestOptions): Promise<T>
  configure(next: Partial<ApiClientContext>): void
}

export function createApiClient(initial?: Partial<ApiClientContext>): ApiClient {
  const ctx: ApiClientContext = {
    getCsrfToken: initial?.getCsrfToken ?? (() => null),
    getActiveTenant: initial?.getActiveTenant ?? (() => null),
    onUnauthorized: initial?.onUnauthorized,
    onHeaderModeDetected: initial?.onHeaderModeDetected,
    onResponse: initial?.onResponse,
    fetchImpl: initial?.fetchImpl,
    baseUrl: initial?.baseUrl ?? API_BASE,
  }

  async function request<T>(
    method: string,
    path: string,
    body?: unknown,
    options: RequestOptions = {},
  ): Promise<T> {
    const upperMethod = method.toUpperCase()
    const normalizedPath = path.startsWith('/') ? path : `/${path}`
    const url = `${ctx.baseUrl ?? API_BASE}${normalizedPath}${buildQueryString(options.query)}`

    const reqHeaders: Record<string, string> = {
      Accept:
        options.responseType === 'blob'
          ? '*/*'
          : options.responseType === 'text'
            ? 'text/plain, application/x-yaml, */*'
            : 'application/json',
      ...(options.headers ?? {}),
    }

    const tenant = ctx.getActiveTenant()
    if (tenant && !reqHeaders[TENANT_HEADER]) {
      reqHeaders[TENANT_HEADER] = tenant
    }

    if (!SAFE_METHODS.has(upperMethod)) {
      const csrf = ctx.getCsrfToken()
      if (csrf && !reqHeaders[CSRF_HEADER]) {
        reqHeaders[CSRF_HEADER] = csrf
      }
      if (options.idempotencyKey && !reqHeaders[IDEMPOTENCY_HEADER]) {
        reqHeaders[IDEMPOTENCY_HEADER] = options.idempotencyKey
      }
    }

    let payload: BodyInit | undefined
    if (options.rawBody !== undefined) {
      payload = options.rawBody
    } else if (body !== undefined) {
      if (!reqHeaders['Content-Type']) {
        reqHeaders['Content-Type'] = 'application/json'
      }
      payload = JSON.stringify(body)
    }

    const doFetch = ctx.fetchImpl ?? globalThis.fetch
    const res = await doFetch(url, {
      method: upperMethod,
      credentials: 'same-origin',
      headers: reqHeaders,
      body: payload,
      signal: options.signal,
    })

    const nonProdMarker = res.headers.get(NON_PRODUCTION_IDENTITY_HEADER)
    if (nonProdMarker && ctx.onHeaderModeDetected) {
      ctx.onHeaderModeDetected(nonProdMarker)
    }

    if (!res.ok) {
      const err = await toApiError(res)
      if (res.status === 401 && !options.skipAuthRedirect && ctx.onUnauthorized) {
        ctx.onUnauthorized(normalizedPath, err)
      }
      throw err
    }

    if (res.status === 204 || options.responseType === 'void') {
      return undefined as T
    }
    if (options.responseType === 'blob') {
      return (await res.blob()) as T
    }
    if (options.responseType === 'text') {
      return (await res.text()) as T
    }
    const data = (await res.json()) as T
    if (ctx.onResponse) {
      try {
        ctx.onResponse(upperMethod, normalizedPath, data)
      } catch {
        /* observers never break a request */
      }
    }
    return data
  }

  return {
    request,
    get: <T>(path: string, query?: QueryParams, options?: Omit<RequestOptions, 'query'>) =>
      request<T>('GET', path, undefined, { ...options, query }),
    list: <T>(path: string, params?: ListParams, options?: Omit<RequestOptions, 'query'>) =>
      request<ListResponse<T>>('GET', path, undefined, { ...options, query: params }),
    post: <T>(path: string, body?: unknown, options?: RequestOptions) =>
      request<T>('POST', path, body, options),
    put: <T>(path: string, body?: unknown, options?: RequestOptions) =>
      request<T>('PUT', path, body, options),
    patch: <T>(path: string, body?: unknown, options?: RequestOptions) =>
      request<T>('PATCH', path, body, options),
    delete: <T = void>(path: string, body?: unknown, options?: RequestOptions) =>
      request<T>('DELETE', path, body, options),
    configure(next: Partial<ApiClientContext>) {
      Object.assign(ctx, next)
    },
  }
}

/** Shared singleton API client wired to the shell authentication store at startup. */
export const apiClient: ApiClient = createApiClient()
