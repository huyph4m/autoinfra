import {
  TENANT_HEADER,
  type EventSourceFactory,
  type EventSourceLike,
} from '../../shell'

export interface SseFrame {
  id: string
  event: string
  data: string
}

/** Parse standard `text/event-stream` blocks into discrete frames. */
export function parseSseChunkBuffer(buffer: string): {
  frames: SseFrame[]
  remainder: string
} {
  const normalized = buffer.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const parts = normalized.split('\n\n')
  const remainder = parts.pop() ?? ''
  const frames: SseFrame[] = []

  for (const block of parts) {
    if (!block.trim()) continue
    let id = ''
    let event = 'message'
    const dataLines: string[] = []

    for (const line of block.split('\n')) {
      if (!line || line.startsWith(':')) continue
      const colonIdx = line.indexOf(':')
      const field = colonIdx === -1 ? line : line.slice(0, colonIdx)
      let value = colonIdx === -1 ? '' : line.slice(colonIdx + 1)
      if (value.startsWith(' ')) value = value.slice(1)

      if (field === 'id') {
        id = value
      } else if (field === 'event') {
        event = value || 'message'
      } else if (field === 'data') {
        dataLines.push(value)
      }
    }

    if (dataLines.length > 0) {
      frames.push({
        id,
        event,
        data: dataLines.join('\n'),
      })
    }
  }

  return { frames, remainder }
}

export interface DashboardEventSourceOptions {
  getActiveTenant: () => string | null
  onUnauthorized?: () => void
  fetchImpl?: typeof fetch
}

/**
 * Same-origin `fetch`-backed `EventSourceFactory` for `useLiveStream('/api/v1/dashboard/stream')`.
 *
 * Attaches `X-Cyberrange-Tenant` alongside the HttpOnly session cookie so multi-tenant users
 * (e.g. `operator` and `author` belonging to multiple tenants) authenticate cleanly against
 * `SessionIdentityProvider`, while dispatching named SSE frames (`instance`, `scenario`, `vpn`,
 * `user`, `integration`, `reconciliation`, `virtualization`) identically to native `EventSource`.
 */
export function createDashboardEventSourceFactory(
  opts: DashboardEventSourceOptions,
): EventSourceFactory {
  return (url: string): EventSourceLike => {
    const listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
    const controller = new AbortController()
    let currentReadyState = 0
    let closed = false

    const source: EventSourceLike = {
      get readyState() {
        return currentReadyState
      },
      onopen: null,
      onmessage: null,
      onerror: null,
      addEventListener(type: string, listener: (ev: MessageEvent) => void) {
        let bucket = listeners.get(type)
        if (!bucket) {
          bucket = new Set()
          listeners.set(type, bucket)
        }
        bucket.add(listener)
      },
      removeEventListener(type: string, listener: (ev: MessageEvent) => void) {
        listeners.get(type)?.delete(listener)
      },
      close() {
        if (closed) return
        closed = true
        currentReadyState = 2
        controller.abort()
      },
    }

    function dispatchFrame(frame: SseFrame) {
      if (closed) return
      const msg = {
        data: frame.data,
        lastEventId: frame.id,
      } as MessageEvent

      if (frame.event === 'message') {
        source.onmessage?.(msg)
      }
      const typed = listeners.get(frame.event)
      if (typed) {
        for (const fn of typed) {
          fn(msg)
        }
      }
    }

    function signalError() {
      if (closed) return
      currentReadyState = 2
      source.onerror?.(new Event('error'))
    }

    const doFetch = opts.fetchImpl ?? (typeof globalThis.fetch === 'function' ? globalThis.fetch : null)
    if (!doFetch) {
      queueMicrotask(signalError)
      return source
    }

    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
    }
    const activeTenant = opts.getActiveTenant()
    if (activeTenant) {
      headers[TENANT_HEADER] = activeTenant
    }

    void (async () => {
      try {
        const res = await doFetch(url, {
          method: 'GET',
          credentials: 'same-origin',
          headers,
          signal: controller.signal,
        })
        if (closed) return

        if (!res.ok) {
          if (res.status === 401) {
            opts.onUnauthorized?.()
          }
          signalError()
          return
        }

        currentReadyState = 1
        source.onopen?.(new Event('open'))

        if (res.body && typeof res.body.getReader === 'function') {
          const reader = res.body.getReader()
          const decoder = new TextDecoder()
          let buffer = ''
          while (!closed) {
            const { done, value } = await reader.read()
            if (done) break
            buffer += decoder.decode(value, { stream: true })
            const parsed = parseSseChunkBuffer(buffer)
            buffer = parsed.remainder
            for (const frame of parsed.frames) {
              dispatchFrame(frame)
            }
          }
          buffer += decoder.decode()
          const tail = parseSseChunkBuffer(`${buffer}\n\n`)
          for (const frame of tail.frames) {
            dispatchFrame(frame)
          }
        } else {
          const text = await res.text()
          const parsed = parseSseChunkBuffer(`${text}\n\n`)
          for (const frame of parsed.frames) {
            dispatchFrame(frame)
          }
        }

        // Finite SSE response from `/api/v1/dashboard/stream` completed; notify `useLiveStream`
        // so it schedules the next resumed poll (`?after=<last_seq>`).
        signalError()
      } catch {
        if (!closed) {
          signalError()
        }
      }
    })()

    return source
  }
}
