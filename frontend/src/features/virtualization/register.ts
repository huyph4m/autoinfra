import { registerMessages } from '../../shell/i18n/strings'
import { defineFeature } from '../../shell/registry'

registerMessages('en', {
  'virtualization.title': 'Virtualization',
  'virtualization.subtitlePlatform':
    'Read-only monitoring across virtualization platforms, ESXi hosts, datastores, utilization history, and provisioned VMs.',
  'virtualization.subtitleTenant':
    'Read-only provisioned virtual machines for tenant {tenant}.',
})

const VirtualizationView = () => import('./VirtualizationView.vue')

export default defineFeature({
  id: 'virtualization',
  label: 'Virtualization',
  icon: 'virtualization',
  navGroup: 'overview',
  order: 2,
  to: '/virtualization',
  requiredPermissions: ['virtualization.view'],
  routes: [
    {
      path: '/virtualization',
      name: 'virtualization',
      component: VirtualizationView,
      meta: {
        title: 'Virtualization',
        requiredPermissions: ['virtualization.view'],
      },
    },
  ],
})
