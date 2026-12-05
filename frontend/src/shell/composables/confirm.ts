import { readonly, ref } from 'vue'

export interface ConfirmOptions {
  title: string
  message: string
  confirmLabel?: string
  cancelLabel?: string
  tone?: 'danger' | 'primary'
  /** Require typing an exact confirmation token (e.g. scenario or instance name) before proceeding. */
  requireText?: string
  /** Require entering an explicit non-empty audit reason before proceeding. */
  requireReason?: boolean
  reasonLabel?: string
  reasonPlaceholder?: string
}

export interface ConfirmResult {
  confirmed: boolean
  reason: string
}

interface ActiveConfirmState extends ConfirmOptions {
  resolve: (result: ConfirmResult) => void
}

const activeConfirm = ref<ActiveConfirmState | null>(null)

/**
 * Imperative confirmation dialog helper (T49 Criterion 7):
 * every destructive or high-impact operation awaits `confirm(...)` before mutating state.
 */
export function requestConfirmation(options: ConfirmOptions): Promise<ConfirmResult> {
  if (activeConfirm.value) {
    activeConfirm.value.resolve({ confirmed: false, reason: '' })
  }
  return new Promise<ConfirmResult>((resolve) => {
    activeConfirm.value = {
      tone: 'danger',
      ...options,
      resolve,
    }
  })
}

export function settleConfirmation(confirmed: boolean, reason = ''): void {
  const current = activeConfirm.value
  if (!current) return
  activeConfirm.value = null
  current.resolve({ confirmed, reason: reason.trim() })
}

export function useConfirm() {
  return {
    activeConfirm: readonly(activeConfirm),
    confirm: requestConfirmation,
    settle: settleConfirmation,
  }
}
