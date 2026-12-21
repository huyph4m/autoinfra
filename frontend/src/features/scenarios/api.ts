import { type ApiClient, apiClient, createIdempotencyKey } from '../../shell'
import type {
  AiCapability,
  AiCustomizationPlanView,
  AiProviderMode,
  ConnectionListResponse,
  CreateCustomNodePayload,
  CustomNodeDetailView,
  CustomNodeListResponse,
  CustomizationExecutionReportView,
  DiagnosticsView,
  DiffView,
  ExportView,
  GuestOsFamily,
  JobStatusView,
  LaunchInstancePayload,
  LaunchInstanceResponse,
  OsCustomizationMode,
  RelatedInstanceListResponse,
  RevisionListResponse,
  ScenarioListQuery,
  ScenarioListResponse,
  ScenarioView,
  ScriptInterpreter,
  ScriptValidationResultView,
  SharingSpec,
  TemplateGalleryEntry,
  TemplateListResponse,
  TemplatePreviewView,
  TemplateScenarioView,
} from './types'

export interface CreateBlankScenarioInput {
  title: string
  summary?: string
  tags?: string[]
  project?: string | null
  sharing?: SharingSpec
}

export interface ImportScenarioInput {
  package: string
  title?: string | null
  project?: string | null
  sharing?: SharingSpec
}

export interface UpdateScenarioMetadataInput {
  title?: string
  summary?: string
  tags?: string[]
  expected_version?: number
}

export interface InstantiateTemplateInput {
  variables: Record<string, unknown>
  title?: string | null
  summary?: string
  tags?: string[]
  project?: string | null
  sharing?: SharingSpec
}

export function createScenariosApi(client: ApiClient = apiClient) {
  return {
    listScenarios(params: ScenarioListQuery = {}): Promise<ScenarioListResponse> {
      return client.list('/scenarios', params)
    },

    getScenario(scenarioId: string): Promise<ScenarioView> {
      return client.get(`/scenarios/${encodeURIComponent(scenarioId)}`)
    },

    createBlankScenario(
      body: CreateBlankScenarioInput,
      idempotencyKey = createIdempotencyKey('scn-create'),
    ): Promise<ScenarioView> {
      return client.post('/scenarios', body, { idempotencyKey })
    },

    importScenarioPackage(
      body: ImportScenarioInput,
      idempotencyKey = createIdempotencyKey('scn-import'),
    ): Promise<ScenarioView> {
      return client.post('/scenarios/import', body, { idempotencyKey })
    },

    exportScenarioPackage(scenarioId: string, revisionId?: string): Promise<ExportView> {
      return client.get(`/scenarios/${encodeURIComponent(scenarioId)}/export`, {
        revision_id: revisionId,
      })
    },

    updateScenarioMetadata(
      scenarioId: string,
      body: UpdateScenarioMetadataInput,
    ): Promise<ScenarioView> {
      return client.patch(`/scenarios/${encodeURIComponent(scenarioId)}`, body)
    },

    updateScenarioSharing(scenarioId: string, body: SharingSpec): Promise<ScenarioView> {
      return client.put(`/scenarios/${encodeURIComponent(scenarioId)}/sharing`, body)
    },

    validateScenario(scenarioId: string): Promise<DiagnosticsView> {
      return client.get(`/scenarios/${encodeURIComponent(scenarioId)}/diagnostics`)
    },

    listRevisions(
      scenarioId: string,
      params: { limit?: number; offset?: number; sort?: string } = { limit: 100 },
    ): Promise<RevisionListResponse> {
      return client.list(`/scenarios/${encodeURIComponent(scenarioId)}/revisions`, params)
    },

    diffRevisions(
      scenarioId: string,
      oldRevisionId?: string | null,
      newRevisionId?: string | null,
    ): Promise<DiffView> {
      return client.get(`/scenarios/${encodeURIComponent(scenarioId)}/diff`, {
        old: oldRevisionId || undefined,
        new: newRevisionId || undefined,
      })
    },

    submitScenario(scenarioId: string, comment = ''): Promise<ScenarioView> {
      return client.post(`/scenarios/${encodeURIComponent(scenarioId)}/submit`, { comment })
    },

    withdrawScenario(scenarioId: string): Promise<ScenarioView> {
      return client.post(`/scenarios/${encodeURIComponent(scenarioId)}/withdraw`)
    },

    approveScenario(
      scenarioId: string,
      comment = '',
      idempotencyKey = createIdempotencyKey('scn-approve'),
    ): Promise<ScenarioView> {
      return client.post(
        `/scenarios/${encodeURIComponent(scenarioId)}/approve`,
        { comment },
        { idempotencyKey },
      )
    },

    rejectScenario(
      scenarioId: string,
      comment = '',
      idempotencyKey = createIdempotencyKey('scn-reject'),
    ): Promise<ScenarioView> {
      return client.post(
        `/scenarios/${encodeURIComponent(scenarioId)}/reject`,
        { comment },
        { idempotencyKey },
      )
    },

    duplicateScenario(
      scenarioId: string,
      title?: string,
      idempotencyKey = createIdempotencyKey('scn-dup'),
    ): Promise<ScenarioView> {
      return client.post(
        `/scenarios/${encodeURIComponent(scenarioId)}/duplicate`,
        { title: title || null },
        { idempotencyKey },
      )
    },

    archiveScenario(scenarioId: string): Promise<ScenarioView> {
      return client.post(`/scenarios/${encodeURIComponent(scenarioId)}/archive`)
    },

    restoreScenario(scenarioId: string): Promise<ScenarioView> {
      return client.post(`/scenarios/${encodeURIComponent(scenarioId)}/restore`)
    },

    deleteScenario(scenarioId: string): Promise<void> {
      return client.delete(`/scenarios/${encodeURIComponent(scenarioId)}`)
    },

    listTemplates(
      params: { q?: string; category?: string; sort?: string; limit?: number; offset?: number } = {
        limit: 100,
      },
    ): Promise<TemplateListResponse> {
      return client.list('/templates', params)
    },

    getTemplate(templateId: string): Promise<TemplateGalleryEntry> {
      return client.get(`/templates/${encodeURIComponent(templateId)}`)
    },

    previewTemplate(
      templateId: string,
      variables: Record<string, unknown>,
      name?: string,
    ): Promise<TemplatePreviewView> {
      return client.post(`/templates/${encodeURIComponent(templateId)}/preview`, {
        variables,
        name: name || null,
      })
    },

    instantiateTemplate(
      templateId: string,
      body: InstantiateTemplateInput,
      idempotencyKey = createIdempotencyKey('tpl-inst'),
    ): Promise<TemplateScenarioView> {
      return client.post(`/templates/${encodeURIComponent(templateId)}/scenarios`, body, {
        idempotencyKey,
      })
    },

    listConnections(): Promise<ConnectionListResponse> {
      return client.list('/connections', { limit: 100 })
    },

    listRelatedInstances(scenarioId: string): Promise<RelatedInstanceListResponse> {
      return client.list('/instances', {
        scenario_id: scenarioId,
        state: 'all',
        limit: 50,
      })
    },

    launchInstance(
      body: LaunchInstancePayload,
      idempotencyKey = createIdempotencyKey('ins-launch'),
    ): Promise<LaunchInstanceResponse> {
      return client.post('/instances', body, { idempotencyKey })
    },

    getJob(jobId: string): Promise<JobStatusView> {
      return client.get(`/jobs/${encodeURIComponent(jobId)}`)
    },

    async waitForJob(jobId: string, timeoutMs = 15_000, intervalMs = 150): Promise<JobStatusView> {
      const deadline = Date.now() + timeoutMs
      while (true) {
        const job = await client.get<JobStatusView>(`/jobs/${encodeURIComponent(jobId)}`)
        if (job.status === 'succeeded' || job.status === 'failed') {
          return job
        }
        if (Date.now() >= deadline) {
          return job
        }
        await new Promise((r) => setTimeout(r, intervalMs))
      }
    },

    listCustomNodes(
      params: {
        q?: string
        category?: string
        status?: string
        mode?: OsCustomizationMode | ''
        sort?: string
        limit?: number
        offset?: number
      } = { limit: 100 },
    ): Promise<CustomNodeListResponse> {
      return client.list('/custom-nodes', {
        ...params,
        mode: params.mode || undefined,
      })
    },

    getCustomNode(recordId: string): Promise<CustomNodeDetailView> {
      return client.get(`/custom-nodes/${encodeURIComponent(recordId)}`)
    },

    createCustomNode(body: CreateCustomNodePayload): Promise<CustomNodeDetailView> {
      return client.post('/custom-nodes', body)
    },

    validatePreScript(body: {
      os_family: GuestOsFamily
      interpreter: ScriptInterpreter
      script: string
    }): Promise<ScriptValidationResultView> {
      return client.post('/custom-nodes/validate-script', body)
    },

    previewAiPlan(body: {
      os_family: GuestOsFamily
      instruction: string
      allowed_capabilities: AiCapability[]
      max_iterations?: number
      provider_mode?: AiProviderMode
      model_hint?: string
    }): Promise<AiCustomizationPlanView> {
      return client.post('/custom-nodes/ai-plan-preview', body)
    },

    simulateCustomNode(
      recordId: string,
      nodeName = 'preview-vm',
    ): Promise<CustomizationExecutionReportView> {
      return client.post(`/custom-nodes/${encodeURIComponent(recordId)}/simulate-run`, {
        node_name: nodeName,
      })
    },

    submitDefinition(recordId: string): Promise<Record<string, unknown>> {
      return client.post(`/definitions/${encodeURIComponent(recordId)}/submit`)
    },

    approveDefinition(recordId: string): Promise<Record<string, unknown>> {
      return client.post(`/definitions/${encodeURIComponent(recordId)}/approve`)
    },
  }
}

export const scenariosApi = createScenariosApi()
