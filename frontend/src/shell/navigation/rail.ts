import { type FeatureModule, type NavGroup, type NavItemSpec, extractNavItems } from '../registry'

/**
 * Rail v2 (UX-AUDIT §6.2, owner decision Q1): the existing feature navigation items are
 * re-grouped into the object-oriented domains Home · Design · Operate · Evaluate ·
 * Infrastructure · Library · Governance · Administration. Permissions come unchanged from each
 * feature's nav item (A4.1: not permitted → not rendered); routes are untouched.
 */

export type RailGroupId =
  | 'home'
  | 'design'
  | 'operate'
  | 'evaluate'
  | 'infrastructure'
  | 'library'
  | 'governance'
  | 'admin'

export const RAIL_GROUP_ORDER: readonly RailGroupId[] = [
  'home',
  'design',
  'operate',
  'evaluate',
  'infrastructure',
  'library',
  'governance',
  'admin',
]

export const RAIL_GROUP_LABELS: Readonly<Record<RailGroupId, string>> = {
  home: '',
  design: 'Design',
  operate: 'Operate',
  evaluate: 'Evaluate',
  infrastructure: 'Infrastructure',
  library: 'Library',
  governance: 'Governance',
  admin: 'Administration',
}

export interface RailItem {
  /** Stable id; the rendered hook is `nav-item-<id>`. */
  id: string
  label: string
  icon: string
  to: string
  group: RailGroupId
  /** Path prefixes that make this item current; the longest match across the rail wins. */
  activePrefixes: readonly string[]
  badge?: string
}

export interface RailGroup {
  id: RailGroupId
  label: string
  items: RailItem[]
}

interface RailSlot {
  id: string
  group: RailGroupId
  label: string
  icon: string
  /** Feature nav-item ids in priority order; the first permitted one supplies the target. */
  sources: readonly string[]
  activePrefixes?: readonly string[]
}

/** §6.2 order. Reservations and Approvals join when their [BACKEND-ONLY]/[NEW] routes ship. */
const RAIL_SLOTS: readonly RailSlot[] = [
  { id: 'dashboard', group: 'home', label: 'Home', icon: 'home', sources: ['dashboard'], activePrefixes: ['/dashboard', '/welcome'] },
  { id: 'scenarios', group: 'design', label: 'Scenarios', icon: 'scenarios', sources: ['scenarios'], activePrefixes: ['/scenarios'] },
  { id: 'designer', group: 'design', label: 'Designer', icon: 'designer', sources: ['designer'], activePrefixes: ['/designer'] },
  {
    id: 'catalog',
    group: 'design',
    label: 'Catalog',
    icon: 'catalog',
    sources: ['catalog-templates', 'admin-definitions'],
    activePrefixes: ['/scenarios/templates', '/admin/definitions'],
  },
  { id: 'instances', group: 'operate', label: 'Ranges', icon: 'ranges', sources: ['instances'], activePrefixes: ['/instances'] },
  { id: 'admin-vpn', group: 'operate', label: 'Access', icon: 'access', sources: ['admin-vpn'], activePrefixes: ['/admin/vpn'] },
  { id: 'operations-testcases', group: 'evaluate', label: 'Test cases', icon: 'testcases', sources: ['operations-testcases'] },
  { id: 'operations-runs', group: 'evaluate', label: 'Runs', icon: 'runs', sources: ['operations-runs'] },
  { id: 'operations-evidence', group: 'evaluate', label: 'Evidence', icon: 'evidence', sources: ['operations-evidence'] },
  { id: 'operations-poc', group: 'evaluate', label: 'POC programs', icon: 'poc', sources: ['operations-poc'] },
  {
    id: 'virtualization',
    group: 'infrastructure',
    label: 'Virtualization',
    icon: 'virtualization',
    sources: ['virtualization'],
    activePrefixes: ['/virtualization', '/settings/virtualization'],
  },
  {
    id: 'integrations',
    group: 'infrastructure',
    label: 'Integrations',
    icon: 'integrations',
    sources: ['admin-health', 'admin-connections'],
    activePrefixes: ['/admin/health', '/admin/connections'],
  },
  { id: 'knowledge', group: 'library', label: 'Knowledge', icon: 'knowledge', sources: ['knowledge'], activePrefixes: ['/knowledge'] },
  { id: 'admin-audit', group: 'governance', label: 'Audit & policy', icon: 'audit', sources: ['admin-audit'], activePrefixes: ['/admin/audit'] },
  {
    id: 'users-roles',
    group: 'admin',
    label: 'Users & roles',
    icon: 'users',
    sources: ['admin-users', 'admin-roles'],
    activePrefixes: ['/admin/users', '/admin/roles'],
  },
  { id: 'settings', group: 'admin', label: 'Settings', icon: 'settings', sources: ['settings'], activePrefixes: ['/settings'] },
]

const LEGACY_GROUP: Readonly<Record<NavGroup, RailGroupId>> = {
  overview: 'home',
  workspace: 'design',
  knowledge: 'library',
  operations: 'evaluate',
  admin: 'admin',
}

/** Templates live under the scenarios feature without their own legacy nav item. */
function syntheticItems(features: readonly FeatureModule[]): NavItemSpec[] {
  const templatesRoute = features
    .flatMap((f) => f.routes)
    .find((r) => r.path === '/scenarios/templates')
  if (!templatesRoute) return []
  return [
    {
      id: 'catalog-templates',
      label: 'Catalog',
      to: '/scenarios/templates',
      requiredPermissions: templatesRoute.meta?.requiredPermissions ?? ['catalog.view', 'topology.view'],
      permissionMode: templatesRoute.meta?.permissionMode ?? 'all',
    },
  ]
}

export type PermissionCheck = (perms?: readonly string[], mode?: 'all' | 'any') => boolean

/**
 * Build the permission-filtered rail. `homeFallback` is used when the caller lacks the
 * dashboard (§6.2 row 1: `/welcome` "My work").
 */
export function buildRail(
  features: readonly FeatureModule[],
  canAccess: PermissionCheck,
  options: { homeFallback?: string } = {},
): RailGroup[] {
  const sourceItems = [...extractNavItems(features), ...syntheticItems(features)]
  const byId = new Map(sourceItems.map((item) => [item.id, item]))
  const permitted = (item: NavItemSpec) => canAccess(item.requiredPermissions, item.permissionMode ?? 'all')
  const consumed = new Set<string>()
  const items: RailItem[] = []

  for (const slot of RAIL_SLOTS) {
    for (const sourceId of slot.sources) consumed.add(sourceId)
    const source = slot.sources.map((id) => byId.get(id)).find((item) => item && permitted(item))
    if (!source) continue
    items.push({
      id: slot.id,
      label: slot.label,
      icon: slot.icon,
      to: source.to,
      group: slot.group,
      activePrefixes: slot.activePrefixes ?? [source.to],
      badge: source.badge,
    })
  }

  if (!items.some((i) => i.group === 'home') && options.homeFallback) {
    items.unshift({
      id: 'home',
      label: 'Home',
      icon: 'home',
      to: options.homeFallback,
      group: 'home',
      activePrefixes: [options.homeFallback],
    })
  }

  // Feature modules added later (A3 auto-discovery) keep working: map their legacy group.
  for (const item of sourceItems) {
    if (consumed.has(item.id) || !permitted(item)) continue
    items.push({
      id: item.id,
      label: item.label,
      icon: item.icon ?? item.id,
      to: item.to,
      group: LEGACY_GROUP[item.navGroup ?? 'workspace'] ?? 'design',
      activePrefixes: [item.to],
      badge: item.badge,
    })
  }

  return RAIL_GROUP_ORDER.map((group) => ({
    id: group,
    label: RAIL_GROUP_LABELS[group],
    items: items.filter((i) => i.group === group),
  })).filter((g) => g.items.length > 0)
}

function matchLength(path: string, prefix: string): number {
  if (prefix === '/') return path === '/' ? 1 : 0
  if (path === prefix || path.startsWith(`${prefix}/`)) return prefix.length
  return 0
}

/** The single current rail item for a path (longest matching prefix wins). */
export function findActiveRailItem(groups: readonly RailGroup[], path: string): RailItem | null {
  let best: RailItem | null = null
  let bestLength = 0
  for (const group of groups) {
    for (const item of group.items) {
      for (const prefix of item.activePrefixes) {
        const length = matchLength(path, prefix)
        if (length > bestLength) {
          best = item
          bestLength = length
        }
      }
    }
  }
  return best
}
