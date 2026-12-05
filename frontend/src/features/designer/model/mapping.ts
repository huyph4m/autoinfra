// Graph <-> topology mapping. The canvas is a view: the topology document is the source of
// truth and layout positions / sticky notes travel in `layout`, which the server excludes from
// the content hash. Fields the designer does not edit are carried through untouched.
import { autoLayout } from './layout'
import type { CanvasNoteDoc, LayoutDoc, TopoLink, TopoNode, TopologyDoc } from './types'

export interface GNode {
  id: string
  type: 'component' | 'note'
  position: { x: number; y: number }
  data: ComponentData | NoteData
  [k: string]: unknown
}
export interface ComponentData {
  node: TopoNode
  extra?: Record<string, unknown>
}
export interface NoteData {
  text: string
  color?: string | null
  width?: number | null
  height?: number | null
}
export interface GEdge {
  id: string
  source: string
  target: string
  sourceHandle: string
  targetHandle: string
  type: 'typed'
  data: { link: TopoLink }
  [k: string]: unknown
}

/** Everything in the document the canvas does not own. */
export interface Meta {
  name: string
  view: Record<string, unknown>
  [k: string]: unknown
}

const clone = <T>(v: T): T => JSON.parse(JSON.stringify(v)) as T
const round = (n: number) => Math.round(n * 10) / 10

export function isComponent(n: GNode): n is GNode & { data: ComponentData } {
  return n.type === 'component'
}
export function isNote(n: GNode): n is GNode & { data: NoteData } {
  return n.type === 'note'
}

export function topologyToGraph(doc: TopologyDoc): { meta: Meta; nodes: GNode[]; edges: GEdge[] } {
  const { nodes: topoNodes, links, layout, ...rest } = clone(doc)
  const hints = layout?.nodes ?? {}
  const missing = topoNodes.some((n) => !hints[n.id])
  const auto = missing ? autoLayout(topoNodes, links) : {}
  const nodes: GNode[] = topoNodes.map((n) => {
    const h = hints[n.id]
    const pos = h ? { x: h.x, y: h.y } : auto[n.id]
    return { id: n.id, type: 'component', position: pos, data: { node: n, extra: h?.extra } }
  })
  for (const note of layout?.notes ?? []) {
    nodes.push({
      id: note.id,
      type: 'note',
      position: { x: note.x, y: note.y },
      data: { text: note.text, color: note.color ?? null, width: note.width ?? null, height: note.height ?? null },
    })
  }
  const edges: GEdge[] = links.map(linkToEdge)
  return { meta: { ...rest, view: layout?.view ?? {} }, nodes, edges }
}

export function linkToEdge(link: TopoLink): GEdge {
  const [a, b] = link.endpoints
  return {
    id: link.id,
    source: a.node,
    sourceHandle: a.port,
    target: b.node,
    targetHandle: b.port,
    type: 'typed',
    data: { link },
  }
}

export function graphToTopology(meta: Meta, nodes: GNode[], edges: GEdge[]): TopologyDoc {
  const { view, ...rest } = meta
  const comps = nodes.filter(isComponent).sort((a, b) => a.id.localeCompare(b.id))
  const layout: LayoutDoc = { nodes: {}, notes: [], view: clone(view ?? {}) }
  for (const n of comps) {
    const entry: LayoutDoc['nodes'][string] = { x: round(n.position.x), y: round(n.position.y) }
    if (n.data.extra && Object.keys(n.data.extra).length) entry.extra = clone(n.data.extra)
    layout.nodes[n.id] = entry
  }
  for (const n of nodes.filter(isNote).sort((a, b) => a.id.localeCompare(b.id))) {
    const note: CanvasNoteDoc = { id: n.id, text: n.data.text, x: round(n.position.x), y: round(n.position.y) }
    if (n.data.width) note.width = round(n.data.width)
    if (n.data.height) note.height = round(n.data.height)
    if (n.data.color) note.color = n.data.color
    layout.notes.push(note)
  }
  const links = edges.map((e) => clone(e.data.link)).sort((a, b) => a.id.localeCompare(b.id))
  return clone({ ...rest, nodes: comps.map((n) => n.data.node), links, layout }) as TopologyDoc
}

/** The document without designer hints: what the server hashes. */
export function contentOf(doc: TopologyDoc): Omit<TopologyDoc, 'layout'> {
  const { layout: _layout, ...content } = doc
  void _layout
  return content
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical)
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Record<string, unknown>)
        .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        .map(([k, v]) => [k, canonical(v)]),
    )
  }
  return value
}

/** Stable text of the topology content (layout excluded; collections in id order). */
export function contentKey(doc: TopologyDoc): string {
  const c = contentOf(doc) as Record<string, unknown>
  const byId = (list: unknown) =>
    Array.isArray(list)
      ? [...list].sort((a: { id: string }, b: { id: string }) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
      : list
  const nodes = (byId(c.nodes) as { ports?: unknown }[]).map((n) => ({ ...n, ports: byId(n.ports) }))
  return JSON.stringify(canonical({ ...c, nodes, links: byId(c.links), expected_flows: byId(c.expected_flows) }))
}
