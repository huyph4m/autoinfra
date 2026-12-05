// Typed port / typed link compatibility (plan 4.1), the same rules the server validator
// applies, so an incompatible connection is refused at drag time with a reason.
import rules from './compat-rules.json'
import type { Endpoint, LinkType, Plane, PortType, TopoLink, TopoNode } from './types'
import { LINK_TYPES } from './types'

const LINK_PORT_TYPES = rules.link_port_types as Record<LinkType, PortType[]>
const PORT_PLANES = rules.port_planes as Record<PortType, Plane[]>
const EVIDENCE_PORT_TYPES = new Set(rules.evidence_port_types as PortType[])
const DEFAULT_LINK_PLANE = rules.default_link_plane as Partial<Record<LinkType, Plane>>
const DEFAULT_NODE_PLANE = rules.default_node_plane as Record<string, Plane>

export interface Problem {
  code: string
  message: string
}

export function connectionProblems(
  linkType: LinkType,
  a: PortType,
  b: PortType,
  plane?: Plane | null,
): Problem[] {
  const problems: Problem[] = []
  const allowed = LINK_PORT_TYPES[linkType]
  for (const port of [...new Set([a, b])].sort()) {
    if (!allowed.includes(port)) {
      problems.push({
        code: 'port_link_incompatible',
        message: `a ${linkType} link cannot attach to a ${port} port (allowed: ${[...allowed].sort().join(', ')})`,
      })
    }
  }
  if (a !== b) {
    problems.push({
      code: 'port_type_mismatch',
      message: `a link must join ports of one type, not ${a} and ${b}`,
    })
  }
  if (plane) {
    for (const port of [...new Set([a, b])].sort()) {
      if (!PORT_PLANES[port].includes(plane)) {
        problems.push({
          code: EVIDENCE_PORT_TYPES.has(port) ? 'evidence_path_in_band' : 'plane_separation',
          message: `a ${port} port cannot be on a ${plane} link (allowed planes: ${[...PORT_PLANES[port]].sort().join(', ')})`,
        })
      }
    }
  }
  return problems
}

export function isCompatible(linkType: LinkType, a: PortType, b: PortType, plane?: Plane | null): boolean {
  return connectionProblems(linkType, a, b, plane).length === 0
}

export function compatibleLinkTypes(a: PortType, b: PortType): LinkType[] {
  return LINK_TYPES.filter((t) => isCompatible(t, a, b))
}

export function defaultPlaneForLink(linkType: LinkType, a: PortType): Plane {
  return DEFAULT_LINK_PLANE[linkType] ?? PORT_PLANES[a][0]
}

/** The plane the server assigns a link whose ``plane`` is omitted (lab_data unless the type implies one). */
export function serverDefaultLinkPlane(linkType: LinkType): Plane {
  return DEFAULT_LINK_PLANE[linkType] ?? 'lab_data'
}

export function defaultPlaneForNode(nodeType: string): Plane {
  return DEFAULT_NODE_PLANE[nodeType] ?? 'lab_data'
}

const SEGMENT_TYPES = new Set(['network', 'switch', 'router'])

/** The link type a fresh connection between two ports gets; the user can change it later. */
export function pickLinkType(a: PortType, b: PortType, nodeA?: TopoNode, nodeB?: TopoNode): LinkType | null {
  const options = compatibleLinkTypes(a, b)
  if (options.length === 0) return null
  if (a === 'management' && options.includes('oob_management')) return 'oob_management'
  if (options.includes('tap_mirror')) return 'tap_mirror'
  if (options.includes('encrypted_site_to_site')) return 'encrypted_site_to_site'
  if (options.includes('inline_forwarding') && (nodeA?.role === 'inline_dut' || nodeB?.role === 'inline_dut')) {
    const other = nodeA?.role === 'inline_dut' ? nodeB : nodeA
    if (!other || !SEGMENT_TYPES.has(other.type)) return 'inline_forwarding'
  }
  if (options.includes('l2_segment') && (SEGMENT_TYPES.has(nodeA?.type ?? '') || SEGMENT_TYPES.has(nodeB?.type ?? '')))
    return 'l2_segment'
  return options.includes('routed') ? 'routed' : options[0]
}

export interface ConnectionRequest {
  source: string
  sourceHandle: string | null
  target: string
  targetHandle: string | null
}

export interface Decision {
  ok: boolean
  reason?: string
  linkType?: LinkType
  plane?: Plane
  /** Endpoints in link order (a tap_mirror runs from the mirrored segment to the sensor). */
  endpoints?: [Endpoint, Endpoint]
}

/** Decide whether two ports may be joined. Pure: takes the current nodes and links. */
export function evaluateConnection(
  req: ConnectionRequest,
  nodes: TopoNode[],
  links: TopoLink[],
): Decision {
  const refuse = (reason: string): Decision => ({ ok: false, reason })
  if (!req.sourceHandle || !req.targetHandle) return refuse('Drop on a port handle to connect.')
  const a = nodes.find((n) => n.id === req.source)
  const b = nodes.find((n) => n.id === req.target)
  if (!a || !b) return refuse('Both ends of a link must be nodes.')
  const pa = a.ports.find((p) => p.id === req.sourceHandle)
  const pb = b.ports.find((p) => p.id === req.targetHandle)
  if (!pa || !pb) return refuse('Unknown port.')
  if (a.id === b.id && pa.id === pb.id) return refuse('A port cannot be linked to itself.')
  for (const [node, port] of [
    [a, pa],
    [b, pb],
  ] as const) {
    const used = links.find((l) => l.endpoints.some((e) => e.node === node.id && e.port === port.id))
    if (used) return refuse(`Port ${node.id}:${port.id} is already linked (link ${used.id}); a port takes one link.`)
  }
  const type = pickLinkType(pa.type, pb.type, a, b)
  if (!type) {
    if (pa.type !== pb.type) {
      return refuse(`Incompatible ports: a link must join ports of one type, not ${pa.type} and ${pb.type}.`)
    }
    return refuse(`No link type can join two ${pa.type} ports.`)
  }
  const plane = defaultPlaneForLink(type, pa.type)
  let endpoints: [Endpoint, Endpoint] = [
    { node: a.id, port: pa.id },
    { node: b.id, port: pb.id },
  ]
  if (type === 'tap_mirror' && !SEGMENT_TYPES.has(a.type) && SEGMENT_TYPES.has(b.type)) {
    endpoints = [endpoints[1], endpoints[0]]
  }
  return { ok: true, linkType: type, plane, endpoints }
}

/** Reason a link of this type cannot join these two ports, or null when it can. */
export function retypeProblem(type: LinkType, plane: Plane, a: PortType, b: PortType): string | null {
  const problems = connectionProblems(type, a, b, plane)
  return problems.length ? problems.map((p) => p.message).join('; ') : null
}
