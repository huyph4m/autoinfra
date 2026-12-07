import { defineFeature } from '../../shell/registry'

const KnowledgeLibraryView = () => import('./views/KnowledgeLibraryView.vue')
const KnowledgeEntryView = () => import('./views/KnowledgeEntryView.vue')

export default defineFeature({
  id: 'knowledge',
  label: 'Knowledge Center',
  icon: 'knowledge',
  navGroup: 'knowledge',
  order: 10,
  to: '/knowledge',
  requiredPermissions: ['knowledge.view'],
  routes: [
    {
      path: '/knowledge',
      name: 'knowledge-library',
      component: KnowledgeLibraryView,
      meta: {
        title: 'Knowledge Center',
        requiredPermissions: ['knowledge.view'],
      },
    },
    {
      path: '/knowledge/:id',
      name: 'knowledge-entry',
      component: KnowledgeEntryView,
      meta: {
        title: 'Knowledge Entry',
        requiredPermissions: ['knowledge.view'],
      },
    },
    {
      path: '/knowledge/:id/edit',
      name: 'knowledge-entry-edit',
      component: KnowledgeEntryView,
      meta: {
        title: 'Edit Knowledge Entry',
        requiredPermissions: ['knowledge.view'],
      },
    },
  ],
})
