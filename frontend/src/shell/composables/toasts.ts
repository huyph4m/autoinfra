import { readonly, ref } from 'vue'
import { ApiError } from '../api/client'
import { looksLikeSecretMaterial } from '../schema/jsonSchema'

export type ToastTone = 'info' | 'success' | 'warning' | 'error'

export interface ToastItem {
  id: number
  tone: ToastTone
  message: string
  code?: string
  durationMs: number
}

export interface PushToastOptions {
  tone?: ToastTone
  code?: string
  durationMs?: number
}

const items = ref<ToastItem[]>([])
const timers = new Map<number, ReturnType<typeof setTimeout>>()
let nextToastId = 1

function sanitizeToastMessage(raw: string): string {
  if (looksLikeSecretMaterial(raw)) {
    return 'Notification message redacted due to credential-like content.'
  }
  return raw
}

export function dismissToast(id: number): void {
  const timer = timers.get(id)
  if (timer !== undefined) {
    clearTimeout(timer)
    timers.delete(id)
  }
  items.value = items.value.filter((t) => t.id !== id)
}

export function clearToasts(): void {
  for (const timer of timers.values()) clearTimeout(timer)
  timers.clear()
  items.value = []
}

export function pushToast(message: string, options: PushToastOptions = {}): number {
  const id = nextToastId++
  const tone = options.tone ?? 'info'
  // Toast v2 (§8.6, UX-021): errors and warnings persist until dismissed; others auto-dismiss.
  const durationMs = options.durationMs ?? (tone === 'error' || tone === 'warning' ? 0 : 5000)
  const item: ToastItem = {
    id,
    tone,
    message: sanitizeToastMessage(message),
    code: options.code,
    durationMs,
  }
  items.value = [...items.value, item].slice(-6)
  if (durationMs > 0) {
    timers.set(
      id,
      setTimeout(() => dismissToast(id), durationMs),
    )
  }
  return id
}

export function pushApiErrorToast(error: unknown, fallbackMessage = 'Operation failed.'): number {
  if (error instanceof ApiError) {
    return pushToast(error.message || fallbackMessage, {
      tone: 'error',
      code: error.code,
    })
  }
  if (error instanceof Error) {
    return pushToast(error.message || fallbackMessage, {
      tone: 'error',
      code: 'unexpected_error',
    })
  }
  return pushToast(fallbackMessage, { tone: 'error', code: 'unexpected_error' })
}

export function useToasts() {
  return {
    toasts: readonly(items),
    push: pushToast,
    info: (msg: string, durationMs?: number) => pushToast(msg, { tone: 'info', durationMs }),
    success: (msg: string, durationMs?: number) => pushToast(msg, { tone: 'success', durationMs }),
    warning: (msg: string, durationMs?: number) => pushToast(msg, { tone: 'warning', durationMs }),
    error: (msg: string, code?: string, durationMs?: number) =>
      pushToast(msg, { tone: 'error', code, durationMs }),
    fromError: pushApiErrorToast,
    dismiss: dismissToast,
    clear: clearToasts,
  }
}
