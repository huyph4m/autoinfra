import { defineFeature } from '../../shell/registry'

const DesignerView = () => import('./DesignerView.vue')

export default defineFeature({
  id: 'designer',
  label: 'Designer',
  icon: 'designer',
  navGroup: 'workspace',
  order: 20,
  to: '/designer',
  requiredPermissions: ['topology.view'],
  routes: [
    {
      path: '/designer',
      name: 'designer',
      component: DesignerView,
      meta: {
        title: 'Scenario Designer',
        fullBleed: true,
        requiredPermissions: ['topology.view'],
      },
    },
    {
      path: '/designer/revision/:revisionId',
      name: 'designer-revision',
      component: DesignerView,
      meta: {
        title: 'Scenario Designer',
        fullBleed: true,
        requiredPermissions: ['topology.view'],
      },
    },
    {
      path: '/designer/:scenarioId',
      name: 'designer-scenario',
      component: DesignerView,
      meta: {
        title: 'Scenario Designer',
        fullBleed: true,
        requiredPermissions: ['topology.view'],
      },
    },
    {
      path: '/designer/:pathMatch(.*)*',
      name: 'designer-subroute',
      component: DesignerView,
      meta: {
        title: 'Scenario Designer',
        fullBleed: true,
        requiredPermissions: ['topology.view'],
      },
    },
  ],
})
