import { defineKnowledgeKind } from '../registry'
import BlogArticleReader from './BlogArticleReader.vue'
import BlogBlockEditor from './BlogBlockEditor.vue'
import BlogKindCard from './BlogKindCard.vue'

export default defineKnowledgeKind({
  kind: 'blog',
  label: 'Blog',
  pluralLabel: 'Blogs',
  badgeLabel: 'BLOG',
  icon: 'blog',
  order: 20,
  createPermissions: ['knowledge.publish'],
  createMode: 'draft',
  supportsDraft: true,
  supportedRights: ['view', 'edit'],
  card: BlogKindCard,
  reader: BlogArticleReader,
  editor: BlogBlockEditor,
})
