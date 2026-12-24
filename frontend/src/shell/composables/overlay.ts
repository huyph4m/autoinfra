import { type Ref, nextTick, onBeforeUnmount, watch } from 'vue'

/**
 * Overlay manager (UX-AUDIT §8.6, UX-009/UX-010): one stack for dialogs, drawers, the command
 * palette and popovers. Esc closes exactly the top-most layer, Tab stays inside the top-most
 * modal layer, the app root is made `inert` while a modal layer is open, and focus returns to
 * the element that opened the layer.
 */

export interface OverlayOptions {
  /** Reactive open state. */
  open: () => boolean
  /** Root element of the layer (dialog panel, drawer, popover). */
  element: Ref<HTMLElement | null>
  /** Called when Esc (or the manager) closes the layer. */
  onClose: () => void
  /** Modal layers trap focus and inert the app; popovers and menus do not. Default true. */
  modal?: boolean
  /** Element to focus on open; defaults to the first form field, then the first button. */
  initialFocus?: () => HTMLElement | null | undefined
  /** Disable Esc for busy layers (the stack still blocks lower layers). */
  closeOnEscape?: () => boolean
  /** Restore focus to the opener on close. Default true; a getter can decide per close. */
  restoreFocus?: boolean | (() => boolean)
}

interface OverlayEntry {
  id: number
  options: OverlayOptions
  opener: HTMLElement | null
}

const FOCUSABLE =
  'a[href], area[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), iframe, [tabindex]:not([tabindex="-1"]), [contenteditable="true"]'

const stack: OverlayEntry[] = []
let nextId = 1
let listenerBound = false

export function overlayDepth(): number {
  return stack.length
}

export function focusableWithin(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (el) => !el.hasAttribute('inert') && el.getClientRects().length > 0,
  )
}

function topEntry(): OverlayEntry | undefined {
  return stack[stack.length - 1]
}

function syncInert(): void {
  if (typeof document === 'undefined') return
  const app = document.getElementById('app')
  if (!app) return
  const anyModal = stack.some((e) => e.options.modal !== false)
  // Only overlays teleported out of #app can be modal over it; inline ones stay operable.
  const teleportedModal = stack.some((e) => {
    const el = e.options.element.value
    return e.options.modal !== false && el !== null && !app.contains(el)
  })
  if (anyModal && teleportedModal) app.setAttribute('inert', '')
  else app.removeAttribute('inert')
}

function onKeydown(event: KeyboardEvent): void {
  const top = topEntry()
  if (!top) return
  if (event.key === 'Escape') {
    if (top.options.closeOnEscape && !top.options.closeOnEscape()) {
      event.stopPropagation()
      event.stopImmediatePropagation()
      return
    }
    event.preventDefault()
    event.stopPropagation()
    event.stopImmediatePropagation()
    top.options.onClose()
    return
  }
  if (event.key !== 'Tab' || top.options.modal === false) return
  const root = top.options.element.value
  if (!root) return
  const items = focusableWithin(root)
  if (items.length === 0) {
    event.preventDefault()
    root.focus()
    return
  }
  const first = items[0]
  const last = items[items.length - 1]
  const active = document.activeElement as HTMLElement | null
  if (!active || !root.contains(active)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first).focus()
  } else if (event.shiftKey && active === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && active === last) {
    event.preventDefault()
    first.focus()
  }
}

function bindListener(): void {
  if (listenerBound || typeof window === 'undefined') return
  listenerBound = true
  // Capture phase on window: runs before feature-level window listeners (e.g. the designer).
  window.addEventListener('keydown', onKeydown, true)
}

function defaultInitialFocus(root: HTMLElement): HTMLElement | null {
  const field = root.querySelector<HTMLElement>(
    'input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled])',
  )
  if (field) return field
  return focusableWithin(root).find((el) => el.tagName === 'BUTTON' && !el.dataset.overlayClose) ?? null
}

/** Register a layer with the overlay manager for as long as `options.open()` is true. */
export function useOverlay(options: OverlayOptions): void {
  let entry: OverlayEntry | null = null

  async function activate() {
    if (entry || typeof document === 'undefined') return
    bindListener()
    entry = {
      id: nextId++,
      options,
      opener: document.activeElement instanceof HTMLElement ? document.activeElement : null,
    }
    stack.push(entry)
    await nextTick()
    syncInert()
    const root = options.element.value
    if (!root) return
    // Later layers always stack above earlier ones, whatever their DOM order (teleport anchors).
    const layer = (root.closest('.cr-overlay-root') as HTMLElement | null) ?? root
    const baseZ = Number.parseInt(getComputedStyle(layer).zIndex, 10)
    if (Number.isFinite(baseZ) && options.modal !== false) layer.style.zIndex = String(baseZ + stack.length)
    const target = options.initialFocus?.() ?? (options.modal === false ? null : defaultInitialFocus(root))
    ;(target ?? root).focus({ preventScroll: true })
  }

  function deactivate() {
    if (!entry) return
    const current = entry
    entry = null
    const index = stack.findIndex((e) => e.id === current.id)
    if (index >= 0) stack.splice(index, 1)
    syncInert()
    const restore =
      typeof options.restoreFocus === 'function' ? options.restoreFocus() : options.restoreFocus !== false
    if (restore && current.opener && document.contains(current.opener)) {
      current.opener.focus({ preventScroll: true })
    }
  }

  watch(
    () => options.open(),
    (isOpen) => {
      if (isOpen) void activate()
      else deactivate()
    },
    { immediate: true },
  )

  onBeforeUnmount(deactivate)
}

/** True when the browser can teleport overlays to <body> (false during SSR unit renders). */
export const canTeleport = typeof document !== 'undefined'
