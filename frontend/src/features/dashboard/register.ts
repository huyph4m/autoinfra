import { registerMessages } from '../../shell/i18n/strings'
import { defineFeature } from '../../shell/registry'

registerMessages('en', {
  'dashboard.title': 'Operations Dashboard',
  'dashboard.subtitlePlatform': 'Real-time operational command center across all tenants.',
  'dashboard.subtitleTenant': 'Real-time operational command center for tenant {tenant}.',
  'dashboard.tenantFilterLabel': 'Tenant scope',
  'dashboard.allTenants': 'All tenants (platform)',
})

const DashboardView = () => import('./DashboardView.vue')

export default defineFeature({
  id: 'dashboard',
  label: 'Dashboard',
  icon: 'dashboard',
  navGroup: 'overview',
  order: 1,
  to: '/dashboard',
  requiredPermissions: ['dashboard.view'],
  routes: [
    {
      path: '/dashboard',
      name: 'dashboard',
      component: DashboardView,
      meta: {
        title: 'Operations Dashboard',
        requiredPermissions: ['dashboard.view'],
      },
    },
  ],
})
