// YAML / JSON import and export of topology documents.
import { parse, stringify } from 'yaml'
import { defaultPlaneForNode, serverDefaultLinkPlane } from './compat'
import type { LinkType, TopologyDoc } from './types'

export function exportYaml(doc: TopologyDoc): string {
  // Plain JSON-compatible data: loads through the domain model (Topology.parse) unchanged.
  return stringify(JSON.parse(JSON.stringify(doc)), { lineWidth: 0, sortMapEntries: false })
}

export function exportJson(doc: TopologyDoc): string {
  return `${JSON.stringify(doc, null, 2)}\n`
}

export class ImportError extends Error {}

/** Parse a YAML or JSON topology document. Structural problems are reported, not repaired. */
export function parseDocument(text: string): TopologyDoc {
  let data: unknown
  try {
    data = parse(text)
  } catch (e) {
    throw new ImportError(`Not valid YAML or JSON: ${(e as Error).message.split('\n')[0]}`)
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) {
    throw new ImportError('A topology document is a mapping with a name, nodes and links.')
  }
  const d = data as Record<string, unknown>
  if (typeof d.name !== 'string' || !d.name) throw new ImportError('The document has no name.')
  if (!Array.isArray(d.nodes)) throw new ImportError('The document has no nodes list.')
  if (d.links !== undefined && !Array.isArray(d.links)) throw new ImportError('links must be a list.')
  const nodes = d.nodes as Record<string, unknown>[]
  for (const n of nodes) {
    if (typeof n !== 'object' || n === null || typeof n.id !== 'string') {
      throw new ImportError('Every node needs an id.')
    }
  }
  const norm = {
    ...d,
    nodes: nodes.map((n) => ({
      ...n,
      // the server fills omitted planes from the type; do the same so the canvas can style them
      plane: n.plane ?? defaultPlaneForNode(String(n.type)),
      ports: (Array.isArray(n.ports) ? n.ports : []).map((p: Record<string, unknown>) => ({
        ...p,
        type: p.type ?? 'data',
      })),
    })),
    links: ((d.links as Record<string, unknown>[] | undefined) ?? []).map(normalizeLink),
  }
  return norm as unknown as TopologyDoc
}

/** Links may use the "node:port" shorthand for endpoints; the designer works with mappings. */
function normalizeLink(link: Record<string, unknown>): Record<string, unknown> {
  const eps = link.endpoints
  if (!Array.isArray(eps) || eps.length !== 2) throw new ImportError(`Link ${String(link.id)} needs two endpoints.`)
  return {
    ...link,
    plane: link.plane ?? serverDefaultLinkPlane(link.type as LinkType),
    endpoints: eps.map((e) => {
      if (typeof e === 'string') {
        const [node, ...port] = e.split(':')
        return { node, port: port.join(':') }
      }
      return e
    }),
  }
}
