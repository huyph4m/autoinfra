import { defineFeature } from '../../shell/registry'
import { resolveVirtualizationRoutes } from './virtualizationSlot'

const SettingsHomeView = () => import('./views/SettingsHomeView.vue')
const SettingsPageView = () => import('./views/SettingsPageView.vue')
const SetupChecklistView = () => import('./views/SetupChecklistView.vue')
const EnvironmentStatusView = () => import('./views/EnvironmentStatusView.vue')
const AllowedFileTypesView = () => import('./views/AllowedFileTypesView.vue')

export default defineFeature({
  id: 'settings',
  label: 'Settings',
  icon: 'settings',
  navGroup: 'admin',
  order: 5,
  to: '/settings',
  requiredPermissions: ['settings.view'],
  permissionMode: 'all',
  routes: [
    {
      path: '/settings',
      name: 'settings-home',
      component: SettingsHomeView,
      meta: {
        title: 'Settings & Administration',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/settings/setup-checklist',
      name: 'settings-setup-checklist',
      component: SetupChecklistView,
      meta: {
        title: 'Setup checklist',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/settings/environment-status',
      name: 'settings-environment-status',
      component: EnvironmentStatusView,
      meta: {
        title: 'Environment & restart status',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/settings/allowed-file-types',
      name: 'settings-allowed-file-types',
      component: AllowedFileTypesView,
      meta: {
        title: 'Allowed file types',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    ...resolveVirtualizationRoutes(),
    {
      path: '/settings/pages/:pageId',
      name: 'settings-page-alias',
      redirect: (to) => ({
        name: 'settings-page',
        params: { pageId: String(to.params.pageId ?? '') },
      }),
      meta: {
        title: 'Settings',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/settings/:pageId',
      name: 'settings-page',
      component: SettingsPageView,
      meta: {
        title: 'Settings',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/settings/:unmatched(.*)+',
      name: 'settings-unmatched',
      component: SettingsPageView,
      meta: {
        title: 'Settings',
        requiredPermissions: ['settings.view'],
        permissionMode: 'all',
      },
    },
  ],
})
