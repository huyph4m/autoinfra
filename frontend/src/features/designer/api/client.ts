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
  createIdempotencyKey,
} from '../../../shell'
import type {
  DefinitionPaletteResponse,
  DefinitionRecordView,
  DiagnosticsView,
  DiffView,
  InstanceSummary,
  LayoutDoc,
  LegacyComponentEntry,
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
  // Refresh from storage in case Playwright `addInitScript` populated `localStorage` after module eval.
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
): Promise<T> {
  const extraHeaders = testHeaders()
  return apiClient.request<T>(method, path, body, {
    query,
    headers: extraHeaders,
    idempotencyKey: idempotentPrefix ? createIdempotencyKey(idempotentPrefix) : undefined,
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

  // Live range/instance state display (read-only on canvas)
  instances: async (scenarioId?: string) =>
    (
      await request<ListResponse<InstanceSummary>>('GET', '/instances', undefined, {
        scenario_id: scenarioId,
        limit: 50,
      })
    ).items,
  ranges: async () => (await request<ListResponse<RangeSummary>>('GET', '/ranges')).items,
  reservations: async () => (await request<ListResponse<ReservationSummary>>('GET', '/reservations')).items,
}
