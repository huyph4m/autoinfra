import { defineKnowledgeKind } from '../registry'
import PublishScenarioWizardModal from './PublishScenarioWizardModal.vue'
import ScenarioKindCard from './ScenarioKindCard.vue'
import ScenarioWorkspace from './ScenarioWorkspace.vue'

export default defineKnowledgeKind({
  kind: 'scenario',
  label: 'Scenario',
  pluralLabel: 'Scenarios',
  badgeLabel: 'SCENARIO',
  icon: 'scenarios',
  order: 10,
  createPermissions: ['knowledge.publish'],
  createMode: 'modal',
  supportsDraft: false,
  supportedRights: ['view', 'use', 'edit'],
  card: ScenarioKindCard,
  reader: ScenarioWorkspace,
  editor: ScenarioWorkspace,
  createModal: PublishScenarioWizardModal,
})
