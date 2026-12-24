import { ref } from 'vue'

/**
 * Designer Edit / Live mode (UX-AUDIT S-12/S-13, UX-013). Live shows the runtime overlay and the
 * in-canvas lifecycle controls of the launched range (A3 item 4); Edit hides them. The canvas
 * itself behaves the same in both modes.
 */
export type DesignerMode = 'edit' | 'live'

export const designerMode = ref<DesignerMode>('edit')
/** Set once the user picks a mode, so a launch does not override an explicit choice. */
export const modeChosen = ref(false)

export function setDesignerMode(mode: DesignerMode, explicit = true): void {
  designerMode.value = mode
  if (explicit) modeChosen.value = true
}

const OUTLINE_KEY = 'cyberrange.designer.outline'

type OutlinePreference = 'open' | 'closed' | 'auto'

function readOutline(): OutlinePreference {
  try {
    const v = typeof window === 'undefined' ? null : window.localStorage.getItem(OUTLINE_KEY)
    return v === 'open' || v === 'closed' ? v : 'auto'
  } catch {
    return 'auto'
  }
}

const outlinePreference = ref<OutlinePreference>(readOutline())

/**
 * Left Outline panel visibility. Until the user chooses, it opens for a scenario that has nodes
 * and stays closed on a blank canvas so the creator and canvas keep their full width.
 */
export const outlineOpen = ref<boolean>(outlinePreference.value === 'open')

export function syncOutlineForContent(hasNodes: boolean): void {
  if (outlinePreference.value === 'auto') outlineOpen.value = hasNodes
}

export function toggleOutline(): void {
  outlineOpen.value = !outlineOpen.value
  outlinePreference.value = outlineOpen.value ? 'open' : 'closed'
  try {
    window.localStorage.setItem(OUTLINE_KEY, outlinePreference.value)
  } catch {
    /* restricted storage */
  }
}
