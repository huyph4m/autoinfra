import { authStore } from '../../shell/auth/store'
import { defineFeature } from '../../shell/registry'
import { ADMIN_NAV_ITEMS, ANY_ADMIN_PERMISSIONS } from './navSpecs'

const UsersView = () => import('./views/UsersView.vue')
const RolesView = () => import('./views/RolesView.vue')
const ConnectionsView = () => import('./views/ConnectionsView.vue')
const IntegrationHealthView = () => import('./views/IntegrationHealthView.vue')
const DefinitionsView = () => import('./views/DefinitionsView.vue')
const VpnSessionsView = () => import('./views/VpnSessionsView.vue')
const AuditLogView = () => import('./views/AuditLogView.vue')
const AcceptInvitationView = () => import('./views/AcceptInvitationView.vue')

export default defineFeature({
  id: 'admin',
  label: 'Administration',
  icon: 'admin',
  navGroup: 'admin',
  order: 10,
  to: '/admin/users',
  requiredPermissions: ANY_ADMIN_PERMISSIONS,
  permissionMode: 'any',
  navItems: ADMIN_NAV_ITEMS,
  routes: [
    {
      path: '/admin',
      name: 'admin-root',
      redirect: () => {
        const firstAllowed = ADMIN_NAV_ITEMS.find((item) =>
          authStore.hasPermissions(item.requiredPermissions, item.permissionMode ?? 'all'),
        )
        return firstAllowed ? firstAllowed.to : '/forbidden'
      },
      meta: {
        title: 'Administration',
        requiredPermissions: ANY_ADMIN_PERMISSIONS,
        permissionMode: 'any',
      },
    },
    {
      path: '/admin/users',
      name: 'admin-users',
      component: UsersView,
      meta: {
        title: 'Users & Sessions',
        requiredPermissions: ['user.manage'],
        permissionMode: 'all',
      },
    },
    {
      path: '/admin/roles',
      name: 'admin-roles',
      component: RolesView,
      meta: {
        title: 'Roles & Permission Catalog',
        requiredPermissions: ['role.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/admin/connections',
      name: 'admin-connections',
      component: ConnectionsView,
      meta: {
        title: 'External Connections',
        requiredPermissions: ['connection.manage'],
        permissionMode: 'all',
      },
    },
    {
      path: '/admin/health',
      name: 'admin-health',
      component: IntegrationHealthView,
      meta: {
        title: 'Integration Health Board',
        requiredPermissions: ['integration.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/admin/definitions',
      name: 'admin-definitions',
      component: DefinitionsView,
      meta: {
        title: 'Node Definitions & Platform Templates',
        requiredPermissions: ['definition.manage', 'definition.approve'],
        permissionMode: 'any',
      },
    },
    {
      path: '/admin/vpn',
      name: 'admin-vpn',
      component: VpnSessionsView,
      meta: {
        title: 'Live VPN Sessions',
        requiredPermissions: ['vpn.session.view', 'vpn.session.revoke'],
        permissionMode: 'any',
      },
    },
    {
      path: '/admin/audit',
      name: 'admin-audit',
      component: AuditLogView,
      meta: {
        title: 'Audit Log Viewer',
        requiredPermissions: ['audit.view'],
        permissionMode: 'all',
      },
    },
    {
      path: '/accept-invitation',
      name: 'admin-accept-invitation',
      component: AcceptInvitationView,
      meta: {
        public: true,
        title: 'Activate Account',
      },
    },
  ],
})
