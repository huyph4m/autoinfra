import { getCurrentScope, onScopeDispose, ref, type Ref } from 'vue'
import { API_BASE, ApiError, apiClient, buildQueryString, type QueryParams } from './client'

export type StreamConnectionState = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed' | 'error'

export interface LiveStreamEvent<T = unknown> {
  id: string | null
  event: string
  data: T
}

export interface EventSourceLike {
  readonly readyState: number
  onopen: ((ev: Event) => void) | null
  onmessage: ((ev: MessageEvent) => void) | null
  onerror: ((ev: Event) => void) | null
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void
  removeEventListener(type: string, listener: (ev: MessageEvent) => void): void
  close(): void
}

export type EventSourceFactory = (url: string, init?: { withCredentials?: boolean }) => EventSourceLike

export interface UseLiveStreamOptions<T = unknown> {
  /** API-relative path (e.g. `/instances/ins_1/stream` or `/dashboard/stream`). */
  path: string | (() => string | null)
  /** Additional query parameters (e.g. `{ after: 0 }`). */
  query?: QueryParams | (() => QueryParams)
  /** Named SSE event types to subscribe to in addition to default `'message'` frames. */
  eventTypes?: readonly string[]
  /** Initial sequence cursor (`after` query param) resumed across reconnects. */
  initialAfter?: number
  /** Start immediately on creation (default `true`). */
  immediate?: boolean
  /** Reconnect delay in ms when the stream closes or errors (default `2000`). */
  reconnectMs?: number
  /** Maximum reconnect backoff in ms (default `15000`). */
  maxReconnectMs?: number
  /** Callback invoked for every decoded event frame. */
  onEvent?: (frame: LiveStreamEvent<T>) => void
  /** Optional custom EventSource constructor for unit tests. */
  createEventSource?: EventSourceFactory
  /** Probe `/auth/me` on stream failure so an expired session triggers sign-in redirect. */
  checkAuthOnError?: boolean
}

export interface LiveStreamControls<T = unknown> {
  state: Ref<StreamConnectionState>
  lastEventId: Ref<string | null>
  lastEvent: Ref<LiveStreamEvent<T> | null>
  error: Ref<string | null>
  start: () => void
  stop: () => void
}

function defaultEventSourceFactory(url: string, init?: { withCredentials?: boolean }): EventSourceLike {
  return new EventSource(url, init) as unknown as EventSourceLike
}

/**
 * Composable for Server-Sent Events (`/api/v1/.../stream`) with automatic sequence cursor
 * tracking (`after`), bounded exponential backoff reconnect, clean scope disposal, and
 * session-expiry detection.
 */
export function useLiveStream<T = unknown>(options: UseLiveStreamOptions<T>): LiveStreamControls<T> {
  const state = ref<StreamConnectionState>('idle')
  const lastEventId = ref<string | null>(
    options.initialAfter !== undefined ? String(options.initialAfter) : null,
  )
  const lastEvent = ref<LiveStreamEvent<T> | null>(null) as Ref<LiveStreamEvent<T> | null>
  const error = ref<string | null>(null)

  const reconnectBase = options.reconnectMs ?? 2000
  const maxReconnect = options.maxReconnectMs ?? 15000
  const factory = options.createEventSource ?? defaultEventSourceFactory

  let source: EventSourceLike | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let attempts = 0
  let stopped = true
  const boundListeners: Array<{ type: string; fn: (ev: MessageEvent) => void }> = []

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function closeSource() {
    if (!source) return
    for (const { type, fn } of boundListeners) {
      source.removeEventListener(type, fn)
    }
    boundListeners.length = 0
    source.onopen = null
    source.onmessage = null
    source.onerror = null
    source.close()
    source = null
  }

  function handleMessage(type: string, ev: MessageEvent) {
    attempts = 0
    error.value = null
    state.value = 'open'
    if (ev.lastEventId) {
      lastEventId.value = ev.lastEventId
    }
    let parsed: T
    try {
      parsed = JSON.parse(String(ev.data)) as T
    } catch {
      parsed = ev.data as T
    }
    const frame: LiveStreamEvent<T> = {
      id: ev.lastEventId || lastEventId.value,
      event: type,
      data: parsed,
    }
    lastEvent.value = frame
    options.onEvent?.(frame)
  }

  function resolveUrl(): string | null {
    const rawPath = typeof options.path === 'function' ? options.path() : options.path
    if (!rawPath) return null
    const normalized = rawPath.startsWith('/') ? rawPath : `/${rawPath}`
    const baseQuery = typeof options.query === 'function' ? options.query() : (options.query ?? {})
    const mergedQuery: QueryParams = { ...baseQuery }
    if (lastEventId.value !== null && /^\d+$/.test(lastEventId.value) && mergedQuery.after === undefined) {
      mergedQuery.after = Number(lastEventId.value)
    }
    const prefix = normalized.startsWith('/api/') ? '' : API_BASE
    return `${prefix}${normalized}${buildQueryString(mergedQuery)}`
  }

  function scheduleReconnect() {
    if (stopped) return
    clearTimer()
    const delay = Math.min(maxReconnect, reconnectBase * Math.pow(1.5, attempts))
    attempts += 1
    state.value = 'reconnecting'
    timer = setTimeout(() => {
      if (!stopped) connect()
    }, delay)
  }

  function connect() {
    clearTimer()
    closeSource()
    const url = resolveUrl()
    if (!url) {
      state.value = 'idle'
      return
    }
    state.value = attempts > 0 ? 'reconnecting' : 'connecting'
    try {
      source = factory(url, { withCredentials: true })
    } catch (err) {
      error.value = err instanceof Error ? err.message : String(err)
      state.value = 'error'
      return
    }

    source.onopen = () => {
      attempts = 0
      error.value = null
      state.value = 'open'
    }

    source.onmessage = (ev: MessageEvent) => {
      handleMessage('message', ev)
    }

    for (const eventType of options.eventTypes ?? []) {
      const fn = (ev: MessageEvent) => handleMessage(eventType, ev)
      boundListeners.push({ type: eventType, fn })
      source.addEventListener(eventType, fn)
    }

    source.onerror = () => {
      closeSource()
      if (stopped) return
      if (options.checkAuthOnError !== false) {
        void apiClient.get('/auth/me').catch((err) => {
          if (err instanceof ApiError && err.status === 401) {
            stop()
          }
        })
      }
      scheduleReconnect()
    }
  }

  function start() {
    stopped = false
    attempts = 0
    connect()
  }

  function stop() {
    stopped = true
    clearTimer()
    closeSource()
    state.value = 'closed'
  }

  if (options.immediate !== false) {
    start()
  }

  if (getCurrentScope()) {
    onScopeDispose(stop)
  }

  return {
    state,
    lastEventId,
    lastEvent,
    error,
    start,
    stop,
  }
}

export interface UsePollingOptions<T> {
  fetcher: () => Promise<T>
  intervalMs?: number
  immediate?: boolean
  onData?: (data: T) => void
}

/** Deterministic polling fallback helper with automatic disposal on unmount. */
export function usePolling<T>(options: UsePollingOptions<T>) {
  const data = ref<T | null>(null) as Ref<T | null>
  const loading = ref(false)
  const error = ref<ApiError | Error | null>(null)
  const interval = options.intervalMs ?? 5000
  let timer: ReturnType<typeof setTimeout> | null = null
  let active = false

  async function refresh() {
    loading.value = true
    try {
      const result = await options.fetcher()
      data.value = result
      error.value = null
      options.onData?.(result)
    } catch (err) {
      error.value = err instanceof Error ? err : new Error(String(err))
    } finally {
      loading.value = false
      if (active) {
        timer = setTimeout(() => void refresh(), interval)
      }
    }
  }

  function start() {
    if (active) return
    active = true
    void refresh()
  }

  function stop() {
    active = false
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  if (options.immediate !== false) {
    start()
  }

  if (getCurrentScope()) {
    onScopeDispose(stop)
  }

  return { data, loading, error, refresh, start, stop }
}
