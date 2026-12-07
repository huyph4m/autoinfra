import type { RouteRecordRaw } from 'vue-router'

export interface VirtualizationRoutesModule {
  default?: RouteRecordRaw[]
  virtualizationRoutes?: RouteRecordRaw[]
}

const VirtualizationPlaceholderView = () => import('./views/VirtualizationPlaceholderView.vue')

export const DEFAULT_VIRTUALIZATION_PLACEHOLDER_ROUTES: RouteRecordRaw[] = [
  {
    path: '/settings/virtualization',
    name: 'settings-virtualization',
    component: VirtualizationPlaceholderView,
    meta: {
      title: 'Virtualization platforms',
      requiredPermissions: ['settings.view', 'virtualization.manage'],
      permissionMode: 'all',
    },
  },
  {
    path: '/settings/virtualization/new',
    name: 'settings-virtualization-new',
    component: VirtualizationPlaceholderView,
    meta: {
      title: 'Add a virtualization platform',
      requiredPermissions: ['settings.view', 'virtualization.manage'],
      permissionMode: 'all',
    },
  },
]

/**
 * Zero-collision virtualization route slot for T78:
 * T78 drops in `frontend/src/features/settings/virtualization/register.ts` exporting
 * `RouteRecordRaw[]` (as default or named `virtualizationRoutes`) for `/settings/virtualization`
 * and `/settings/virtualization/new` without needing to edit T73's `register.ts`.
 */
export function resolveVirtualizationRoutes(
  modulesMap?: Record<string, unknown>,
): RouteRecordRaw[] {
  const discovered =
    modulesMap ?? import.meta.glob('./virtualization/register.ts', { eager: true })
  for (const path of Object.keys(discovered).sort()) {
    const mod = discovered[path] as VirtualizationRoutesModule | undefined
    const candidate = mod?.default ?? mod?.virtualizationRoutes
    if (Array.isArray(candidate) && candidate.length > 0) {
      return candidate
    }
  }
  return DEFAULT_VIRTUALIZATION_PLACEHOLDER_ROUTES
}
