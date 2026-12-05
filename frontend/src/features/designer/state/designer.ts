// The designer's reactive state container (T17 + T54).
// Authoring runs on T43 node definitions (`/api/v1/definitions/palette`) and saves, validates,
// submits, diffs, and manages layout hints through the T47 Scenario API (`/api/v1/scenarios/*`).
import { computed, reactive, ref, shallowRef } from 'vue'
import { type SchemaValidationIssue, validateAgainstSchema } from '../../../shell'
import { ApiError, api } from '../api/client'
import { evaluateConnection, retypeProblem } from '../model/compat'
import type { Decision } from '../model/compat'
import {
  nodeFromDefinition,
  pinKey,
  resolveNodeDefinition,
} from '../model/definitions'
import { indexDiagnostics } from '../model/diagnostics'
import { ImportError, exportJson, exportYaml, parseDocument } from '../model/documents'
import { History } from '../model/history'
import { isValidName, slug, uniqueName } from '../model/ids'
import {
  contentKey,
  contentOf,
  graphToTopology,
  isComponent,
  isNote,
  linkToEdge,
  topologyToGraph,
} from '../model/mapping'
import type { GEdge, GNode, Meta } from '../model/mapping'
import type {
  DefinitionPaletteCategory,
  DefinitionPaletteEntry,
  DefinitionRecordView,
  Diagnostic,
  DiffView,
  LegacyComponentEntry,
  PortType,
  RevisionView,
  ScenarioSummary,
  ScenarioView,
  TemplateEntry,
  TopoLink,
  TopoNode,
  TopologyDoc,
} from '../model/types'

export type Panel = 'creator' | 'details' | 'link' | null
export type Dialog =
  | 'templates'
  | 'revisions'
  | 'import'
  | 'open'
  | 'identity'
  | 'shortcuts'
  | 'connect'
  | null

export interface Toast {
  id: number
  kind: 'info' | 'error' | 'success'
  text: string
}

export interface VersionConflictState {
  code: string
  message: string
  currentVersion: number | null
  expectedVersion: number | null
  kind: 'draft' | 'layout'
}

const BLANK_META = (): Meta => ({
  schema_version: 1,
  name: 'Untitled scenario',
  description: '',
  view: {},
})

const meta = ref<Meta>(BLANK_META())
const nodes = ref<GNode[]>([])
const edges = ref<GEdge[]>([])
const scenario = ref<ScenarioView | null>(null)
const legacyRevision = ref<RevisionView | null>(null)
const dirty = ref(false)
const contentDirty = ref(false)
const layoutDirty = ref(false)
const saving = ref(false)
const validating = ref(false)
const diagnostics = ref<Diagnostic[]>([])
const diagnosticsStale = ref(false)
const validationHash = ref<string | null>(null)
const everValidated = ref(false)

// T43 Palette & Definition Registry state
const paletteCategories = ref<DefinitionPaletteCategory[]>([])
const palette = ref<DefinitionPaletteEntry[]>([])
const definitionRecords = ref<DefinitionRecordView[]>([])
const legacyComponents = ref<LegacyComponentEntry[]>([])
const templates = ref<TemplateEntry[]>([])
const catalogLoaded = ref(false)
const paletteError = ref<string | null>(null)

// T47 Scenario & Revision lists
const scenarios = ref<ScenarioSummary[]>([])
const revisions = ref<RevisionView[]>([])
const diff = ref<DiffView | null>(null)
const conflict = ref<VersionConflictState | null>(null)

// Inline SchemaForm validation tracking per node ID
const inlineFormIssues = ref<Record<string, SchemaValidationIssue[]>>({})

// Active workspace panels & modals
const panel = ref<Panel>(null)
const dialog = ref<Dialog>(null)
const detailsId = ref<string | null>(null)
const linkId = ref<string | null>(null)
const pendingConnect = ref<{ node: string; port: string } | null>(null)
const toasts = ref<Toast[]>([])
const refusal = ref<string | null>(null)
const live = ref<Record<string, string>>({})
const rangeState = ref<string | null>(null)
const problemsOpen = ref(false)
const needsIdentity = ref(false)

/** Hook installed by `Canvas.vue` so store actions can fit/focus the viewport. */
const viewport = shallowRef<{
  fit: () => void
  focus: (x: number, y: number) => void
  center: () => { x: number; y: number }
} | null>(null)

/** Optional navigation hook installed by `DesignerView.vue` to sync `/designer/:scenarioId`. */
let routeSync: ((scenarioId: string | null) => void) | null = null

export function setDesignerRouteSync(fn: ((scenarioId: string | null) => void) | null) {
  routeSync = fn
}

let history = new History<TopologyDoc>(graphToTopology(meta.value, [], []))
let toastSeq = 0
let clipboard: { nodes: GNode[]; edges: GEdge[] } | null = null
let pasteCount = 0

const diagIndex = computed(() => indexDiagnostics(diagnostics.value))
const componentNodes = computed(() => nodes.value.filter(isComponent))
const topoNodes = computed<TopoNode[]>(() => componentNodes.value.map((n) => n.data.node))
const topoLinks = computed<TopoLink[]>(() => edges.value.map((e) => e.data.link))
const selectedIds = computed(() => nodes.value.filter((n) => n.selected).map((n) => n.id as string))
const selectedEdgeIds = computed(() => edges.value.filter((e) => e.selected).map((e) => e.id))

/** Lookup by `definition_id` (e.g. `'switch'`, `'vm'`) and by `record_id` (`def_...`). */
const paletteByDefId = computed(
  () => new Map(palette.value.map((p) => [p.definition_id, p])),
)
const paletteByRecordId = computed(
  () => new Map(palette.value.map((p) => [p.id, p])),
)
const recordsByVersionKey = computed(
  () => new Map(definitionRecords.value.map((r) => [pinKey(r.definition_id, r.version), r])),
)
const legacyComponentsById = computed(
  () => new Map(legacyComponents.value.map((c) => [c.id, c])),
)

const canUndo = ref(false)
const canRedo = ref(false)

function toDoc(): TopologyDoc {
  return graphToTopology(meta.value, nodes.value, edges.value)
}

let savedSnapshot = JSON.stringify(toDoc())
let savedContentKey = contentKey(toDoc())
let savedLayoutKey = JSON.stringify(toDoc().layout ?? {})
let savedTitle = meta.value.name

function recordBaseline(doc: TopologyDoc, title: string) {
  savedSnapshot = JSON.stringify(doc)
  savedContentKey = contentKey(doc)
  savedLayoutKey = JSON.stringify(doc.layout ?? {})
  savedTitle = title
  contentDirty.value = false
  layoutDirty.value = false
  dirty.value = false
}

function recomputeDirty(doc: TopologyDoc) {
  if (scenario.value) {
    contentDirty.value = contentKey(doc) !== savedContentKey || meta.value.name !== savedTitle
    layoutDirty.value = JSON.stringify(doc.layout ?? {}) !== savedLayoutKey
    dirty.value = contentDirty.value || layoutDirty.value
  } else {
    contentDirty.value = contentKey(doc) !== savedContentKey || meta.value.name !== savedTitle
    layoutDirty.value = JSON.stringify(doc.layout ?? {}) !== savedLayoutKey
    dirty.value = JSON.stringify(doc) !== savedSnapshot
  }
}

function syncHistoryFlags() {
  canUndo.value = history.canUndo
  canRedo.value = history.canRedo
}

function toast(kind: Toast['kind'], text: string) {
  const id = ++toastSeq
  toasts.value.push({ id, kind, text })
  setTimeout(() => dismissToast(id), kind === 'error' ? 9000 : 4500)
}

function dismissToast(id: number) {
  toasts.value = toasts.value.filter((t) => t.id !== id)
}

function describe(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 401) needsIdentity.value = true
    return `${e.message} (${e.code})`
  }
  return e instanceof Error ? e.message : String(e)
}

function commit(markStale = true) {
  const doc = toDoc()
  history.push(doc)
  recomputeDirty(doc)
  if (markStale && everValidated.value) diagnosticsStale.value = true
  syncHistoryFlags()
}

function applyDoc(doc: TopologyDoc, opts: { resetHistory?: boolean; saved?: boolean } = {}) {
  const g = topologyToGraph(doc)
  meta.value = g.meta
  nodes.value = g.nodes as GNode[]
  edges.value = g.edges as GEdge[]
  const canonicalDoc = toDoc()
  if (opts.resetHistory) history = new History<TopologyDoc>(canonicalDoc)
  if (opts.saved) {
    recordBaseline(canonicalDoc, meta.value.name)
  } else {
    recomputeDirty(canonicalDoc)
  }
  syncHistoryFlags()
}

function syncScenarioLocation(scenarioId: string | null) {
  if (routeSync) {
    routeSync(scenarioId)
    return
  }
  try {
    const target = scenarioId ? `/designer/${encodeURIComponent(scenarioId)}` : '/designer'
    if (window.location.pathname !== target) {
      window.history.replaceState(null, '', target)
    }
  } catch {
    /* non-browser environment */
  }
}

function applyScenarioView(view: ScenarioView, opts: { resetHistory?: boolean; fit?: boolean } = {}) {
  const mergedDoc: TopologyDoc = {
    ...view.topology,
    name: view.title || view.topology.name,
    layout: view.layout ?? view.topology.layout ?? { nodes: {}, notes: [], view: {} },
  }
  scenario.value = view
  legacyRevision.value = null
  conflict.value = null
  inlineFormIssues.value = {}
  applyDoc(mergedDoc, { resetHistory: opts.resetHistory ?? false, saved: true })
  if (view.validation) {
    diagnostics.value = view.validation.diagnostics
    validationHash.value = view.validation.topology_hash
    everValidated.value = true
    diagnosticsStale.value = false
  } else {
    diagnostics.value = []
    validationHash.value = view.topology_hash
    everValidated.value = false
    diagnosticsStale.value = false
  }
  syncScenarioLocation(view.id)
  if (opts.fit) setTimeout(() => viewport.value?.fit(), 60)
}

function newScenario(syncUrl = true) {
  scenario.value = null
  legacyRevision.value = null
  revisions.value = []
  diff.value = null
  conflict.value = null
  inlineFormIssues.value = {}
  diagnostics.value = []
  everValidated.value = false
  diagnosticsStale.value = false
  validationHash.value = null
  live.value = {}
  rangeState.value = null
  meta.value = BLANK_META()
  nodes.value = []
  edges.value = []
  const doc = toDoc()
  history = new History<TopologyDoc>(doc)
  recordBaseline(doc, meta.value.name)
  panel.value = null
  syncHistoryFlags()
  if (syncUrl) syncScenarioLocation(null)
}

// ---------------------------------------------------------------- catalog & palette

async function loadCatalog() {
  try {
    const [palResp, defs, tpls, comps] = await Promise.all([
      api.palette(),
      api.definitions().catch(() => [] as DefinitionRecordView[]),
      api.templates(),
      api.legacyComponents().catch(() => [] as LegacyComponentEntry[]),
    ])
    paletteCategories.value = palResp.categories
    palette.value = palResp.categories.flatMap((c) => c.items)
    definitionRecords.value = defs
    templates.value = tpls
    legacyComponents.value = comps
    catalogLoaded.value = true
    paletteError.value = null
  } catch (e) {
    paletteError.value = describe(e)
  }
}

function resolvePaletteEntry(idOrDefId: string): DefinitionPaletteEntry | undefined {
  return paletteByDefId.value.get(idOrDefId) ?? paletteByRecordId.value.get(idOrDefId)
}

// ---------------------------------------------------------------- editing

function allIds(): string[] {
  return nodes.value.map((n) => n.id as string)
}

function viewCenter() {
  return viewport.value?.center() ?? { x: 240, y: 180 }
}

function addDefinition(entry: DefinitionPaletteEntry, at?: { x: number; y: number }): string | null {
  const id = uniqueName(entry.definition_id, allIds())
  const anchor = pendingConnect.value
  let position = at
  if (!position) {
    if (anchor) {
      const from = nodes.value.find((n) => n.id === anchor.node)
      position = from ? { x: from.position.x + 340, y: from.position.y } : viewCenter()
    } else {
      const c = viewCenter()
      const k = componentNodes.value.length
      position = {
        x: Math.round(c.x - 115 + ((k % 3) - 1) * 290),
        y: Math.round(c.y - 70 + Math.floor(k / 3) * 170),
      }
    }
  }
  const node = nodeFromDefinition(entry, id)
  nodes.value = [
    ...nodes.value.map((n) => ({ ...n, selected: false })),
    { id, type: 'component', position: position!, data: { node }, selected: true } as GNode,
  ]
  if (anchor) {
    pendingConnect.value = null
    connectFromAnchor(anchor, node)
  }
  commit()
  return id
}

function connectFromAnchor(anchor: { node: string; port: string }, created: TopoNode) {
  const links = topoLinks.value
  for (const port of created.ports) {
    const d = evaluateConnection(
      { source: anchor.node, sourceHandle: anchor.port, target: created.id, targetHandle: port.id },
      topoNodes.value,
      links,
    )
    if (d.ok) {
      applyConnection(d)
      return
    }
  }
  toast(
    'error',
    `${created.label ?? created.id} has no port that can connect to ${anchor.node}:${anchor.port}.`,
  )
}

function decide(c: {
  source: string
  sourceHandle?: string | null
  target: string
  targetHandle?: string | null
}): Decision {
  return evaluateConnection(
    {
      source: c.source,
      sourceHandle: c.sourceHandle ?? null,
      target: c.target,
      targetHandle: c.targetHandle ?? null,
    },
    topoNodes.value,
    topoLinks.value,
  )
}

function checkConnection(c: {
  source: string
  sourceHandle?: string | null
  target: string
  targetHandle?: string | null
}): boolean {
  const d = decide(c)
  refusal.value = d.ok ? null : (d.reason ?? 'Refused.')
  return d.ok
}

function applyConnection(d: Decision): string | null {
  if (!d.ok || !d.endpoints || !d.linkType || !d.plane) return null
  const [a, b] = d.endpoints
  const id = uniqueName(
    `l-${a.node}-${b.node}`,
    edges.value.map((e) => e.id),
  )
  const link: TopoLink = { id, type: d.linkType, plane: d.plane, endpoints: [a, b] }
  edges.value = [...edges.value, linkToEdge(link) as GEdge]
  commit()
  return id
}

function connect(c: {
  source: string
  sourceHandle?: string | null
  target: string
  targetHandle?: string | null
}): string | null {
  const d = decide(c)
  if (!d.ok) {
    toast('error', d.reason ?? 'That connection is not allowed.')
    return null
  }
  refusal.value = null
  return applyConnection(d)
}

function updateNode(id: string, change: (n: TopoNode) => void, opts: { commit?: boolean } = {}) {
  const target = nodes.value.find((n) => n.id === id)
  if (!target || !isComponent(target)) return
  const next = JSON.parse(JSON.stringify(target.data.node)) as TopoNode
  change(next)
  target.data = { ...target.data, node: next }
  if (opts.commit !== false) commit()
}

function setInlineFormIssues(nodeId: string, issues: SchemaValidationIssue[]) {
  const next = { ...inlineFormIssues.value }
  if (issues.length === 0) {
    delete next[nodeId]
  } else {
    next[nodeId] = issues
  }
  inlineFormIssues.value = next
}

function renamePort(nodeId: string, oldId: string, newId: string): string | null {
  const node = topoNodes.value.find((n) => n.id === nodeId)
  if (!node) return 'Unknown node.'
  if (!/^[A-Za-z0-9][A-Za-z0-9_./-]{0,62}$/.test(newId))
    return 'Port names use letters, digits, and _ . / -.'
  if (node.ports.some((p) => p.id === newId && p.id !== oldId))
    return `Port ${newId} already exists.`
  updateNode(
    nodeId,
    (n) => {
      n.ports = n.ports.map((p) => (p.id === oldId ? { ...p, id: newId } : p))
    },
    { commit: false },
  )
  edges.value = edges.value.map((e) => {
    const eps = e.data.link.endpoints.map((ep) =>
      ep.node === nodeId && ep.port === oldId ? { ...ep, port: newId } : ep,
    ) as TopoLink['endpoints']
    if (eps === e.data.link.endpoints) return e
    return linkToEdge({ ...e.data.link, endpoints: eps }) as GEdge
  })
  commit()
  return null
}

function addPort(nodeId: string, type: PortType, explicitId?: string) {
  const node = topoNodes.value.find((n) => n.id === nodeId)
  if (!node) return
  const id = explicitId
    ? uniqueName(explicitId, node.ports.map((p) => p.id))
    : uniqueName(
        type === 'data' ? 'eth' : type.slice(0, 4),
        node.ports.map((p) => p.id),
      )
  updateNode(nodeId, (n) => {
    n.ports = [...n.ports, { id, type }]
  })
}

function removePort(nodeId: string, portId: string) {
  edges.value = edges.value.filter(
    (e) => !e.data.link.endpoints.some((ep) => ep.node === nodeId && ep.port === portId),
  )
  updateNode(nodeId, (n) => {
    n.ports = n.ports.filter((p) => p.id !== portId)
  })
}

function renameNode(oldId: string, newId: string): string | null {
  if (!isValidName(newId)) return 'IDs use letters, digits, and _ . - (at most 63 characters).'
  if (allIds().includes(newId) && newId !== oldId) return `The id ${newId} is already used.`
  const target = nodes.value.find((n) => n.id === oldId)
  if (!target || !isComponent(target)) return 'Unknown node.'
  const next = JSON.parse(JSON.stringify(target.data.node)) as TopoNode
  next.id = newId
  nodes.value = nodes.value.map((n) =>
    n.id === oldId ? ({ ...n, id: newId, data: { ...n.data, node: next } } as GNode) : n,
  )
  edges.value = edges.value.map((e) => {
    const link = e.data.link
    if (!link.endpoints.some((ep) => ep.node === oldId)) return e
    const eps = link.endpoints.map((ep) =>
      ep.node === oldId ? { ...ep, node: newId } : ep,
    ) as TopoLink['endpoints']
    return linkToEdge({ ...link, endpoints: eps }) as GEdge
  })
  if (detailsId.value === oldId) detailsId.value = newId
  if (oldId in inlineFormIssues.value) {
    const { [oldId]: moved, ...rest } = inlineFormIssues.value
    inlineFormIssues.value = { ...rest, [newId]: moved }
  }
  commit()
  return null
}

function updateLink(id: string, change: (l: TopoLink) => void): string | null {
  const edge = edges.value.find((e) => e.id === id)
  if (!edge) return 'Unknown link.'
  const next = JSON.parse(JSON.stringify(edge.data.link)) as TopoLink
  change(next)
  const types = next.endpoints.map(
    (ep) =>
      topoNodes.value
        .find((n) => n.id === ep.node)
        ?.ports.find((p) => p.id === ep.port)?.type,
  )
  if (types[0] && types[1]) {
    const reason = retypeProblem(next.type, next.plane, types[0], types[1])
    if (reason) return reason
  }
  edge.data = { link: next }
  commit()
  return null
}

function removeSelection() {
  const gone = new Set(selectedIds.value)
  const goneEdges = new Set(selectedEdgeIds.value)
  if (gone.size === 0 && goneEdges.size === 0) return
  nodes.value = nodes.value.filter((n) => !gone.has(n.id as string))
  edges.value = edges.value.filter(
    (e) => !goneEdges.has(e.id) && !gone.has(e.source) && !gone.has(e.target),
  )
  const nextIssues = { ...inlineFormIssues.value }
  for (const id of gone) delete nextIssues[id]
  inlineFormIssues.value = nextIssues
  if (detailsId.value && gone.has(detailsId.value)) closePanel()
  if (linkId.value && goneEdges.has(linkId.value)) closePanel()
  commit()
}

function removeLink(id: string) {
  edges.value = edges.value.filter((e) => e.id !== id)
  if (linkId.value === id) closePanel()
  commit()
}

function addNote(at?: { x: number; y: number }) {
  const id = uniqueName('note', allIds())
  const c = at ?? viewCenter()
  nodes.value = [
    ...nodes.value.map((n) => ({ ...n, selected: false })),
    {
      id,
      type: 'note',
      position: { x: Math.round(c.x - 100), y: Math.round(c.y - 60) },
      data: { text: 'Note', color: 'yellow', width: 220, height: 120 },
      selected: true,
    } as GNode,
  ]
  commit(false)
  return id
}

function updateNote(
  id: string,
  patch: { text?: string; color?: string; width?: number; height?: number },
) {
  const n = nodes.value.find((x) => x.id === id)
  if (!n || !isNote(n)) return
  n.data = { ...n.data, ...patch }
  commit(false)
}

function selectNode(id: string, additive = false) {
  nodes.value = nodes.value.map((n) => ({
    ...n,
    selected: additive ? (n.id === id ? !n.selected : Boolean(n.selected)) : n.id === id,
  }))
  if (!additive) {
    edges.value = edges.value.map((e) => ({ ...e, selected: false }))
  }
}

function cycleSelection(step: 1 | -1): string | null {
  const list = componentNodes.value
  if (list.length === 0) return null
  const currentIdx = list.findIndex((n) => n.selected)
  const nextIdx =
    currentIdx === -1
      ? step === 1
        ? 0
        : list.length - 1
      : (currentIdx + step + list.length) % list.length
  const chosen = list[nextIdx]
  selectNode(chosen.id)
  viewport.value?.focus(chosen.position.x + 115, chosen.position.y + 55)
  return chosen.id
}

function nudgeSelection(dx: number, dy: number) {
  const sel = new Set(selectedIds.value)
  if (sel.size === 0) return
  nodes.value = nodes.value.map((n) =>
    sel.has(n.id as string)
      ? ({ ...n, position: { x: n.position.x + dx, y: n.position.y + dy } } as GNode)
      : n,
  )
  commit(false)
}

function copySelection() {
  const ids = new Set(selectedIds.value)
  if (ids.size === 0) return false
  clipboard = {
    nodes: JSON.parse(JSON.stringify(nodes.value.filter((n) => ids.has(n.id as string)))),
    edges: JSON.parse(
      JSON.stringify(edges.value.filter((e) => ids.has(e.source) && ids.has(e.target))),
    ),
  }
  pasteCount = 0
  return true
}

function paste() {
  if (!clipboard) return
  pasteCount++
  const offset = 40 * pasteCount
  const taken = new Set(allIds())
  const rename = new Map<string, string>()
  const created: GNode[] = []
  for (const n of clipboard.nodes) {
    const id = uniqueName(n.type === 'note' ? 'note' : slug(n.id), taken)
    taken.add(id)
    rename.set(n.id as string, id)
    const copy = JSON.parse(JSON.stringify(n)) as GNode
    copy.id = id
    copy.selected = true
    copy.position = { x: n.position.x + offset, y: n.position.y + offset }
    if (isComponent(copy)) copy.data.node.id = id
    created.push(copy)
  }
  const linkIds = new Set(edges.value.map((e) => e.id))
  const newEdges: GEdge[] = []
  for (const e of clipboard.edges) {
    const link = JSON.parse(JSON.stringify(e.data.link)) as TopoLink
    const id = uniqueName(`l-${rename.get(e.source)}-${rename.get(e.target)}`, linkIds)
    linkIds.add(id)
    link.id = id
    link.endpoints = link.endpoints.map((ep) => ({
      ...ep,
      node: rename.get(ep.node) ?? ep.node,
    })) as TopoLink['endpoints']
    newEdges.push(linkToEdge(link) as GEdge)
  }
  nodes.value = [...nodes.value.map((n) => ({ ...n, selected: false })), ...created]
  edges.value = [...edges.value.map((e) => ({ ...e, selected: false })), ...newEdges]
  commit()
}

function duplicateSelection() {
  if (copySelection()) paste()
}

function selectAll() {
  nodes.value = nodes.value.map((n) => ({ ...n, selected: true }))
}

function undo() {
  const doc = history.undo()
  if (doc) {
    applyDoc(doc)
    if (everValidated.value) diagnosticsStale.value = true
  }
  syncHistoryFlags()
}

function redo() {
  const doc = history.redo()
  if (doc) {
    applyDoc(doc)
    if (everValidated.value) diagnosticsStale.value = true
  }
  syncHistoryFlags()
}

function setName(name: string) {
  meta.value = { ...meta.value, name }
  commit(false)
}

// ---------------------------------------------------------------- panels & dialogs

function openCreator(anchor?: { node: string; port: string }) {
  pendingConnect.value = anchor ?? null
  panel.value = 'creator'
}

function toggleCreator() {
  if (panel.value === 'creator') closePanel()
  else openCreator()
}

function closePanel() {
  panel.value = null
  pendingConnect.value = null
  detailsId.value = null
  linkId.value = null
}

function openDetails(id: string) {
  const n = nodes.value.find((x) => x.id === id)
  if (!n || !isComponent(n)) return
  selectNode(id)
  detailsId.value = id
  linkId.value = null
  panel.value = 'details'
}

function openSelectedDetails(): boolean {
  const firstSelected = selectedIds.value.find((id) => {
    const n = nodes.value.find((q) => q.id === id)
    return n ? isComponent(n) : false
  })
  if (!firstSelected) return false
  openDetails(firstSelected)
  return true
}

function openLink(id: string) {
  linkId.value = id
  detailsId.value = null
  panel.value = 'link'
}

function openDialog(next: Dialog) {
  dialog.value = next
  if (next === 'open') void refreshScenarios()
  if (next === 'revisions' && scenario.value) void refreshRevisions()
}

function closeDialog() {
  dialog.value = null
}

function resolveNodeInfo(node: TopoNode) {
  return resolveNodeDefinition(
    node,
    recordsByVersionKey.value,
    paletteByDefId.value,
    diagIndex.value.byNode.get(node.id) ?? [],
    catalogLoaded.value,
  )
}

// ---------------------------------------------------------------- validation & persistence

function findFirstInvalidPinnedNode(): { nodeId: string; issues: SchemaValidationIssue[] } | null {
  // 1. Check live inline edits in NodeDetails first
  for (const [nodeId, issues] of Object.entries(inlineFormIssues.value)) {
    if (issues.length > 0 && topoNodes.value.some((n) => n.id === nodeId)) {
      return { nodeId, issues }
    }
  }
  // 2. Check all approved definition-pinned nodes against their parameter_schema before saving
  for (const node of topoNodes.value) {
    if (!node.definition) continue
    const resolved = resolveNodeInfo(node)
    if (resolved.status === 'approved' && resolved.schema) {
      const issues = validateAgainstSchema(resolved.schema, node.config ?? {}, '', {
        rootObject: true,
      })
      if (issues.length > 0) {
        return { nodeId: node.id, issues }
      }
    }
  }
  return null
}

function captureVersionConflict(e: unknown, kind: 'draft' | 'layout'): boolean {
  if (e instanceof ApiError && e.status === 409 && e.code === 'version_conflict') {
    const curRaw =
      kind === 'layout'
        ? (e.details.current_layout_version ?? e.details.current_version)
        : (e.details.current_version ?? e.details.current_layout_version)
    const expRaw =
      kind === 'layout'
        ? (e.details.expected_layout_version ?? e.details.expected_version)
        : (e.details.expected_version ?? e.details.expected_layout_version)
    conflict.value = {
      code: e.code,
      message: e.message,
      currentVersion: typeof curRaw === 'number' ? curRaw : null,
      expectedVersion: typeof expRaw === 'number' ? expRaw : null,
      kind,
    }
    toast(
      'error',
      `Version conflict (${e.code}): server is at version ${curRaw ?? '?'}, expected ${expRaw ?? '?'}.`,
    )
    return true
  }
  return false
}

function handleDocError(e: unknown) {
  if (
    e instanceof ApiError &&
    e.details &&
    Array.isArray((e.details as { diagnostics?: unknown }).diagnostics)
  ) {
    diagnostics.value = (e.details as { diagnostics: Diagnostic[] }).diagnostics
    everValidated.value = true
    diagnosticsStale.value = false
    problemsOpen.value = true
  }
  toast('error', describe(e))
}

async function validate(): Promise<boolean> {
  validating.value = true
  try {
    const doc = toDoc()
    let result
    if (scenario.value && !contentDirty.value) {
      result = await api.scenarioDiagnostics(scenario.value.id)
    } else {
      result = await api.validateTopology(contentOf(doc))
    }
    diagnostics.value = result.diagnostics
    validationHash.value = result.topology_hash
    everValidated.value = true
    diagnosticsStale.value = false
    if (result.diagnostics.length > 0) problemsOpen.value = true
    toast(
      result.ok ? 'success' : 'error',
      result.ok
        ? `Valid: ${result.warning_count} warning(s).`
        : `${result.error_count} error(s), ${result.warning_count} warning(s).`,
    )
    return result.ok
  } catch (e) {
    handleDocError(e)
    return false
  } finally {
    validating.value = false
  }
}

async function saveLayoutOnly(): Promise<boolean> {
  if (!scenario.value || saving.value) return false
  saving.value = true
  try {
    const doc = toDoc()
    const saved = await api.saveLayout(
      scenario.value.id,
      doc.layout ?? { nodes: {}, notes: [], view: {} },
      scenario.value.layout_version,
    )
    scenario.value = saved
    conflict.value = null
    savedLayoutKey = JSON.stringify(doc.layout ?? {})
    recomputeDirty(doc)
    toast('success', `Layout saved (${saved.id}).`)
    return true
  } catch (e) {
    if (!captureVersionConflict(e, 'layout')) {
      handleDocError(e)
    }
    return false
  } finally {
    saving.value = false
  }
}

async function save(): Promise<boolean> {
  if (saving.value) return false

  // Reject invalid inline parameter values before saving (Criterion 1 / 2).
  const invalidNode = findFirstInvalidPinnedNode()
  if (invalidNode) {
    openDetails(invalidNode.nodeId)
    const firstIssue = invalidNode.issues[0]
    toast(
      'error',
      `Invalid parameter on ${invalidNode.nodeId} (${firstIssue.path}: ${firstIssue.reason}). Fix errors before saving.`,
    )
    return false
  }

  const current = scenario.value
  const doc = toDoc()

  // Layout-only change on an existing scenario -> `PUT /scenarios/{id}/layout` (never changes topology hash!)
  if (current && !contentDirty.value && layoutDirty.value) {
    return saveLayoutOnly()
  }

  saving.value = true
  try {
    let saved: ScenarioView
    if (!current) {
      saved = await api.createScenario({
        title: meta.value.name,
        summary: typeof meta.value.description === 'string' ? meta.value.description : '',
        topology: contentOf(doc),
        layout: doc.layout,
      })
    } else {
      let expectedVersion = current.version
      const contentChanged = contentKey(doc) !== savedContentKey
      const titleChanged = meta.value.name !== savedTitle

      if (titleChanged && !contentChanged && !layoutDirty.value) {
        saved = await api.updateScenarioMeta(current.id, {
          title: meta.value.name,
          expected_version: expectedVersion,
        })
      } else {
        if (titleChanged) {
          const metaUpdated = await api.updateScenarioMeta(current.id, {
            title: meta.value.name,
            expected_version: expectedVersion,
          })
          expectedVersion = metaUpdated.version
        }
        saved = await api.saveDraft(
          current.id,
          contentOf(doc),
          expectedVersion,
          doc.layout,
        )
      }
    }

    applyScenarioView(saved)
    toast('success', `Draft saved (${saved.id} · v${saved.version}).`)
    if (dialog.value === 'revisions') void refreshRevisions()
    return true
  } catch (e) {
    if (!captureVersionConflict(e, 'draft')) {
      handleDocError(e)
    }
    return false
  } finally {
    saving.value = false
  }
}

async function reloadAfterConflict() {
  if (!scenario.value) {
    conflict.value = null
    return
  }
  await loadScenario(scenario.value.id)
}

function dismissConflict() {
  conflict.value = null
}

async function submitForReview(comment = ''): Promise<boolean> {
  if (!scenario.value || dirty.value) {
    if (!(await save())) return false
  }
  if (!scenario.value) return false
  if (scenario.value.status === 'in_review') {
    toast('info', 'Scenario is already in review.')
    return true
  }
  saving.value = true
  try {
    const submitted = await api.submitScenario(scenario.value.id, comment)
    applyScenarioView(submitted)
    toast('success', `Submitted for review (${submitted.id} · v${submitted.version}).`)
    if (dialog.value === 'revisions') void refreshRevisions()
    return true
  } catch (e) {
    handleDocError(e)
    return false
  } finally {
    saving.value = false
  }
}

async function withdrawReview(): Promise<boolean> {
  if (!scenario.value) return false
  saving.value = true
  try {
    const withdrawn = await api.withdrawScenario(scenario.value.id)
    applyScenarioView(withdrawn)
    toast('info', `Withdrawn back to draft (v${withdrawn.version}).`)
    if (dialog.value === 'revisions') void refreshRevisions()
    return true
  } catch (e) {
    handleDocError(e)
    return false
  } finally {
    saving.value = false
  }
}

async function approveCurrent(comment = ''): Promise<boolean> {
  if (!scenario.value) return false
  try {
    if (scenario.value.status === 'draft') {
      const submitted = await api.submitScenario(scenario.value.id, comment)
      scenario.value = submitted
    }
    const approved = await api.approveScenario(scenario.value.id, comment)
    applyScenarioView(approved)
    toast('success', `Scenario approved as r${approved.approved_number}.`)
    await refreshRevisions()
    return true
  } catch (e) {
    handleDocError(e)
    return false
  }
}

async function rejectCurrent(comment = ''): Promise<boolean> {
  if (!scenario.value) return false
  try {
    const rejected = await api.rejectScenario(scenario.value.id, comment)
    applyScenarioView(rejected)
    toast('info', 'Draft rejected and reopened for editing.')
    await refreshRevisions()
    return true
  } catch (e) {
    handleDocError(e)
    return false
  }
}

async function loadScenario(scenarioId: string) {
  try {
    const view = await api.scenario(scenarioId)
    diff.value = null
    panel.value = null
    applyScenarioView(view, { resetHistory: true, fit: true })
    await refreshRevisions()
  } catch (e) {
    toast('error', describe(e))
  }
}

async function loadRevision(revisionId: string) {
  try {
    const rev = await api.revision(revisionId)
    if (!rev.topology) throw new Error('The revision carries no topology.')
    // If we currently have the owning scenario open, load the revision's topology onto the canvas
    // while keeping the scenario context so the user can inspect or save as draft.
    if (scenario.value && scenario.value.topology_id === rev.topology_id) {
      const merged: TopologyDoc = {
        ...rev.topology,
        layout: scenario.value.layout ?? rev.topology.layout,
      }
      applyDoc(merged, { resetHistory: false })
      diagnostics.value = rev.validation?.diagnostics ?? []
      everValidated.value = Boolean(rev.validation)
      diagnosticsStale.value = false
      validationHash.value = rev.validation?.topology_hash ?? null
      setTimeout(() => viewport.value?.fit(), 60)
      return
    }
    // Otherwise resolve whether a visible scenario wraps this revision's lineage
    const list = await api.scenarios({ status: 'all' }).catch(() => [] as ScenarioSummary[])
    const owning = list.find((s) => s.topology_id === rev.topology_id)
    if (owning) {
      await loadScenario(owning.id)
      return
    }
    // Legacy standalone revision fallback
    scenario.value = null
    legacyRevision.value = { ...rev, topology: undefined }
    applyDoc(rev.topology, { resetHistory: true, saved: true })
    diagnostics.value = rev.validation?.diagnostics ?? []
    everValidated.value = Boolean(rev.validation)
    diagnosticsStale.value = false
    validationHash.value = rev.validation?.topology_hash ?? null
    diff.value = null
    panel.value = null
    setTimeout(() => viewport.value?.fit(), 60)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function refreshScenarios() {
  try {
    scenarios.value = await api.scenarios()
  } catch (e) {
    toast('error', describe(e))
  }
}

async function refreshRevisions() {
  if (!scenario.value) {
    revisions.value = []
    return
  }
  try {
    revisions.value = await api.scenarioRevisions(scenario.value.id)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function showDiff(newRevisionId: string, oldRevisionId: string) {
  if (!scenario.value) return
  try {
    diff.value = await api.scenarioDiff(scenario.value.id, oldRevisionId, newRevisionId)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function loadTemplate(
  entry: TemplateEntry,
  variables: Record<string, unknown>,
  name: string,
  createScenarioImmediately = false,
) {
  try {
    if (createScenarioImmediately) {
      const created = await api.createFromTemplate(entry.id, variables, name || undefined)
      dialog.value = null
      applyScenarioView(created, { resetHistory: true, fit: true })
      toast('success', `Created scenario from ${entry.display_name} (${created.id}).`)
      return
    }
    const result = await api.previewTemplate(entry.id, variables, name || undefined)
    newScenario()
    applyDoc(result.topology, { resetHistory: true })
    savedSnapshot = ''
    savedContentKey = ''
    contentDirty.value = true
    dirty.value = true
    diagnostics.value = result.validation.diagnostics
    everValidated.value = true
    validationHash.value = result.validation.topology_hash
    dialog.value = null
    setTimeout(() => viewport.value?.fit(), 60)
    toast('info', `Loaded template ${entry.display_name}.`)
  } catch (e) {
    handleDocError(e)
  }
}

async function importPackageOrTopology(text: string): Promise<void> {
  // Detect a T47 scenario package (`format: cyberrange.scenario` or top-level `scenario:` + `topology:`)
  if (/^\s*format:\s*cyberrange\.scenario\b/m.test(text) || (/^\s*scenario:\s*$/m.test(text) && /^\s*topology:\s*$/m.test(text))) {
    try {
      const imported = await api.importScenario(text)
      dialog.value = null
      applyScenarioView(imported, { resetHistory: true, fit: true })
      toast('success', `Imported scenario package (${imported.id}).`)
      return
    } catch (e) {
      if (e instanceof ApiError) {
        throw new ImportError(`${e.message} (${e.code})`)
      }
      throw e
    }
  }
  importText(text)
}

function importText(text: string) {
  const doc = parseDocument(text)
  applyDoc(doc, { resetHistory: false })
  commit()
  diagnostics.value = []
  everValidated.value = false
  dialog.value = null
  setTimeout(() => viewport.value?.fit(), 60)
}

function exportAs(kind: 'yaml' | 'json'): string {
  return kind === 'yaml' ? exportYaml(toDoc()) : exportJson(toDoc())
}

// ---------------------------------------------------------------- live state

const RANGE_BADGE: Record<string, string> = {
  active: 'active',
  provisioning: 'provisioning',
  requested: 'provisioning',
  reserved: 'provisioning',
  suspended: 'suspended',
  resetting: 'resetting',
  tearing_down: 'tearing down',
  torn_down: 'torn down',
  failed: 'failed',
}

async function refreshLive() {
  const currentScn = scenario.value
  if (!currentScn) {
    live.value = {}
    rangeState.value = null
    return
  }
  try {
    const insts = await api.instances(currentScn.id)
    const activeInst = insts.find((i) => i.state !== 'archived' && i.state !== 'torn_down') ?? insts[0]
    if (!activeInst) {
      live.value = {}
      rangeState.value = null
      return
    }
    const label = RANGE_BADGE[activeInst.state] ?? activeInst.state
    rangeState.value = label
    live.value = Object.fromEntries(topoNodes.value.map((n) => [n.id, label]))
  } catch {
    // Live state display is best effort; T61 adds dedicated stream & executions drawer.
  }
}

const store = reactive({
  meta,
  nodes,
  edges,
  scenario,
  legacyRevision,
  dirty,
  contentDirty,
  layoutDirty,
  saving,
  validating,
  diagnostics,
  diagnosticsStale,
  validationHash,
  paletteCategories,
  palette,
  definitionRecords,
  legacyComponents,
  templates,
  catalogLoaded,
  paletteError,
  scenarios,
  revisions,
  diff,
  conflict,
  inlineFormIssues,
  panel,
  dialog,
  detailsId,
  linkId,
  pendingConnect,
  toasts,
  refusal,
  live,
  rangeState,
  problemsOpen,
  needsIdentity,
  viewport,
  canUndo,
  canRedo,
  diagIndex,
  selectedIds,
  selectedEdgeIds,
  paletteByDefId,
  paletteByRecordId,
  recordsByVersionKey,
  legacyComponentsById,
  topoNodes,
  topoLinks,
  toDoc,
  commit,
  toast,
  dismissToast,
  loadCatalog,
  resolvePaletteEntry,
  resolveNodeInfo,
  addDefinition,
  addNote,
  updateNote,
  selectNode,
  cycleSelection,
  nudgeSelection,
  checkConnection,
  decide,
  connect,
  updateNode,
  setInlineFormIssues,
  renamePort,
  addPort,
  removePort,
  renameNode,
  updateLink,
  removeSelection,
  removeLink,
  copySelection,
  paste,
  duplicateSelection,
  selectAll,
  undo,
  redo,
  setName,
  newScenario,
  openCreator,
  toggleCreator,
  closePanel,
  openDetails,
  openSelectedDetails,
  openLink,
  openDialog,
  closeDialog,
  validate,
  save,
  saveLayoutOnly,
  reloadAfterConflict,
  dismissConflict,
  submitForReview,
  withdrawReview,
  approveCurrent,
  rejectCurrent,
  loadScenario,
  loadRevision,
  refreshScenarios,
  refreshRevisions,
  showDiff,
  loadTemplate,
  importText,
  importPackageOrTopology,
  exportAs,
  refreshLive,
})

export function useDesigner() {
  return store
}
