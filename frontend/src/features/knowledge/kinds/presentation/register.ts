import { defineKnowledgeKind } from '../registry'
import PresentationEditor from './PresentationEditor.vue'
import PresentationKindCard from './PresentationKindCard.vue'
import PresentationReader from './PresentationReader.vue'

export default defineKnowledgeKind({
  kind: 'presentation',
  label: 'Presentation',
  pluralLabel: 'Presentations',
  badgeLabel: 'PRESENTATION',
  icon: 'presentation',
  order: 30,
  createPermissions: ['knowledge.publish'],
  createMode: 'draft',
  supportsDraft: true,
  supportedRights: ['view', 'edit'],
  card: PresentationKindCard,
  reader: PresentationReader,
  editor: PresentationEditor,
})
