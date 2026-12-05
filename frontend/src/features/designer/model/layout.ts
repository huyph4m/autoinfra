import type { TopoLink, TopoNode } from './types'

export const COLUMN_WIDTH = 320
export const ROW_HEIGHT = 190

/**
 * Deterministic layered layout for documents that carry no layout hints (a template
 * instantiation, an imported file). Layers follow breadth-first distance from the
 * generator/gateway-like roots; a node never moves once placed, so re-running it on the same
 * document gives the same positions.
 */
export function autoLayout(nodes: TopoNode[], links: TopoLink[]): Record<string, { x: number; y: number }> {
  const ids = nodes.map((n) => n.id).sort()
  const adjacent = new Map<string, Set<string>>(ids.map((id) => [id, new Set<string>()]))
  for (const l of links) {
    const [a, b] = l.endpoints
    if (adjacent.has(a.node) && adjacent.has(b.node) && a.node !== b.node) {
      adjacent.get(a.node)!.add(b.node)
      adjacent.get(b.node)!.add(a.node)
    }
  }
  const rootRoles = ['generator', 'access_gateway', 'jump_host', 'controller']
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const layer = new Map<string, number>()
  const order = [...ids].sort((x, y) => {
    const rx = rootRoles.indexOf(byId.get(x)!.role)
    const ry = rootRoles.indexOf(byId.get(y)!.role)
    return (rx < 0 ? 99 : rx) - (ry < 0 ? 99 : ry) || x.localeCompare(y)
  })
  let base = 0
  for (const start of order) {
    if (layer.has(start)) continue
    const queue = [start]
    layer.set(start, base)
    let deepest = base
    while (queue.length) {
      const cur = queue.shift()!
      for (const next of [...adjacent.get(cur)!].sort()) {
        if (!layer.has(next)) {
          layer.set(next, layer.get(cur)! + 1)
          deepest = Math.max(deepest, layer.get(next)!)
          queue.push(next)
        }
      }
    }
    base = deepest + 1
  }
  const rows = new Map<number, number>()
  const out: Record<string, { x: number; y: number }> = {}
  for (const id of order.sort((x, y) => layer.get(x)! - layer.get(y)! || x.localeCompare(y))) {
    const l = layer.get(id)!
    const row = rows.get(l) ?? 0
    rows.set(l, row + 1)
    out[id] = { x: l * COLUMN_WIDTH, y: row * ROW_HEIGHT }
  }
  return out
}
