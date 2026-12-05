import type { RouteMeta, RouteRecordRaw } from 'vue-router'

export type NavGroup = 'overview' | 'workspace' | 'knowledge' | 'operations' | 'admin'

export const NAV_GROUP_ORDER: Readonly<Record<NavGroup, number>> = {
  overview: 10,
  workspace: 20,
  knowledge: 30,
  operations: 40,
  admin: 50,
}

export const NAV_GROUP_LABEL_KEYS: Readonly<Record<NavGroup, string>> = {
  overview: 'nav.group.overview',
  workspace: 'nav.group.workspace',
  knowledge: 'nav.group.knowledge',
  operations: 'nav.group.operations',
  admin: 'nav.group.admin',
}

export interface RoutePermissionMeta {
  public?: boolean
  requiredPermissions?: readonly string[]
  permissionMode?: 'all' | 'any'
  title?: string
  fullBleed?: boolean
  featureId?: string
  [key: string]: unknown
}

declare module 'vue-router' {
  // eslint-disable-next-line @typescript-eslint/no-empty-object-type
  interface RouteMeta extends RoutePermissionMeta {}
}

export interface NavItemSpec {
  id: string
  label: string
  to: string
  icon?: string
  navGroup?: NavGroup
  order?: number
  requiredPermissions?: readonly string[]
  permissionMode?: 'all' | 'any'
  badge?: string
  children?: readonly NavItemSpec[]
}

export interface FeatureModule {
  /** Stable unique identifier (e.g. `'dashboard'`, `'scenarios'`, `'designer'`, `'instances'`, `'knowledge'`, `'operations'`, `'admin'`). */
  id: string
  /** Primary left-rail menu label. */
  label: string
  /** Icon name rendered by `ShellIcon`. */
  icon?: string
  /** Logical navigation group in the left rail (defaults to `'workspace'`). */
  navGroup?: NavGroup
  /** Numeric sort order within the navigation group (lower renders first). */
  order?: number
  /** Primary target path for the left-rail link (defaults to first route path). */
  to?: string
  /** Permissions gating the default menu item and any route without explicit `meta.requiredPermissions`. */
  requiredPermissions?: readonly string[]
  permissionMode?: 'all' | 'any'
  /** Set `false` to register routes without adding a navigation rail item. */
  nav?: boolean
  /** Optional explicit list of navigation items (e.g. multi-entry or sub-navigation suites). */
  navItems?: readonly NavItemSpec[]
  /** Vue Router route definitions owned by this feature. */
  routes: RouteRecordRaw[]
}

export class FeatureRegistrationError extends Error {
  override readonly name = 'FeatureRegistrationError'
}

/** Type-checking & route-metadata helper for `frontend/src/features/<area>/register.ts` modules. */
export function defineFeature(feature: FeatureModule): FeatureModule {
  return {
    ...feature,
    routes: feature.routes.map((r) => enrichRoutePermissions(r, feature)),
  }
}

function enrichRoutePermissions(
  route: RouteRecordRaw,
  feature: FeatureModule,
): RouteRecordRaw {
  const existingMeta: RouteMeta = route.meta ?? {}
  const mergedMeta: RouteMeta = {
    ...existingMeta,
    featureId: existingMeta.featureId ?? feature.id,
  }
  if (
    mergedMeta.requiredPermissions === undefined &&
    !mergedMeta.public &&
    feature.requiredPermissions &&
    feature.requiredPermissions.length > 0
  ) {
    mergedMeta.requiredPermissions = [...feature.requiredPermissions]
    mergedMeta.permissionMode = mergedMeta.permissionMode ?? feature.permissionMode ?? 'all'
  }
  const copy: RouteRecordRaw = {
    ...route,
    meta: mergedMeta,
  }
  if (route.children && route.children.length > 0) {
    copy.children = route.children.map((child) => enrichRoutePermissions(child, feature))
  }
  return copy
}

function extractFeatureExport(sourcePath: string, rawModule: unknown): FeatureModule {
  if (!rawModule || typeof rawModule !== 'object') {
    throw new FeatureRegistrationError(
      `Feature module "${sourcePath}" must export a FeatureModule (default or named 'feature').`,
    )
  }
  const mod = rawModule as { default?: unknown; feature?: unknown }
  const candidate = (mod.default ?? mod.feature) as FeatureModule | undefined
  if (!candidate || typeof candidate !== 'object') {
    throw new FeatureRegistrationError(
      `Feature module "${sourcePath}" has no default or 'feature' export.`,
    )
  }
  if (!candidate.id || typeof candidate.id !== 'string' || !/^[a-z0-9][a-z0-9_-]{0,62}$/.test(candidate.id)) {
    throw new FeatureRegistrationError(
      `Feature module "${sourcePath}" has an invalid feature id "${String(candidate.id)}".`,
    )
  }
  if (!candidate.label || typeof candidate.label !== 'string') {
    throw new FeatureRegistrationError(
      `Feature module "${sourcePath}" (${candidate.id}) must declare a non-empty label.`,
    )
  }
  if (!Array.isArray(candidate.routes) || candidate.routes.length === 0) {
    throw new FeatureRegistrationError(
      `Feature module "${sourcePath}" (${candidate.id}) must declare at least one route.`,
    )
  }
  return {
    ...candidate,
    routes: candidate.routes.map((r) => enrichRoutePermissions(r, candidate)),
  }
}

/**
 * Normalize and validate a map of feature modules (from `import.meta.glob` or a test fixture).
 * Deterministic ordering by `(navGroup, order, id)`. Fails closed on malformed or duplicate IDs.
 */
export function loadFeaturesFromModules(
  globMap: Record<string, unknown>,
): FeatureModule[] {
  const seenIds = new Set<string>()
  const features: FeatureModule[] = []

  for (const path of Object.keys(globMap).sort()) {
    const feature = extractFeatureExport(path, globMap[path])
    if (seenIds.has(feature.id)) {
      throw new FeatureRegistrationError(
        `Duplicate feature id "${feature.id}" in "${path}".`,
      )
    }
    seenIds.add(feature.id)
    features.push(feature)
  }

  return features.sort((a, b) => {
    const groupA = NAV_GROUP_ORDER[a.navGroup ?? 'workspace'] ?? 99
    const groupB = NAV_GROUP_ORDER[b.navGroup ?? 'workspace'] ?? 99
    if (groupA !== groupB) return groupA - groupB
    const orderA = a.order ?? 100
    const orderB = b.order ?? 100
    if (orderA !== orderB) return orderA - orderB
    return a.id.localeCompare(b.id)
  })
}

/**
 * Auto-discover all feature modules placed at `frontend/src/features/<area>/register.ts`
 * without editing any shared file (Amendment A3, T49 Criterion 3).
 */
export function discoverFeatures(): FeatureModule[] {
  const modules = import.meta.glob('../features/*/register.ts', { eager: true })
  return loadFeaturesFromModules(modules)
}

export interface ResolvedNavGroup {
  group: NavGroup
  labelKey: string
  items: NavItemSpec[]
}

export function extractNavItems(features: readonly FeatureModule[]): NavItemSpec[] {
  const items: NavItemSpec[] = []
  for (const f of features) {
    if (f.nav === false) continue
    if (f.navItems && f.navItems.length > 0) {
      for (const item of f.navItems) {
        items.push({
          ...item,
          navGroup: item.navGroup ?? f.navGroup ?? 'workspace',
          order: item.order ?? f.order ?? 100,
        })
      }
    } else {
      const targetPath = f.to ?? f.routes[0]?.path ?? `/${f.id}`
      items.push({
        id: f.id,
        label: f.label,
        to: targetPath,
        icon: f.icon ?? f.id,
        navGroup: f.navGroup ?? 'workspace',
        order: f.order ?? 100,
        requiredPermissions: f.requiredPermissions,
        permissionMode: f.permissionMode ?? 'all',
      })
    }
  }
  return items.sort((a, b) => {
    const gA = NAV_GROUP_ORDER[a.navGroup ?? 'workspace'] ?? 99
    const gB = NAV_GROUP_ORDER[b.navGroup ?? 'workspace'] ?? 99
    if (gA !== gB) return gA - gB
    const oA = a.order ?? 100
    const oB = b.order ?? 100
    if (oA !== oB) return oA - oB
    return a.label.localeCompare(b.label)
  })
}

function filterNavItem(
  item: NavItemSpec,
  canAccess: (perms?: readonly string[], mode?: 'all' | 'any') => boolean,
): NavItemSpec | null {
  if (!canAccess(item.requiredPermissions, item.permissionMode ?? 'all')) {
    return null
  }
  if (!item.children || item.children.length === 0) {
    return item
  }
  const visibleChildren = item.children
    .map((child) => filterNavItem(child, canAccess))
    .filter((c): c is NavItemSpec => c !== null)
  if (visibleChildren.length === 0 && item.requiredPermissions && item.permissionMode === 'any') {
    return null
  }
  return {
    ...item,
    children: visibleChildren,
  }
}

/** Compute visible grouped navigation items filtered strictly by the caller's permissions. */
export function visibleNavGroups(
  features: readonly FeatureModule[],
  canAccess: (perms?: readonly string[], mode?: 'all' | 'any') => boolean,
): ResolvedNavGroup[] {
  const allItems = extractNavItems(features)
  const grouped = new Map<NavGroup, NavItemSpec[]>()

  for (const item of allItems) {
    const filtered = filterNavItem(item, canAccess)
    if (!filtered) continue
    const group = filtered.navGroup ?? 'workspace'
    const bucket = grouped.get(group) ?? []
    bucket.push(filtered)
    grouped.set(group, bucket)
  }

  const orderedGroups: NavGroup[] = ['overview', 'workspace', 'knowledge', 'operations', 'admin']
  return orderedGroups
    .filter((g) => (grouped.get(g)?.length ?? 0) > 0)
    .map((g) => ({
      group: g,
      labelKey: NAV_GROUP_LABEL_KEYS[g],
      items: grouped.get(g) ?? [],
    }))
}
