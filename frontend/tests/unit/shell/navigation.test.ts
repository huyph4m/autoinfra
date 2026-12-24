import { defineComponent, h } from 'vue'
import { describe, expect, it } from 'vitest'
import {
  buildCrumbs,
  buildDocumentTitle,
  buildRail,
  defineFeature,
  extractJob,
  findActiveRailItem,
} from '../../../src/shell'
import { ADMIN_NAV_ITEMS, ANY_ADMIN_PERMISSIONS } from '../../../src/features/admin/navSpecs'

const Page = defineComponent({ render: () => h('div') })

const features = [
  defineFeature({ id: 'dashboard', label: 'Dashboard', navGroup: 'overview', to: '/dashboard', requiredPermissions: ['dashboard.view'], routes: [{ path: '/dashboard', component: Page }] }),
  defineFeature({
    id: 'scenarios',
    label: 'Scenarios',
    navGroup: 'workspace',
    order: 10,
    to: '/scenarios',
    requiredPermissions: ['topology.view'],
    routes: [
      { path: '/scenarios', component: Page },
      { path: '/scenarios/templates', component: Page, meta: { requiredPermissions: ['catalog.view', 'topology.view'] } },
      { path: '/scenarios/:id', component: Page },
    ],
  }),
  defineFeature({ id: 'instances', label: 'Instances', navGroup: 'workspace', order: 30, to: '/instances', requiredPermissions: ['range.view'], routes: [{ path: '/instances', component: Page }, { path: '/instances/:id', component: Page, meta: { title: 'Instance Detail' } }] }),
  defineFeature({ id: 'virtualization', label: 'Virtualization', navGroup: 'overview', order: 2, to: '/virtualization', requiredPermissions: ['virtualization.view'], routes: [{ path: '/virtualization', component: Page }] }),
  defineFeature({ id: 'settings', label: 'Settings', navGroup: 'admin', order: 5, to: '/settings', requiredPermissions: ['settings.view'], routes: [{ path: '/settings', component: Page }] }),
  defineFeature({
    id: 'admin',
    label: 'Administration',
    navGroup: 'admin',
    requiredPermissions: ANY_ADMIN_PERMISSIONS,
    permissionMode: 'any',
    navItems: ADMIN_NAV_ITEMS,
    routes: [{ path: '/admin', component: Page }],
  }),
]

const holding = (held: string[]) => (perms?: readonly string[], mode: 'all' | 'any' = 'all') => {
  if (!perms || perms.length === 0) return true
  return mode === 'any' ? perms.some((p) => held.includes(p)) : perms.every((p) => held.includes(p))
}

describe('Rail v2 (UX-AUDIT §6.2)', () => {
  it('orders domains Home → Design → Operate → Infrastructure → Governance → Administration', () => {
    const all = buildRail(features, () => true)
    expect(all.map((g) => g.id)).toEqual(['home', 'design', 'operate', 'infrastructure', 'governance', 'admin'])
    expect(all.flatMap((g) => g.items.map((i) => i.id))).toEqual([
      'dashboard',
      'scenarios',
      'catalog',
      'instances',
      'admin-vpn',
      'virtualization',
      'integrations',
      'admin-audit',
      'users-roles',
      'settings',
    ])
    expect(all.find((g) => g.id === 'operate')?.items[0]).toMatchObject({ label: 'Ranges', to: '/instances' })
  })

  it('hides items without permission and consolidates by the first permitted target', () => {
    const auditor = buildRail(features, holding(['audit.view']), { homeFallback: '/welcome' })
    expect(auditor.flatMap((g) => g.items.map((i) => i.id))).toEqual(['home', 'admin-audit'])

    const approver = buildRail(features, holding(['definition.approve', 'role.view']))
    const items = approver.flatMap((g) => g.items)
    expect(items.find((i) => i.id === 'catalog')?.to).toBe('/admin/definitions')
    expect(items.find((i) => i.id === 'users-roles')?.to).toBe('/admin/roles')
  })

  it('marks exactly one item current using the longest matching prefix', () => {
    const rail = buildRail(features, () => true)
    expect(findActiveRailItem(rail, '/scenarios/templates')?.id).toBe('catalog')
    expect(findActiveRailItem(rail, '/scenarios/scn_1')?.id).toBe('scenarios')
    expect(findActiveRailItem(rail, '/settings/virtualization/new')?.id).toBe('virtualization')
    expect(findActiveRailItem(rail, '/admin/health')?.id).toBe('integrations')
    expect(findActiveRailItem(rail, '/nowhere')).toBeNull()
  })
})

describe('breadcrumbs and document title (§6.4)', () => {
  const rail = buildRail(features, () => true)
  const base = { groups: rail, routeTitle: 'Instance Detail', queryTab: null, object: null }

  it('builds Area › List › Object › Tab and titles "Object — List — AutoInfra"', () => {
    const input = {
      ...base,
      path: '/instances/ins_7f3a9c21',
      hasParams: true,
      active: findActiveRailItem(rail, '/instances/ins_7f3a9c21'),
      object: { title: 'lab-ips-01', id: 'ins_7f3a9c21', tab: 'Overview' },
    }
    expect(buildCrumbs(input)).toEqual([
      { label: 'Operate' },
      { label: 'Ranges', to: '/instances' },
      { label: 'lab-ips-01', id: 'ins_7f3a9c21' },
      { label: 'Overview', to: undefined },
    ])
    expect(buildDocumentTitle(input)).toBe('lab-ips-01 — Ranges — AutoInfra')
  })

  it('shows a single current crumb on Home and the list page without a link to itself', () => {
    const home = { ...base, path: '/dashboard', hasParams: false, active: findActiveRailItem(rail, '/dashboard'), routeTitle: 'Operations Dashboard' }
    expect(buildCrumbs(home)).toEqual([{ label: 'Home', to: undefined }])
    expect(buildDocumentTitle(home)).toBe('Home — AutoInfra')
  })
})

describe('jobs tray envelope detection', () => {
  it('recognises JobView envelopes only', () => {
    const job = { id: 'op_1', kind: 'provision', status: 'running', subject_type: 'instance', subject_id: 'ins_1', created_at: 'x', updated_at: 'y' }
    expect(extractJob({ instance: { id: 'ins_1' }, job })?.id).toBe('op_1')
    expect(extractJob(job)?.status).toBe('running')
    expect(extractJob({ id: 'scn_1', status: 'draft' })).toBeNull()
    expect(extractJob({ ...job, status: 'exploded' })).toBeNull()
  })
})
