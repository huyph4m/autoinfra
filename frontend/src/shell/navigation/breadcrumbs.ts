import { onBeforeUnmount, reactive, watchEffect } from 'vue'
import type { RailGroup, RailItem } from './rail'
import { RAIL_GROUP_LABELS } from './rail'

/**
 * Breadcrumbs and document titles (UX-AUDIT §6.4): Area › List › Object › Tab, one H1 per page,
 * `document.title` = "Object — List — AutoInfra".
 */

export interface Crumb {
  label: string
  to?: string
  /** Mono identifier shown on hover/focus (e.g. `ins_7f3a9c21`). */
  id?: string
}

export interface PageObjectContext {
  /** Display name of the object the page is about. */
  title?: string
  id?: string
  /** Replaces the default List crumb(s), e.g. Scenarios › IPS inline evaluation for the designer. */
  trail?: Crumb[]
  /** Current tab or sub-view label. */
  tab?: string
}

const pageObject = reactive<{ value: PageObjectContext | null; owner: number }>({ value: null, owner: 0 })
let ownerSeq = 0

export function readPageObject(): PageObjectContext | null {
  return pageObject.value
}

export function clearPageObject(): void {
  pageObject.value = null
  pageObject.owner = 0
}

/**
 * Let a view describe its object for the breadcrumb and document title. The getter is tracked
 * reactively and cleared when the view unmounts.
 */
export function usePageObject(getter: () => PageObjectContext | null): void {
  const owner = ++ownerSeq
  const stop = watchEffect(() => {
    pageObject.value = getter()
    pageObject.owner = owner
  })
  onBeforeUnmount(() => {
    stop()
    if (pageObject.owner === owner) clearPageObject()
  })
}

export const APP_NAME = 'AutoInfra'

export interface CrumbInput {
  path: string
  hasParams: boolean
  routeTitle: string | null
  queryTab: string | null
  active: RailItem | null
  groups: readonly RailGroup[]
  object: PageObjectContext | null
}

function humanizeTab(tab: string): string {
  const cleaned = tab.replace(/[-_]+/g, ' ').trim()
  if (!cleaned) return ''
  if (cleaned.toLowerCase() === 'ipam') return 'IPAM'
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1)
}

export function buildCrumbs(input: CrumbInput): Crumb[] {
  const crumbs: Crumb[] = []
  const { active, object } = input
  if (active) {
    const area = RAIL_GROUP_LABELS[active.group]
    if (area) crumbs.push({ label: area })
    const onList = !input.hasParams && (input.path === active.to || input.path === `${active.to}/`)
    if (object?.trail?.length) crumbs.push(...object.trail)
    else crumbs.push({ label: active.label, to: onList && !object?.title ? undefined : active.to })
  }
  if (object?.title) {
    crumbs.push({ label: object.title, id: object.id })
  } else if (!active && input.routeTitle) {
    crumbs.push({ label: input.routeTitle })
  } else if (active && input.hasParams && input.routeTitle && !object?.trail?.length) {
    crumbs.push({ label: input.routeTitle })
  }
  const tab = object?.tab ?? (input.queryTab ? humanizeTab(input.queryTab) : '')
  if (tab) crumbs.push({ label: tab })
  if (crumbs.length > 0) {
    const last = crumbs[crumbs.length - 1]
    crumbs[crumbs.length - 1] = { ...last, to: undefined }
  }
  return crumbs
}

/** "Object — List — AutoInfra" (§6.4). */
export function buildDocumentTitle(input: CrumbInput): string {
  const parts: string[] = []
  if (input.object?.title) parts.push(input.object.title)
  const list = input.object?.trail?.length
    ? input.object.trail[0].label
    : input.active?.label ?? input.routeTitle ?? ''
  if (list && list !== parts[0]) parts.push(list)
  parts.push(APP_NAME)
  return parts.join(' — ')
}
