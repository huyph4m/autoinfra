/**
 * Pure, DOM-free logic behind the Revision 3 shell kit (T69). Components stay thin and every
 * keyboard / validation / chart rule here is covered by node-environment unit tests.
 */

// ---------------------------------------------------------------- keyboard navigation

export type NavKey = 'prev' | 'next' | 'first' | 'last' | null

/** Map a keyboard key to a roving-focus move for the given orientation. */
export function navKeyFor(key: string, orientation: 'horizontal' | 'vertical' = 'horizontal'): NavKey {
  if (key === 'Home') return 'first'
  if (key === 'End') return 'last'
  if (orientation === 'horizontal') {
    if (key === 'ArrowLeft') return 'prev'
    if (key === 'ArrowRight') return 'next'
  } else {
    if (key === 'ArrowUp') return 'prev'
    if (key === 'ArrowDown') return 'next'
  }
  return null
}

/** Next index for a roving move, skipping disabled entries; wraps around. Returns -1 when none enabled. */
export function moveIndex(
  current: number,
  move: Exclude<NavKey, null>,
  disabled: readonly boolean[],
): number {
  const n = disabled.length
  const enabled = (i: number) => !disabled[i]
  if (!disabled.some((d) => !d)) return -1
  if (move === 'first') return disabled.findIndex((d) => !d)
  if (move === 'last') {
    for (let i = n - 1; i >= 0; i -= 1) if (enabled(i)) return i
  }
  const step = move === 'next' ? 1 : -1
  let i = current
  for (let k = 0; k < n; k += 1) {
    i = (i + step + n) % n
    if (enabled(i)) return i
  }
  return current
}

export interface TabItem {
  id: string
  label: string
  count?: number
  disabled?: boolean
}

export interface SettingsLink {
  id: string
  label: string
  to: string
  description?: string
  external?: boolean
}

export interface SplitAction {
  id: string
  label: string
  disabled?: boolean
}

// ---------------------------------------------------------------- wizard

export interface WizardStepDef {
  id: string
  label: string
  /** Returns an error message (or code) when the step is invalid, otherwise null/''. */
  validate?: () => string | null | undefined
}

export type WizardStepState = 'done' | 'current' | 'upcoming'

export interface WizardState {
  index: number
  /** Highest step index that was validly reached. */
  reached: number
  error: string
}

export function wizardStepStates(count: number, index: number): WizardStepState[] {
  return Array.from({ length: count }, (_, i) =>
    i < index ? 'done' : i === index ? 'current' : 'upcoming',
  )
}

/** Advance one step only when the current step validates. Fail closed on unknown index. */
export function wizardNext(steps: readonly WizardStepDef[], state: WizardState): WizardState {
  if (state.index < 0 || state.index >= steps.length) {
    return { ...state, error: 'wizard_invalid_step' }
  }
  const error = steps[state.index].validate?.() || ''
  if (error) return { ...state, error }
  if (state.index >= steps.length - 1) return { ...state, error: '' }
  const index = state.index + 1
  return { index, reached: Math.max(state.reached, index), error: '' }
}

/** Back never validates and never clears data (data lives with the caller). */
export function wizardBack(state: WizardState): WizardState {
  return { ...state, index: Math.max(0, state.index - 1), error: '' }
}

/** True when any value in a record is non-empty (drives Cancel confirmation). */
export function hasEnteredData(data: unknown): boolean {
  if (data === null || data === undefined) return false
  if (typeof data === 'string') return data.trim() !== ''
  if (typeof data === 'number' || typeof data === 'boolean') return true
  if (Array.isArray(data)) return data.some(hasEnteredData)
  if (typeof data === 'object') return Object.values(data as Record<string, unknown>).some(hasEnteredData)
  return false
}

// ---------------------------------------------------------------- tree

export interface TreeNodeData {
  id: string
  label: string
  status?: 'ok' | 'warning' | 'danger' | 'info' | 'neutral'
  statusLabel?: string
  children?: TreeNodeData[]
}

export interface FlatTreeRow {
  node: TreeNodeData
  level: number
  parentId: string | null
  expanded: boolean | null
  posInSet: number
  setSize: number
}

export function flattenTree(nodes: readonly TreeNodeData[], expanded: ReadonlySet<string>): FlatTreeRow[] {
  const rows: FlatTreeRow[] = []
  const walk = (list: readonly TreeNodeData[], level: number, parentId: string | null) => {
    list.forEach((node, i) => {
      const hasKids = !!node.children?.length
      const isOpen = hasKids && expanded.has(node.id)
      rows.push({
        node,
        level,
        parentId,
        expanded: hasKids ? isOpen : null,
        posInSet: i + 1,
        setSize: list.length,
      })
      if (isOpen) walk(node.children ?? [], level + 1, node.id)
    })
  }
  walk(nodes, 1, null)
  return rows
}

export interface TreeKeyResult {
  focusId: string | null
  expanded: Set<string>
  activate: boolean
}

/** WAI-ARIA tree keyboard model: arrows, Home/End, Enter/Space activate. */
export function treeKey(key: string, rows: readonly FlatTreeRow[], focusId: string | null, expanded: ReadonlySet<string>): TreeKeyResult {
  const next = new Set(expanded)
  const idx = rows.findIndex((r) => r.node.id === focusId)
  const row = idx >= 0 ? rows[idx] : null
  const result = (id: string | null, activate = false): TreeKeyResult => ({ focusId: id, expanded: next, activate })
  if (!row) return result(rows[0]?.node.id ?? null)
  switch (key) {
    case 'ArrowDown':
      return result(rows[Math.min(idx + 1, rows.length - 1)].node.id)
    case 'ArrowUp':
      return result(rows[Math.max(idx - 1, 0)].node.id)
    case 'Home':
      return result(rows[0].node.id)
    case 'End':
      return result(rows[rows.length - 1].node.id)
    case 'ArrowRight':
      if (row.expanded === false) {
        next.add(row.node.id)
        return result(row.node.id)
      }
      if (row.expanded === true) return result(rows[idx + 1]?.node.id ?? row.node.id)
      return result(row.node.id)
    case 'ArrowLeft':
      if (row.expanded === true) {
        next.delete(row.node.id)
        return result(row.node.id)
      }
      return result(row.parentId ?? row.node.id)
    case 'Enter':
    case ' ':
      return result(row.node.id, true)
    default:
      return result(row.node.id)
  }
}

// ---------------------------------------------------------------- tag input

export function normaliseTag(raw: string): string {
  return raw.trim().replace(/\s+/g, ' ')
}

export function addTag(tags: readonly string[], raw: string, max = Number.POSITIVE_INFINITY): string[] {
  const tag = normaliseTag(raw)
  if (!tag) return [...tags]
  if (tags.some((t) => t.toLowerCase() === tag.toLowerCase())) return [...tags]
  if (tags.length >= max) return [...tags]
  return [...tags, tag]
}

export function removeTag(tags: readonly string[], tag: string): string[] {
  return tags.filter((t) => t !== tag)
}

export function filterSuggestions(
  suggestions: readonly string[],
  tags: readonly string[],
  query: string,
  limit = 8,
): string[] {
  const q = query.trim().toLowerCase()
  const taken = new Set(tags.map((t) => t.toLowerCase()))
  return suggestions
    .filter((s) => !taken.has(s.toLowerCase()) && (q === '' || s.toLowerCase().includes(q)))
    .slice(0, limit)
}

// ---------------------------------------------------------------- file dropzone

export interface FileLike {
  name: string
  size: number
  type?: string
}

export interface DropzoneRejection {
  name: string
  code: 'file_too_large' | 'file_empty' | 'too_many_files' | 'file_rejected'
  message: string
}

export interface DropzoneResult<F extends FileLike> {
  accepted: F[]
  rejected: DropzoneRejection[]
}

/**
 * Size checks happen before anything reads file content (invariant 14). `check` is the caller's
 * hook (e.g. a server-declared limit); it returns an error message to reject a file.
 */
export function screenFiles<F extends FileLike>(
  files: readonly F[],
  opts: { maxBytes?: number; maxFiles?: number; check?: (file: F) => string | null | undefined } = {},
): DropzoneResult<F> {
  const accepted: F[] = []
  const rejected: DropzoneRejection[] = []
  for (const file of files) {
    if (opts.maxFiles !== undefined && accepted.length >= opts.maxFiles) {
      rejected.push({ name: file.name, code: 'too_many_files', message: `Only ${opts.maxFiles} file(s) allowed.` })
      continue
    }
    if (file.size <= 0) {
      rejected.push({ name: file.name, code: 'file_empty', message: 'File is empty.' })
      continue
    }
    if (opts.maxBytes !== undefined && file.size > opts.maxBytes) {
      rejected.push({
        name: file.name,
        code: 'file_too_large',
        message: `File exceeds the ${formatBytes(opts.maxBytes)} limit.`,
      })
      continue
    }
    const hook = opts.check?.(file)
    if (hook) {
      rejected.push({ name: file.name, code: 'file_rejected', message: hook })
      continue
    }
    accepted.push(file)
  }
  return { accepted, rejected }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${+(n / 1024).toFixed(1)} KB`
  if (n < 1024 ** 3) return `${+(n / 1024 / 1024).toFixed(1)} MB`
  return `${+(n / 1024 ** 3).toFixed(1)} GB`
}

// ---------------------------------------------------------------- charts

export interface ChartPoint {
  /** Epoch milliseconds. */
  t: number
  v: number
}

export interface ChartSeries {
  id: string
  label: string
  points: readonly ChartPoint[]
  unit?: string
}

/** Data-visualisation slots (§9.8, §9.13): themed through `--cr-viz-1…8`. */
export const SERIES_COLORS = [
  'var(--cr-viz-1)',
  'var(--cr-viz-2)',
  'var(--cr-viz-3)',
  'var(--cr-viz-4)',
  'var(--cr-viz-5)',
  'var(--cr-viz-6)',
  'var(--cr-viz-7)',
  'var(--cr-viz-8)',
] as const

export function niceCeil(v: number): number {
  if (!Number.isFinite(v) || v <= 0) return 1
  const exp = 10 ** Math.floor(Math.log10(v))
  const f = v / exp
  const nice = f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10
  return nice * exp
}

export interface ChartScale {
  tMin: number
  tMax: number
  vMax: number
  x: (t: number) => number
  y: (v: number) => number
}

export function buildScale(
  series: readonly ChartSeries[],
  width: number,
  height: number,
  pad: { l: number; r: number; t: number; b: number },
): ChartScale {
  const pts = series.flatMap((s) => s.points).filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v))
  const tMin = pts.length ? Math.min(...pts.map((p) => p.t)) : 0
  const tMax = pts.length ? Math.max(...pts.map((p) => p.t)) : 1
  const vMax = niceCeil(pts.length ? Math.max(...pts.map((p) => p.v), 0) : 1)
  const innerW = Math.max(1, width - pad.l - pad.r)
  const innerH = Math.max(1, height - pad.t - pad.b)
  return {
    tMin,
    tMax,
    vMax,
    // A single timestamp is centred rather than dividing by zero.
    x: (t) => pad.l + (tMax === tMin ? innerW / 2 : ((t - tMin) / (tMax - tMin)) * innerW),
    y: (v) => pad.t + innerH - (Math.max(0, Math.min(v, vMax)) / vMax) * innerH,
  }
}

function r(n: number): string {
  return String(Math.round(n * 100) / 100)
}

/** Polyline path; null for no data. A single point yields a zero-length segment (rendered as a dot). */
export function linePath(points: readonly ChartPoint[], scale: Pick<ChartScale, 'x' | 'y'>): string | null {
  const sorted = [...points].filter((p) => Number.isFinite(p.t) && Number.isFinite(p.v)).sort((a, b) => a.t - b.t)
  if (!sorted.length) return null
  return sorted.map((p, i) => `${i === 0 ? 'M' : 'L'}${r(scale.x(p.t))} ${r(scale.y(p.v))}`).join(' ')
}

/** Latest value = value of the point with the greatest timestamp (ties: last in input). */
export function latestPoint(points: readonly ChartPoint[]): ChartPoint | null {
  let best: ChartPoint | null = null
  for (const p of points) {
    if (!Number.isFinite(p.t) || !Number.isFinite(p.v)) continue
    if (best === null || p.t >= best.t) best = p
  }
  return best
}

export function formatValue(v: number | null | undefined, unit = ''): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  const text = String(v)
  return unit ? `${text} ${unit}` : text
}

export function formatAxisTick(v: number): string {
  if (!Number.isFinite(v)) return '—'
  return String(Math.round(v * 100) / 100)
}

export function formatTime(t: number): string {
  return new Date(t).toISOString().replace('T', ' ').slice(0, 19) + 'Z'
}

export type MeterLevel = 'ok' | 'warning' | 'danger'

export interface MeterModel {
  ratio: number
  percent: number
  level: MeterLevel
  markerRatio: number | null
  over: boolean
}

/** Fail closed: unknown/invalid capacity reads as full (danger), never as empty. */
export function meterModel(
  used: number,
  capacity: number,
  opts: { marker?: number | null; warnAt?: number; dangerAt?: number } = {},
): MeterModel {
  const warnAt = opts.warnAt ?? 0.75
  const dangerAt = opts.dangerAt ?? 0.9
  const valid = Number.isFinite(used) && Number.isFinite(capacity) && capacity > 0 && used >= 0
  const raw = valid ? used / capacity : 1
  const ratio = Math.max(0, Math.min(raw, 1))
  const level: MeterLevel = raw >= dangerAt ? 'danger' : raw >= warnAt ? 'warning' : 'ok'
  const marker =
    opts.marker !== null && opts.marker !== undefined && valid && opts.marker >= 0
      ? Math.min(opts.marker / capacity, 1)
      : null
  return { ratio, percent: Math.round(ratio * 1000) / 10, level, markerRatio: marker, over: valid && raw > 1 }
}
