// Designer API facade over the T49 shell `apiClient` (cookie session + CSRF + Idempotency-Key).
// Every request targets a documented `/api/v1` endpoint (checked statically by
// `tests/web/test_designer_contract.py`) and stays strictly same-origin.
// Non-production header identity (`localStorage['designer.identity']`) is forwarded only when
// explicitly configured by the legacy `--mode test-headers` E2E harness.
import {
  ApiError,
  type ListResponse,
  type QueryParams,
  apiClient,
  authStore,
  createIdempotencyKey,
} from '../../../shell'
import type {
  ConnectionView,
  DefinitionPaletteResponse,
  DefinitionRecordView,
  DiagnosticsView,
  DiffView,
  ExecutionView,
  InstanceEventListView,
  InstanceStatusView,
  InstanceSummary,
  InstanceView,
  IntegrationView,
  JobView,
  LaunchInstancePayload,
  LaunchView,
  LayoutDoc,
  LegacyComponentEntry,
  OperationView,
  RangeSummary,
  ReservationSummary,
  RevisionView,
  ScenarioExportView,
  ScenarioSummary,
  ScenarioView,
  TemplateEntry,
  TemplatePreviewView,
  TopologyDoc,
} from '../model/types'

export { ApiError }

export interface Identity {
  principal: string
  tenant: string
  roles: string
  projects: string
}

const IDENTITY_KEY = 'designer.identity'

export function loadIdentity(): Identity | null {
  try {
    const raw = localStorage.getItem(IDENTITY_KEY)
    return raw ? (JSON.parse(raw) as Identity) : null
  } catch {
    return null
  }
}

export function saveIdentity(next: Identity | null): void {
  try {
    if (next) localStorage.setItem(IDENTITY_KEY, JSON.stringify(next))
    else localStorage.removeItem(IDENTITY_KEY)
  } catch {
    /* storage unavailable */
  }
}

let identity: Identity | null = loadIdentity()

export function setIdentity(next: Identity | null): void {
  identity = next
  saveIdentity(next)
}

export function currentIdentity(): Identity | null {
  return identity
}

function testHeaders(): Record<string, string> | undefined {
  // Never attach test headers on an authenticated cookie session; only forward on the legacy
  // non-production header harness (`--mode test-headers`).
  if (authStore.isAuthenticated.value || !authStore.state.nonProductionHeaderMode) {
    return undefined
  }
  const active = identity ?? loadIdentity()
  if (!active) return undefined
  identity = active
  const h: Record<string, string> = {
    'X-Test-Principal': active.principal,
    'X-Test-Tenant': active.tenant,
    'X-Test-Roles': active.roles,
  }
  if (active.projects) h['X-Test-Projects'] = active.projects
  return h
}

async function request<T>(
  method: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE',
  path: string,
  body?: unknown,
  query?: QueryParams,
  idempotentPrefix?: string,
  explicitIdempotencyKey?: string,
): Promise<T> {
  const extraHeaders = testHeaders()
  const idemKey =
    explicitIdempotencyKey ?? (idempotentPrefix ? createIdempotencyKey(idempotentPrefix) : undefined)
  return apiClient.request<T>(method, path, body, {
    query,
    headers: extraHeaders,
    idempotencyKey: idemKey,
    skipAuthRedirect: Boolean(extraHeaders),
  })
}

export interface CreateScenarioPayload {
  title?: string | null
  summary?: string
  tags?: string[]
  project?: string | null
  topology?: Omit<TopologyDoc, 'layout'>
  layout?: Partial<LayoutDoc>
  template_id?: string | null
  variables?: Record<string, unknown>
}

export interface TemplateScenarioView extends ScenarioView {
  template_id: string
  template_version: number
}

export const api = {
  // T43 Node Definition Palette & Registry
  palette: (query?: { category?: string; q?: string }) =>
    request<DefinitionPaletteResponse>('GET', '/definitions/palette', undefined, query),
  definitions: async () =>
    (await request<ListResponse<DefinitionRecordView>>('GET', '/definitions', undefined, { limit: 200 })).items,
  definition: (recordId: string) =>
    request<DefinitionRecordView>('GET', `/definitions/${recordId}`),
  legacyComponents: async () =>
    (await request<ListResponse<LegacyComponentEntry>>('GET', '/catalog/components')).items,

  // T51 Templates Gallery
  templates: async () =>
    (await request<ListResponse<TemplateEntry>>('GET', '/templates', undefined, { limit: 100 })).items,
  previewTemplate: (templateId: string, variables: Record<string, unknown>, name?: string) =>
    request<TemplatePreviewView>('POST', `/templates/${templateId}/preview`, {
      variables,
      name: name ?? null,
    }),
  createFromTemplate: (
    templateId: string,
    variables: Record<string, unknown>,
    title?: string,
    summary = '',
  ) =>
    request<TemplateScenarioView>(
      'POST',
      `/templates/${templateId}/scenarios`,
      {
        variables,
        title: title || null,
        summary,
      },
      undefined,
      'tpl-scn',
    ),

  // T47 Scenario Authoring, Layout, Validation, Revisions, Diff, Import/Export
  scenarios: async (query?: { q?: string; status?: string; limit?: number }) =>
    (await request<ListResponse<ScenarioSummary>>('GET', '/scenarios', undefined, { limit: 100, ...query })).items,
  scenario: (scenarioId: string) =>
    request<ScenarioView>('GET', `/scenarios/${scenarioId}`),
  createScenario: (payload: CreateScenarioPayload) =>
    request<ScenarioView>('POST', '/scenarios', payload, undefined, 'scn-create'),
  updateScenarioMeta: (
    scenarioId: string,
    payload: { title?: string; summary?: string; tags?: string[]; expected_version?: number },
  ) => request<ScenarioView>('PATCH', `/scenarios/${scenarioId}`, payload),
  saveDraft: (
    scenarioId: string,
    topology: Omit<TopologyDoc, 'layout'>,
    expectedVersion: number,
    layout?: Partial<LayoutDoc>,
    comment = '',
  ) =>
    request<ScenarioView>('PUT', `/scenarios/${scenarioId}/draft`, {
      topology,
      layout: layout ?? null,
      expected_version: expectedVersion,
      comment,
    }),
  saveLayout: (
    scenarioId: string,
    layout: Partial<LayoutDoc>,
    expectedLayoutVersion?: number | null,
  ) =>
    request<ScenarioView>('PUT', `/scenarios/${scenarioId}/layout`, {
      layout,
      expected_layout_version: expectedLayoutVersion ?? null,
    }),
  scenarioDiagnostics: (scenarioId: string) =>
    request<DiagnosticsView>('GET', `/scenarios/${scenarioId}/diagnostics`),
  submitScenario: (scenarioId: string, comment = '') =>
    request<ScenarioView>('POST', `/scenarios/${scenarioId}/submit`, { comment }),
  withdrawScenario: (scenarioId: string) =>
    request<ScenarioView>('POST', `/scenarios/${scenarioId}/withdraw`),
  approveScenario: (scenarioId: string, comment = '') =>
    request<ScenarioView>('POST', `/scenarios/${scenarioId}/approve`, { comment }, undefined, 'scn-approve'),
  rejectScenario: (scenarioId: string, comment = '') =>
    request<ScenarioView>('POST', `/scenarios/${scenarioId}/reject`, { comment }, undefined, 'scn-reject'),
  scenarioRevisions: async (scenarioId: string) =>
    (await request<ListResponse<RevisionView>>('GET', `/scenarios/${scenarioId}/revisions`, undefined, { limit: 100 }))
      .items,
  scenarioDiff: (scenarioId: string, oldRevId?: string, newRevId?: string) =>
    request<DiffView>('GET', `/scenarios/${scenarioId}/diff`, undefined, {
      old: oldRevId,
      new: newRevId,
    }),
  exportScenario: (scenarioId: string, revisionId?: string) =>
    request<ScenarioExportView>('GET', `/scenarios/${scenarioId}/export`, undefined, {
      revision_id: revisionId,
    }),
  importScenario: (pkg: string, title?: string) =>
    request<ScenarioView>(
      'POST',
      '/scenarios/import',
      { package: pkg, title: title ?? null },
      undefined,
      'scn-import',
    ),

  // Unsaved topology validation & legacy revision deep-link read
  validateTopology: (topology: Omit<TopologyDoc, 'layout'> | TopologyDoc) =>
    request<DiagnosticsView>('POST', '/topologies/validate', { topology }),
  revision: (revisionId: string) =>
    request<RevisionView>('GET', `/revisions/${revisionId}`),

  // T46 / T50 Connections & Pre-flight Integration Health
  connections: async () =>
    (await request<ListResponse<ConnectionView>>('GET', '/connections', undefined, { limit: 100 }))
      .items,
  integrations: async () =>
    (
      await request<ListResponse<IntegrationView>>('GET', '/integrations', undefined, {
        limit: 100,
      })
    ).items,

  // T53 / T61 In-Canvas Instance Launch, Status, Stream/Events, Executions & Lifecycle Operations
  instances: async (scenarioId?: string, state?: string) =>
    (
      await request<ListResponse<InstanceSummary>>('GET', '/instances', undefined, {
        scenario_id: scenarioId,
        state,
        limit: 50,
      })
    ).items,
  scenarioInstances: async (scenarioId: string, state = 'all') =>
    (
      await request<ListResponse<InstanceView>>('GET', '/instances', undefined, {
        scenario_id: scenarioId,
        state,
        limit: 50,
      })
    ).items,
  launchInstance: (payload: LaunchInstancePayload, idempotencyKey?: string) =>
    request<LaunchView>(
      'POST',
      '/instances',
      payload,
      undefined,
      'dsg-launch',
      idempotencyKey,
    ),
  instance: (instanceId: string) =>
    request<InstanceView>('GET', `/instances/${instanceId}`),
  instanceStatus: (instanceId: string) =>
    request<InstanceStatusView>('GET', `/instances/${instanceId}/status`),
  instanceEvents: (instanceId: string, after = 0, limit = 500) =>
    request<InstanceEventListView>('GET', `/instances/${instanceId}/events`, undefined, {
      after,
      limit,
    }),
  instanceExecutions: async (instanceId: string) =>
    (
      await request<ListResponse<ExecutionView>>(
        'GET',
        `/instances/${instanceId}/executions`,
        undefined,
        { limit: 100 },
      )
    ).items,
  suspendInstance: (instanceId: string, idempotencyKey?: string) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/suspend`,
      undefined,
      undefined,
      'dsg-suspend',
      idempotencyKey,
    ),
  resumeInstance: (instanceId: string, idempotencyKey?: string) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/resume`,
      undefined,
      undefined,
      'dsg-resume',
      idempotencyKey,
    ),
  resetInstance: (instanceId: string, idempotencyKey?: string) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/reset`,
      undefined,
      undefined,
      'dsg-reset',
      idempotencyKey,
    ),
  redeployInstanceNode: (instanceId: string, node: string, idempotencyKey?: string) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/nodes/${encodeURIComponent(node)}/redeploy`,
      undefined,
      undefined,
      'dsg-redeploy',
      idempotencyKey,
    ),
  extendInstance: (instanceId: string, newEndIso: string, idempotencyKey?: string) =>
    request<InstanceView>(
      'POST',
      `/instances/${instanceId}/extend`,
      { new_end: newEndIso },
      undefined,
      'dsg-extend',
      idempotencyKey,
    ),
  teardownInstance: (instanceId: string, reason = 'closeout', idempotencyKey?: string) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/teardown`,
      { reason },
      undefined,
      'dsg-teardown',
      idempotencyKey,
    ),
  forceCleanupInstance: (
    instanceId: string,
    reason: string,
    confirm: string,
    idempotencyKey?: string,
  ) =>
    request<OperationView>(
      'POST',
      `/instances/${instanceId}/force-cleanup`,
      { reason, confirm },
      undefined,
      'dsg-cleanup',
      idempotencyKey,
    ),
  job: (jobId: string) => request<JobView>('GET', `/jobs/${jobId}`),

  ranges: async () => (await request<ListResponse<RangeSummary>>('GET', '/ranges')).items,
  reservations: async () => (await request<ListResponse<ReservationSummary>>('GET', '/reservations')).items,
}
