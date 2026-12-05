import { defineComponent, h } from 'vue'
import { describe, expect, it } from 'vitest'
import {
  FeatureRegistrationError,
  defineFeature,
  discoverFeatures,
  extractNavItems,
  loadFeaturesFromModules,
  visibleNavGroups,
} from '../../../src/shell'

const DummyPage = defineComponent({
  name: 'DummyPage',
  render: () => h('div', 'dummy'),
})

describe('feature auto-discovery and RBAC navigation (Criterion 2 & 3)', () => {
  it('auto-discovers shipped features under src/features/*/register.ts without shared edits', () => {
    const discovered = discoverFeatures()
    const ids = discovered.map((f) => f.id)
    expect(ids).toContain('designer')
    const designer = discovered.find((f) => f.id === 'designer')!
    expect(designer.to).toBe('/designer')
    expect(designer.requiredPermissions).toEqual(['topology.view'])
    expect(designer.routes.map((r) => r.path)).toContain('/designer')
  })

  it('registers newly added feature modules dynamically into ordered nav groups and routes', () => {
    const globFixture: Record<string, unknown> = {
      '../features/admin/register.ts': {
        default: defineFeature({
          id: 'admin',
          label: 'Administration',
          navGroup: 'admin',
          order: 10,
          requiredPermissions: ['user.manage', 'role.view', 'connection.manage'],
          permissionMode: 'any',
          routes: [{ path: '/admin', component: DummyPage }],
        }),
      },
      '../features/dashboard/register.ts': {
        default: defineFeature({
          id: 'dashboard',
          label: 'Dashboard',
          navGroup: 'overview',
          order: 1,
          routes: [{ path: '/dashboard', component: DummyPage }],
        }),
      },
      '../features/scenarios/register.ts': {
        feature: defineFeature({
          id: 'scenarios',
          label: 'Scenarios',
          navGroup: 'workspace',
          order: 10,
          requiredPermissions: ['topology.view'],
          routes: [{ path: '/scenarios', component: DummyPage }],
        }),
      },
      '../features/operations/register.ts': {
        default: defineFeature({
          id: 'operations',
          label: 'Evaluation & POC',
          navGroup: 'operations',
          order: 10,
          requiredPermissions: ['run.view', 'testcase.view', 'poc.charter.view'],
          permissionMode: 'any',
          routes: [{ path: '/operations', component: DummyPage }],
        }),
      },
    }

    const loaded = loadFeaturesFromModules(globFixture)
    expect(loaded.map((f) => f.id)).toEqual(['dashboard', 'scenarios', 'operations', 'admin'])

    // Route meta inherits feature requiredPermissions automatically when not overridden
    expect(loaded[1].routes[0].meta?.requiredPermissions).toEqual(['topology.view'])
    expect(loaded[1].routes[0].meta?.featureId).toBe('scenarios')

    // Filter nav items for a scenario author holding only `topology.view`
    const authorHeld = new Set(['topology.view'])
    const authorGroups = visibleNavGroups(loaded, (perms, mode = 'all') => {
      if (!perms || perms.length === 0) return true
      return mode === 'any' ? perms.some((p) => authorHeld.has(p)) : perms.every((p) => authorHeld.has(p))
    })
    expect(authorGroups.map((g) => g.group)).toEqual(['overview', 'workspace'])
    expect(authorGroups.flatMap((g) => g.items.map((i) => i.id))).toEqual([
      'dashboard',
      'scenarios',
    ])

    // Filter nav items for an administrator holding `user.manage`
    const adminHeld = new Set(['topology.view', 'user.manage', 'run.view'])
    const adminGroups = visibleNavGroups(loaded, (perms, mode = 'all') => {
      if (!perms || perms.length === 0) return true
      return mode === 'any' ? perms.some((p) => adminHeld.has(p)) : perms.every((p) => adminHeld.has(p))
    })
    expect(adminGroups.flatMap((g) => g.items.map((i) => i.id))).toEqual([
      'dashboard',
      'scenarios',
      'operations',
      'admin',
    ])

    expect(extractNavItems(loaded)).toHaveLength(4)
  })

  it('fails closed on duplicate feature IDs or malformed exports', () => {
    expect(() =>
      loadFeaturesFromModules({
        '../features/a/register.ts': {
          default: { id: 'dup', label: 'A', routes: [{ path: '/a', component: DummyPage }] },
        },
        '../features/b/register.ts': {
          default: { id: 'dup', label: 'B', routes: [{ path: '/b', component: DummyPage }] },
        },
      }),
    ).toThrow(FeatureRegistrationError)

    expect(() =>
      loadFeaturesFromModules({
        '../features/bad/register.ts': { default: { id: 'Bad Id!', label: 'X', routes: [] } },
      }),
    ).toThrow(FeatureRegistrationError)

    expect(() =>
      loadFeaturesFromModules({
        '../features/empty/register.ts': { default: {} },
      }),
    ).toThrow(FeatureRegistrationError)
  })
})
