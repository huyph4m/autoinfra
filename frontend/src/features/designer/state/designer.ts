// The designer's single state container (module singleton; no store library needed).
// The canvas nodes/edges are the editable working copy; `toDoc()` maps them back to a
// topology document, which is what is saved, validated, diffed, exported and snapshotted.
import { computed, reactive, ref, shallowRef } from 'vue'
import { ApiError, api } from '../api/client'
import { defaultPlaneForNode, evaluateConnection, retypeProblem } from '../model/compat'
import type { Decision } from '../model/compat'
import { indexDiagnostics } from '../model/diagnostics'
import { exportJson, exportYaml, parseDocument } from '../model/documents'
import { History } from '../model/history'
import { isValidName, slug, uniqueName } from '../model/ids'
import { graphToTopology, isComponent, isNote, linkToEdge, topologyToGraph } from '../model/mapping'
import type { GEdge, GNode, Meta } from '../model/mapping'
import { defaultsOf } from '../model/params'
import type {
  Diagnostic,
  DiffView,
  PaletteEntry,
  PortType,
  RevisionView,
  TemplateEntry,
  TopoLink,
  TopoNode,
  TopologyDoc,
  TopologySummary,
} from '../model/types'

export type Panel = 'creator' | 'details' | 'link' | null
export type Dialog = 'templates' | 'revisions' | 'import' | 'open' | 'identity' | 'shortcuts' | null

export interface Toast {
  id: number
  kind: 'info' | 'error' | 'success'
  text: string
}

const BLANK_META = (): Meta => ({ schema_version: 1, name: 'Untitled topology', description: '', view: {} })

const meta = ref<Meta>(BLANK_META())
const nodes = ref<GNode[]>([])
const edges = ref<GEdge[]>([])
const revision = ref<RevisionView | null>(null)
const dirty = ref(false)
const saving = ref(false)
const validating = ref(false)
const diagnostics = ref<Diagnostic[]>([])
const diagnosticsStale = ref(false)
const validationHash = ref<string | null>(null)
const everValidated = ref(false)
const palette = ref<PaletteEntry[]>([])
const templates = ref<TemplateEntry[]>([])
const paletteError = ref<string | null>(null)
const topologies = ref<TopologySummary[]>([])
const revisions = ref<RevisionView[]>([])
const diff = ref<DiffView | null>(null)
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
/** Hook the canvas installs so the store can move/zoom the viewport. */
const viewport = shallowRef<{
  fit: () => void
  focus: (x: number, y: number) => void
  center: () => { x: number; y: number }
} | null>(null)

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
const paletteById = computed(() => new Map(palette.value.map((p) => [p.id, p])))
const canUndo = ref(false)
const canRedo = ref(false)

function toDoc(): TopologyDoc {
  return graphToTopology(meta.value, nodes.value, edges.value)
}

function syncHistoryFlags() {
  canUndo.value = history.canUndo
  canRedo.value = history.canRedo
}

let savedSnapshot = JSON.stringify(toDoc())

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

/** Record the current graph as an undo step and recompute the dirty flag. */
function commit(markStale = true) {
  const doc = toDoc()
  history.push(doc)
  dirty.value = JSON.stringify(doc) !== savedSnapshot
  if (markStale && everValidated.value) diagnosticsStale.value = true
  syncHistoryFlags()
}

function applyDoc(doc: TopologyDoc, opts: { resetHistory?: boolean; saved?: boolean } = {}) {
  const g = topologyToGraph(doc)
  meta.value = g.meta
  nodes.value = g.nodes as GNode[]
  edges.value = g.edges as GEdge[]
  if (opts.resetHistory) history = new History<TopologyDoc>(toDoc())
  if (opts.saved) savedSnapshot = JSON.stringify(toDoc())
  dirty.value = JSON.stringify(toDoc()) !== savedSnapshot
  syncHistoryFlags()
}

function newTopology() {
  revision.value = null
  revisions.value = []
  diff.value = null
  diagnostics.value = []
  everValidated.value = false
  diagnosticsStale.value = false
  validationHash.value = null
  live.value = {}
  rangeState.value = null
  meta.value = BLANK_META()
  nodes.value = []
  edges.value = []
  history = new History<TopologyDoc>(toDoc())
  savedSnapshot = JSON.stringify(toDoc())
  dirty.value = false
  panel.value = null
  syncHistoryFlags()
  writeLocation(null)
}

function writeLocation(revisionId: string | null) {
  try {
    const url = new URL(window.location.href)
    url.hash = revisionId ? `#/revision/${revisionId}` : ''
    window.history.replaceState(null, '', url)
  } catch {
    /* not in a browser */
  }
}

// ---------------------------------------------------------------- catalog

async function loadCatalog() {
  try {
    const [p, t] = await Promise.all([api.components(), api.templates()])
    palette.value = p
    templates.value = t
    paletteError.value = null
  } catch (e) {
    paletteError.value = describe(e)
  }
}

// ---------------------------------------------------------------- editing

function allIds(): string[] {
  return nodes.value.map((n) => n.id as string)
}

function viewCenter() {
  return viewport.value?.center() ?? { x: 120, y: 120 }
}

function nodeFromComponent(entry: PaletteEntry, id: string): TopoNode {
  const node: TopoNode = {
    id,
    type: entry.node_type,
    role: entry.role,
    plane: defaultPlaneForNode(entry.node_type),
    label: entry.display_name,
    component: entry.id,
    ports: entry.default_ports.map((p) => ({ id: p.id, type: p.type ?? 'data' })),
    config_schema: entry.id,
    config: defaultsOf(entry.config_schema),
  }
  const image = entry.images.find((i) => i.status === 'approved') ?? entry.images[0]
  if (image) node.image = { name: image.name, version: image.version, kind: image.kind }
  if (entry.control_class) node.control_class = entry.control_class
  return node
}

function addComponent(entry: PaletteEntry, at?: { x: number; y: number }): string | null {
  if (!entry.selectable) {
    toast('error', `${entry.display_name} is not approved for use yet.`)
    return null
  }
  const id = uniqueName(entry.id, allIds())
  const anchor = pendingConnect.value
  let position = at
  if (!position) {
    if (anchor) {
      const from = nodes.value.find((n) => n.id === anchor.node)
      position = from ? { x: from.position.x + 340, y: from.position.y } : viewCenter()
    } else {
      // a free spot near the middle of the view: a 3-wide grid of cards, no overlap
      const c = viewCenter()
      const k = componentNodes.value.length
      position = { x: c.x - 115 + ((k % 3) - 1) * 290, y: c.y - 70 + Math.floor(k / 3) * 170 }
    }
  }
  const node = nodeFromComponent(entry, id)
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
  toast('error', `${created.label ?? created.id} has no port that can connect to ${anchor.node}:${anchor.port}.`)
}

function decide(c: { source: string; sourceHandle?: string | null; target: string; targetHandle?: string | null }): Decision {
  return evaluateConnection(
    { source: c.source, sourceHandle: c.sourceHandle ?? null, target: c.target, targetHandle: c.targetHandle ?? null },
    topoNodes.value,
    topoLinks.value,
  )
}

/** Check a drag-time connection; remembers the refusal reason so the canvas can show it. */
function checkConnection(c: { source: string; sourceHandle?: string | null; target: string; targetHandle?: string | null }): boolean {
  const d = decide(c)
  refusal.value = d.ok ? null : (d.reason ?? 'Refused.')
  return d.ok
}

function applyConnection(d: Decision): string | null {
  if (!d.ok || !d.endpoints || !d.linkType || !d.plane) return null
  const [a, b] = d.endpoints
  const id = uniqueName(`l-${a.node}-${b.node}`, edges.value.map((e) => e.id))
  const link: TopoLink = { id, type: d.linkType, plane: d.plane, endpoints: [a, b] }
  edges.value = [...edges.value, linkToEdge(link) as GEdge]
  commit()
  return id
}

function connect(c: { source: string; sourceHandle?: string | null; target: string; targetHandle?: string | null }): string | null {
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

function renamePort(nodeId: string, oldId: string, newId: string): string | null {
  const node = topoNodes.value.find((n) => n.id === nodeId)
  if (!node) return 'Unknown node.'
  if (!/^[A-Za-z0-9][A-Za-z0-9_./-]{0,62}$/.test(newId)) return 'Port names use letters, digits, and _ . / -.'
  if (node.ports.some((p) => p.id === newId && p.id !== oldId)) return `Port ${newId} already exists.`
  updateNode(nodeId, (n) => {
    n.ports = n.ports.map((p) => (p.id === oldId ? { ...p, id: newId } : p))
  }, { commit: false })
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

function addPort(nodeId: string, type: PortType) {
  const node = topoNodes.value.find((n) => n.id === nodeId)
  if (!node) return
  const id = uniqueName(type === 'data' ? 'eth' : type.slice(0, 4), node.ports.map((p) => p.id))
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
  nodes.value = nodes.value.map((n) => (n.id === oldId ? ({ ...n, id: newId, data: { ...n.data, node: next } } as GNode) : n))
  edges.value = edges.value.map((e) => {
    const link = e.data.link
    if (!link.endpoints.some((ep) => ep.node === oldId)) return e
    const eps = link.endpoints.map((ep) => (ep.node === oldId ? { ...ep, node: newId } : ep)) as TopoLink['endpoints']
    return linkToEdge({ ...link, endpoints: eps }) as GEdge
  })
  if (detailsId.value === oldId) detailsId.value = newId
  commit()
  return null
}

function updateLink(id: string, change: (l: TopoLink) => void): string | null {
  const edge = edges.value.find((e) => e.id === id)
  if (!edge) return 'Unknown link.'
  const next = JSON.parse(JSON.stringify(edge.data.link)) as TopoLink
  change(next)
  const types = next.endpoints.map((ep) => topoNodes.value.find((n) => n.id === ep.node)?.ports.find((p) => p.id === ep.port)?.type)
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
      position: { x: c.x - 100, y: c.y - 60 },
      data: { text: 'Note', color: 'yellow', width: 220, height: 120 },
      selected: true,
    } as GNode,
  ]
  commit()
  return id
}

function updateNote(id: string, patch: { text?: string; color?: string; width?: number; height?: number }) {
  const n = nodes.value.find((x) => x.id === id)
  if (!n || !isNote(n)) return
  n.data = { ...n.data, ...patch }
  commit()
}

function copySelection() {
  const ids = new Set(selectedIds.value)
  if (ids.size === 0) return false
  clipboard = {
    nodes: JSON.parse(JSON.stringify(nodes.value.filter((n) => ids.has(n.id as string)))),
    edges: JSON.parse(JSON.stringify(edges.value.filter((e) => ids.has(e.source) && ids.has(e.target)))),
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
    link.endpoints = link.endpoints.map((ep) => ({ ...ep, node: rename.get(ep.node) ?? ep.node })) as TopoLink['endpoints']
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
  commit()
}

// ---------------------------------------------------------------- panels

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
  detailsId.value = id
  linkId.value = null
  panel.value = 'details'
}
function openLink(id: string) {
  linkId.value = id
  detailsId.value = null
  panel.value = 'link'
}
function openDialog(d: Dialog) {
  dialog.value = d
  if (d === 'open') void refreshTopologies()
  if (d === 'revisions' && revision.value) void refreshRevisions()
}
function closeDialog() {
  dialog.value = null
}

// ---------------------------------------------------------------- server

async function validate(): Promise<boolean> {
  validating.value = true
  try {
    const result = await api.validate(toDoc())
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

function handleDocError(e: unknown) {
  if (e instanceof ApiError && e.details && Array.isArray((e.details as { diagnostics?: unknown }).diagnostics)) {
    diagnostics.value = (e.details as { diagnostics: Diagnostic[] }).diagnostics
    everValidated.value = true
    diagnosticsStale.value = false
    problemsOpen.value = true
  }
  toast('error', describe(e))
}

async function save(): Promise<boolean> {
  if (saving.value) return false
  saving.value = true
  try {
    const doc = toDoc()
    let saved: RevisionView
    const current = revision.value
    if (!current) saved = await api.createTopology(doc)
    else if (current.status === 'draft') saved = await api.updateDraft(current.id, doc)
    else saved = await api.submitRevision(current.topology_id, doc, current.id)
    revision.value = { ...saved, topology: undefined }
    if (saved.validation) {
      diagnostics.value = saved.validation.diagnostics
      validationHash.value = saved.validation.topology_hash
      everValidated.value = true
      diagnosticsStale.value = false
    }
    savedSnapshot = JSON.stringify(doc)
    dirty.value = false
    writeLocation(saved.id)
    toast('success', `Draft saved (${saved.id}).`)
    if (dialog.value === 'revisions') void refreshRevisions()
    return true
  } catch (e) {
    handleDocError(e)
    return false
  } finally {
    saving.value = false
  }
}

async function submitForReview() {
  if (!(await save())) return
  const ok = await validate()
  if (!ok) {
    toast('error', 'Fix the validation errors before submitting for review.')
    return
  }
  toast('success', 'Saved and valid. An approver can approve this draft from the Revisions dialog.')
}

async function approveCurrent() {
  if (!revision.value) return
  try {
    revision.value = { ...(await api.approve(revision.value.id)), topology: undefined }
    toast('success', `Revision approved as r${revision.value.number}.`)
    await refreshRevisions()
  } catch (e) {
    handleDocError(e)
  }
}

async function loadRevision(id: string) {
  try {
    const rev = await api.revision(id)
    if (!rev.topology) throw new Error('The revision carries no topology.')
    applyDoc(rev.topology, { resetHistory: true, saved: true })
    revision.value = { ...rev, topology: undefined }
    diagnostics.value = rev.validation?.diagnostics ?? []
    everValidated.value = Boolean(rev.validation)
    diagnosticsStale.value = false
    validationHash.value = rev.validation?.topology_hash ?? null
    diff.value = null
    panel.value = null
    writeLocation(rev.id)
    await refreshRevisions()
    setTimeout(() => viewport.value?.fit(), 60)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function refreshTopologies() {
  try {
    topologies.value = await api.topologies()
  } catch (e) {
    toast('error', describe(e))
  }
}

async function refreshRevisions() {
  if (!revision.value) {
    revisions.value = []
    return
  }
  try {
    revisions.value = await api.revisions(revision.value.topology_id)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function showDiff(revisionId: string, against: string) {
  try {
    diff.value = await api.diff(revisionId, against)
  } catch (e) {
    toast('error', describe(e))
  }
}

async function loadTemplate(entry: TemplateEntry, variables: Record<string, unknown>, name: string) {
  try {
    const result = await api.instantiate(entry.id, variables, name || undefined)
    newTopology()
    applyDoc(result.topology, { resetHistory: true })
    // A template starts a new, unsaved topology.
    savedSnapshot = ''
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

function importText(text: string) {
  const doc = parseDocument(text)
  const prior = revision.value
  applyDoc(doc, { resetHistory: false })
  // Imported content replaces the canvas; it is saved as a new draft of the open topology.
  revision.value = prior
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
  resetting: 'resetting',
  tearing_down: 'tearing down',
  torn_down: 'torn down',
  failed: 'failed',
}

/**
 * Per-node live state while a range of this revision is provisioning. The API reports a
 * state per range (not per node), so every node of the topology shows its range's state.
 */
async function refreshLive() {
  const current = revision.value
  if (!current) {
    live.value = {}
    rangeState.value = null
    return
  }
  try {
    const [reservations, ranges] = await Promise.all([api.reservations(), api.ranges()])
    const mine = new Set(reservations.filter((r) => r.topology_revision_id === current.id).map((r) => r.id))
    const range = ranges.filter((r) => mine.has(r.reservation_id)).sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0]
    if (!range) {
      live.value = {}
      rangeState.value = null
      return
    }
    const label = RANGE_BADGE[range.state] ?? range.state
    rangeState.value = label
    live.value = Object.fromEntries(topoNodes.value.map((n) => [n.id, label]))
  } catch {
    // live state is best effort; the editor keeps working without it
  }
}

const store = reactive({
    meta,
    nodes,
    edges,
    revision,
    dirty,
    saving,
    validating,
    diagnostics,
    diagnosticsStale,
    validationHash,
    palette,
    templates,
    paletteError,
    topologies,
    revisions,
    diff,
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
    paletteById,
    topoNodes,
    topoLinks,
    toDoc,
    commit,
    toast,
    dismissToast,
    loadCatalog,
    addComponent,
    addNote,
    updateNote,
    checkConnection,
    connect,
    updateNode,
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
    openCreator,
    toggleCreator,
    closePanel,
    openDetails,
    openLink,
    openDialog,
    closeDialog,
    validate,
    save,
    submitForReview,
    approveCurrent,
    loadRevision,
    refreshTopologies,
    refreshRevisions,
    showDiff,
    loadTemplate,
    importText,
    exportAs,
    newTopology,
    refreshLive,
})

export function useDesigner() {
  return store
}

export type Designer = typeof store
