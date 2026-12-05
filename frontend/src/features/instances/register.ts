import { defineFeature } from '../../shell/registry'

const InstancesListView = () => import('./views/InstancesListView.vue')
const InstanceDetailView = () => import('./views/InstanceDetailView.vue')

export default defineFeature({
  id: 'instances',
  label: 'Instances',
  icon: 'instances',
  navGroup: 'workspace',
  order: 30,
  to: '/instances',
  requiredPermissions: ['range.view'],
  routes: [
    {
      path: '/instances',
      name: 'instances-list',
      component: InstancesListView,
      meta: {
        title: 'Scenario Instances',
        requiredPermissions: ['range.view'],
      },
    },
    {
      path: '/instances/:id',
      name: 'instance-detail',
      component: InstanceDetailView,
      meta: {
        title: 'Instance Detail',
        requiredPermissions: ['range.view'],
      },
    },
  ],
})
