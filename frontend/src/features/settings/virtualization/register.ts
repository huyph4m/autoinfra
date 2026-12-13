import type { RouteRecordRaw } from 'vue-router'

const VirtualizationPlatformsView = () => import('./views/VirtualizationPlatformsView.vue')
const AddVirtualizationPlatformWizardView = () =>
  import('./views/AddVirtualizationPlatformWizardView.vue')

/**
 * T78 auto-discovered Settings virtualization routes (`virtualizationSlot.ts`).
 * Gated by `settings.view` + `virtualization.manage` (`permissionMode: 'all'`).
 */
export const virtualizationRoutes: RouteRecordRaw[] = [
  {
    path: '/settings/virtualization',
    name: 'settings-virtualization',
    component: VirtualizationPlatformsView,
    meta: {
      title: 'Virtualization platforms',
      requiredPermissions: ['settings.view', 'virtualization.manage'],
      permissionMode: 'all',
    },
  },
  {
    path: '/settings/virtualization/new',
    name: 'settings-virtualization-new',
    component: AddVirtualizationPlatformWizardView,
    meta: {
      title: 'Add a virtualization platform',
      requiredPermissions: ['settings.view', 'virtualization.manage'],
      permissionMode: 'all',
    },
  },
]

export default virtualizationRoutes
