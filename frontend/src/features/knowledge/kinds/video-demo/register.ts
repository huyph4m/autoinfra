import { defineKnowledgeKind } from '../registry'
import VideoDemoEditor from './VideoDemoEditor.vue'
import VideoDemoKindCard from './VideoDemoKindCard.vue'
import VideoDemoReader from './VideoDemoReader.vue'

export default defineKnowledgeKind({
  kind: 'video_demo',
  label: 'Video demo',
  pluralLabel: 'Video demos',
  badgeLabel: 'VIDEO DEMO',
  icon: 'video',
  order: 40,
  createPermissions: ['knowledge.publish'],
  createMode: 'draft',
  supportsDraft: true,
  supportedRights: ['view', 'edit'],
  card: VideoDemoKindCard,
  reader: VideoDemoReader,
  editor: VideoDemoEditor,
})
