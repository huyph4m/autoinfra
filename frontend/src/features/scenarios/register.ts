import { defineFeature } from '../../shell/registry'

const ScenariosListView = () => import('./views/ScenariosListView.vue')
const TemplatesGalleryView = () => import('./views/TemplatesGalleryView.vue')
const ScenarioDetailView = () => import('./views/ScenarioDetailView.vue')

export default defineFeature({
  id: 'scenarios',
  label: 'Scenarios',
  icon: 'scenarios',
  navGroup: 'workspace',
  order: 10,
  to: '/scenarios',
  requiredPermissions: ['topology.view'],
  routes: [
    {
      path: '/scenarios',
      name: 'scenarios-list',
      component: ScenariosListView,
      meta: {
        title: 'Scenarios',
        requiredPermissions: ['topology.view'],
      },
    },
    {
      path: '/scenarios/templates',
      name: 'scenarios-templates',
      component: TemplatesGalleryView,
      meta: {
        title: 'Templates Gallery',
        requiredPermissions: ['catalog.view', 'topology.view'],
      },
    },
    {
      path: '/scenarios/:id',
      name: 'scenario-detail',
      component: ScenarioDetailView,
      meta: {
        title: 'Scenario Detail',
        requiredPermissions: ['topology.view'],
      },
    },
  ],
})
